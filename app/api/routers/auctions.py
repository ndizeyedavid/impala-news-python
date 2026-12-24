"""Auctions routes (public reads, any-JWT bids, admin writes)."""

from __future__ import annotations

import logging
import traceback
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import delete, select, update

from app.core.config import settings
from app.core.deps import AdminUser, CurrentUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, js_truthy, parse_js_date, utcnow
from app.core.sql import rowcount
from app.models.content import User
from app.models.promotions import Auction, Bid
from app.schemas.serializers import serialize_auction, serialize_bid
from app.services.text import normalize_images

logger = logging.getLogger("impala.auctions")
router = APIRouter(prefix="/auctions", tags=["Auctions"])

_AUCTION_UPDATE_MAP = {
    "title": "title",
    "fullDescription": "full_description",
    "currentBid": "current_bid",
    "startingBid": "starting_bid",
    "minIncrement": "min_increment",
    "category": "category",
    "condition": "condition",
    "location": "location",
    "shipping": "shipping",
    "returns": "returns",
    "sellerId": "seller_id",
    "totalBids": "total_bids",
    "watchers": "watchers",
    "isFeatured": "is_featured",
    "status": "status",
}


def _js_less_than(amount: Any, threshold: float) -> bool:
    """Approximate JS ``amount < threshold`` coercion for raw JSON values."""
    if amount is None:
        return False
    if isinstance(amount, bool):
        return (1 if amount else 0) < threshold
    if isinstance(amount, (int, float)):
        return float(amount) < threshold
    if isinstance(amount, str):
        text = amount.strip()
        if text == "":
            return threshold > 0
        try:
            return float(text) < threshold
        except ValueError:
            return False
    return False


@router.get("", summary="List auctions")
async def list_auctions(request: Request, session: SessionDep) -> Any:
    try:
        params = request.query_params
        status = params.get("status")
        category = params.get("category")
        take = js_parse_int(params.get("limit", "20"))
        if take is None:
            raise ValueError("Invalid limit")
        conditions = []
        if status:
            conditions.append(Auction.status == status)
        if category:
            conditions.append(Auction.category == category)
        query = select(Auction, User).join(User, Auction.seller_id == User.id)
        for condition in conditions:
            query = query.where(condition)
        query = query.order_by(Auction.end_time.asc())
        if take >= 0:
            rows = (await session.execute(query.limit(take))).all()
        else:
            rows = list((await session.execute(query.limit(abs(take)))).all())
            rows.reverse()
        return {
            "success": True,
            "data": [serialize_auction(auction, seller=seller) for auction, seller in rows],
        }
    except Exception as exc:
        logger.exception("Fetch auctions error")
        raise ApiError(
            500, {"success": False, "error": "Failed to fetch auctions", "message": str(exc)}
        ) from exc


@router.get("/{auction_id}", summary="Get auction with recent bids")
async def get_auction(auction_id: str, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to fetch auction"}):
        parsed_id = js_parse_int(auction_id)
        if parsed_id is None:
            raise ValueError("Invalid id")
        row = (
            await session.execute(
                select(Auction, User).join(User, Auction.seller_id == User.id).where(Auction.id == parsed_id)
            )
        ).first()
        if row is None:
            raise ApiError(404, {"success": False, "error": "Not found"})
        auction, seller = row
        bid_rows = (
            await session.execute(
                select(Bid, User)
                .join(User, Bid.user_id == User.id)
                .where(Bid.auction_id == parsed_id)
                .order_by(Bid.bid_time.desc())
                .limit(10)
            )
        ).all()
        bids = [serialize_bid(bid, user={"name": user.name}) for bid, user in bid_rows]
        return {"success": True, "data": serialize_auction(auction, seller=seller, bids=bids)}


@router.post("/{auction_id}/bid", summary="Place a bid (any authenticated user)")
async def place_bid(auction_id: str, request: Request, user: CurrentUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "error": "Failed to place bid"}):
        parsed_id = js_parse_int(auction_id)
        if parsed_id is None:
            raise ValueError("Invalid auction id")
        amount = body.get("amount")
        auction = await session.scalar(select(Auction).where(Auction.id == parsed_id).with_for_update())
        if auction is None or str(auction.status) != "active":
            raise ApiError(400, {"success": False, "error": "Invalid auction"})
        threshold = auction.current_bid + auction.min_increment
        if _js_less_than(amount, threshold):
            raise ApiError(400, {"success": False, "error": "Bid too low"})
        if isinstance(amount, bool) or amount is None:
            raise TypeError("amount must be an integer")
        if isinstance(amount, float):
            if not amount.is_integer():
                raise TypeError("amount must be an integer")
            bid_amount = int(amount)
        elif isinstance(amount, int):
            bid_amount = amount
        else:
            raise TypeError("amount must be an integer")
        user_id = user.get("userId")
        if isinstance(user_id, bool) or not isinstance(user_id, int):
            raise TypeError("Invalid user id")
        now = utcnow()
        bid = Bid(auction_id=parsed_id, user_id=user_id, amount=bid_amount, bid_time=now)
        session.add(bid)
        await session.flush()
        await session.execute(
            update(Auction)
            .where(Auction.id == parsed_id)
            .values(current_bid=bid_amount, total_bids=Auction.total_bids + 1, updated_at=now)
        )
        return {"success": True, "data": serialize_bid(bid)}


@router.post("", status_code=201, summary="Create auction (admin)")
async def create_auction(request: Request, admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    try:
        seller_id = admin.get("userId")
        if isinstance(seller_id, bool) or not isinstance(seller_id, int):
            raise TypeError("Invalid seller id")
        now = utcnow()
        start_time = parse_js_date(body.get("endTime"))
        starting_bid = body.get("startingBid")
        auction = Auction(
            title=body.get("title"),
            full_description=body.get("fullDescription"),
            starting_bid=starting_bid,
            current_bid=starting_bid,
            min_increment=body.get("minIncrement"),
            end_time=start_time,
            status="active",
            images=normalize_images(body.get("images")),
            category=body.get("category"),
            condition=body.get("condition"),
            location=body.get("location"),
            shipping=body.get("shipping") or None,
            returns=body.get("returns") or None,
            seller_id=seller_id,
            total_bids=0,
            watchers=0,
            is_featured=bool(js_truthy(body.get("isFeatured"))),
            created_at=now,
            updated_at=now,
        )
        session.add(auction)
        await session.flush()
        return {"success": True, "data": serialize_auction(auction)}
    except ApiError:
        raise
    except Exception as exc:
        logger.exception("Create auction error")
        payload: dict[str, Any] = {"success": False, "error": "Failed to create auction", "message": str(exc)}
        if settings.is_development:
            payload["details"] = traceback.format_exc()
        raise ApiError(500, payload) from exc


@router.put("/{auction_id}", summary="Update auction (admin)")
async def update_auction(auction_id: str, request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    try:
        parsed_id = js_parse_int(auction_id)
        if parsed_id is None:
            raise ValueError("Invalid auction id")
        values: dict[str, Any] = {}
        for js_key, column in _AUCTION_UPDATE_MAP.items():
            if js_key in body:
                values[column] = body[js_key]
        if "endTime" in body:
            if js_truthy(body.get("endTime")):
                values["end_time"] = parse_js_date(body["endTime"])
            else:
                raise ValueError("endTime is required")
        if "images" in body:
            values["images"] = normalize_images(body.get("images"))
        values["updated_at"] = utcnow()
        result = await session.execute(
            update(Auction).where(Auction.id == parsed_id).values(**values).returning(Auction)
        )
        auction = result.scalar_one_or_none()
        if auction is None:
            raise ValueError("Auction not found")
        return {"success": True, "data": serialize_auction(auction)}
    except Exception as exc:
        logger.exception("Update auction error")
        raise ApiError(500, {"success": False, "error": "Failed to update", "message": str(exc)}) from exc


@router.delete("/{auction_id}", summary="Delete auction (admin)")
async def delete_auction(auction_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to delete"}):
        parsed_id = js_parse_int(auction_id)
        if parsed_id is None:
            raise ValueError("Invalid id")
        result = await session.execute(delete(Auction).where(Auction.id == parsed_id))
        if rowcount(result) == 0:
            raise ValueError("Auction not found")
        return {"success": True}


__all__ = ["router"]

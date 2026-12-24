"""Banner ads routes."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import AdminUser, SessionDep, is_admin, optional_user
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, js_truthy, parse_js_date, utcnow
from app.core.sql import rowcount
from app.models.content import User
from app.models.promotions import Ad
from app.schemas.serializers import serialize_ad

router = APIRouter(prefix="/ads", tags=["Ads"])
_UNSET: Any = object()


async def _deactivate_expired(session: AsyncSession) -> None:
    now = utcnow()
    await session.execute(
        update(Ad).where(Ad.is_active.is_(True), Ad.expires_at < now).values(is_active=False, updated_at=now)
    )


@router.get("", summary="List banner ads")
async def list_ads(
    request: Request,
    user: Annotated[dict | None, Depends(optional_user)],
    session: SessionDep,
) -> Any:
    async with api_guard({"message": "Server error"}):
        await _deactivate_expired(session)
        params = request.query_params
        conditions = []
        position = params.get("position")
        placement = params.get("placement")
        if position:
            conditions.append(Ad.position == position)
        if placement:
            conditions.append(Ad.placement == placement)
        if "isActive" in params:
            conditions.append(Ad.is_active.is_(params.get("isActive", "") == "true"))
        query = select(Ad, User).join(User, Ad.created_by == User.id)
        for condition in conditions:
            query = query.where(condition)
        rows = (await session.execute(query.order_by(Ad.created_at.desc()))).all()
        include_email = is_admin(user)
        return {
            "ads": [
                serialize_ad(ad, creator=creator, include_creator_email=include_email) for ad, creator in rows
            ]
        }


@router.get("/{ad_id}", summary="Get a banner ad")
async def get_ad(
    ad_id: str,
    user: Annotated[dict | None, Depends(optional_user)],
    session: SessionDep,
) -> Any:
    async with api_guard({"message": "Server error"}):
        await _deactivate_expired(session)
        parsed_id = js_parse_int(ad_id)
        if parsed_id is None:
            raise ValueError("Invalid ad id")
        row = (
            await session.execute(
                select(Ad, User).join(User, Ad.created_by == User.id).where(Ad.id == parsed_id)
            )
        ).first()
        if row is None:
            raise ApiError(404, {"message": "Ad not found"})
        ad, creator = row
        return {"ad": serialize_ad(ad, creator=creator, include_creator_email=is_admin(user))}


@router.post("", status_code=201, summary="Create banner ad (admin)")
async def create_ad(request: Request, admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        title = body.get("title")
        final_image_url = body.get("imageUrl") if "imageUrl" in body else body.get("image_url")
        created_by = admin.get("id") if admin.get("id") is not None else admin.get("userId")
        if not js_truthy(title) or not js_truthy(final_image_url) or not js_truthy(created_by):
            raise ApiError(400, {"message": "Title, imageUrl, and an authenticated author are required"})
        parsed_created_by = js_parse_int(created_by)
        if parsed_created_by is None:
            raise ValueError("Invalid createdBy")
        is_active = body.get("isActive") if "isActive" in body else True
        if not isinstance(is_active, bool):
            raise TypeError("isActive must be boolean")
        starts_at = parse_js_date(body["startsAt"]) if js_truthy(body.get("startsAt")) else None
        expires_at = parse_js_date(body["expiresAt"]) if js_truthy(body.get("expiresAt")) else None
        now = utcnow()
        ad = Ad(
            title=title,
            image_url=final_image_url,
            mobile_image_url=body.get("mobileImageUrl") or None,
            link_url=body.get("linkUrl") or None,
            position=body.get("position") or "banner",
            placement=body.get("placement") or "homepage_banner",
            is_active=is_active,
            starts_at=starts_at,
            expires_at=expires_at,
            created_by=parsed_created_by,
            created_at=now,
            updated_at=now,
        )
        session.add(ad)
        await session.flush()
        creator = await session.get(User, parsed_created_by)
        return {"ad": serialize_ad(ad, creator=creator, include_creator_email=True)}


@router.put("/{ad_id}", summary="Update banner ad (admin)")
async def update_ad(ad_id: str, request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(ad_id)
        if parsed_id is None:
            raise ValueError("Invalid ad id")
        values: dict[str, Any] = {}
        if "mobileImageUrl" in body:
            values["mobile_image_url"] = body.get("mobileImageUrl") or None
        if js_truthy(body.get("title")):
            values["title"] = body.get("title")
        final_image_url = body.get("imageUrl") if "imageUrl" in body else body.get("image_url", _UNSET)
        if final_image_url is not _UNSET:
            values["image_url"] = final_image_url
        if "linkUrl" in body:
            values["link_url"] = body.get("linkUrl")
        if "position" in body:
            values["position"] = body.get("position")
        if "placement" in body:
            values["placement"] = body.get("placement")
        if "isActive" in body:
            if not isinstance(body.get("isActive"), bool):
                raise TypeError("isActive must be boolean")
            values["is_active"] = body.get("isActive")
        if "startsAt" in body:
            values["starts_at"] = parse_js_date(body["startsAt"]) if js_truthy(body.get("startsAt")) else None
        if "expiresAt" in body:
            values["expires_at"] = (
                parse_js_date(body["expiresAt"]) if js_truthy(body.get("expiresAt")) else None
            )
        values["updated_at"] = utcnow()
        result = await session.execute(update(Ad).where(Ad.id == parsed_id).values(**values).returning(Ad))
        ad = result.scalar_one_or_none()
        if ad is None:
            raise ValueError("Ad not found")
        creator = await session.get(User, ad.created_by)
        return {"ad": serialize_ad(ad, creator=creator, include_creator_email=True)}


@router.delete("/{ad_id}", summary="Delete banner ad (admin)")
async def delete_ad(ad_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(ad_id)
        if parsed_id is None:
            raise ValueError("Invalid ad id")
        result = await session.execute(delete(Ad).where(Ad.id == parsed_id))
        if rowcount(result) == 0:
            raise ValueError("Ad not found")
        return {"message": "Ad deleted successfully"}


@router.post("/{ad_id}/click", summary="Track ad click")
async def track_ad_click(ad_id: str, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(ad_id)
        if parsed_id is None:
            raise ValueError("Invalid ad id")
        result = await session.execute(
            update(Ad)
            .where(Ad.id == parsed_id)
            .values(clicks=Ad.clicks + 1, updated_at=utcnow())
            .returning(Ad.id)
        )
        if result.first() is None:
            raise ValueError("Ad not found")
        return {"message": "Click tracked"}


@router.post("/{ad_id}/impression", summary="Track ad impression")
async def track_ad_impression(ad_id: str, session: SessionDep) -> Any:
    async with api_guard({"message": "Server error"}):
        parsed_id = js_parse_int(ad_id)
        if parsed_id is None:
            raise ValueError("Invalid ad id")
        result = await session.execute(
            update(Ad)
            .where(Ad.id == parsed_id)
            .values(impressions=Ad.impressions + 1, updated_at=utcnow())
            .returning(Ad.id)
        )
        if result.first() is None:
            raise ValueError("Ad not found")
        return {"message": "Impression tracked"}


__all__ = ["router"]

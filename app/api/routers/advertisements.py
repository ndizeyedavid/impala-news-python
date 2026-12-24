"""Advertisements / opportunities routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, js_truthy, parse_js_date, utcnow
from app.core.sql import rowcount
from app.models.promotions import Advertisement
from app.schemas.serializers import serialize_advertisement
from app.services.text import to_array_field

router = APIRouter(prefix="/advertisements", tags=["Advertisements"])
_UNSET: Any = object()


async def _deactivate_expired(session: AsyncSession) -> None:
    now = utcnow()
    await session.execute(
        update(Advertisement)
        .where(Advertisement.is_active.is_(True), Advertisement.expires_at < now)
        .values(is_active=False, updated_at=now)
    )


@router.get("", summary="List advertisements")
async def list_advertisements(request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to fetch advertisements"}):
        await _deactivate_expired(session)
        params = request.query_params
        category = params.get("category")
        featured = params.get("featured")
        active = params.get("active", "true")
        search = params.get("search")
        take = js_parse_int(params.get("limit", "20"))
        skip = js_parse_int(params.get("offset", "0"))
        if take is None or skip is None:
            raise ValueError("Invalid pagination")

        conditions = [Advertisement.is_active.is_(active == "true")]
        if category:
            conditions.append(Advertisement.category == category)
        if featured == "true":
            conditions.append(Advertisement.is_featured.is_(True))
        if search:
            pattern = f"%{search}%"
            conditions.append(
                or_(
                    Advertisement.title.like(pattern),
                    Advertisement.company.like(pattern),
                    Advertisement.full_description.like(pattern),
                )
            )

        base = select(Advertisement)
        count_query = select(func.count(Advertisement.id))
        for condition in conditions:
            base = base.where(condition)
            count_query = count_query.where(condition)

        total = int((await session.scalar(count_query)) or 0)
        rows = (
            await session.scalars(
                base.order_by(Advertisement.is_featured.desc(), Advertisement.created_at.desc())
                .offset(skip)
                .limit(take)
            )
        ).all()
        return {
            "success": True,
            "data": [serialize_advertisement(a) for a in rows],
            "pagination": {
                "total": total,
                "limit": take,
                "offset": skip,
                "hasMore": total > skip + take,
            },
        }


@router.get("/featured", summary="Featured advertisements")
async def featured_advertisements(request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to fetch featured advertisements"}):
        await _deactivate_expired(session)
        take = js_parse_int(request.query_params.get("limit", "6"))
        if take is None:
            raise ValueError("Invalid limit")
        query = (
            select(Advertisement)
            .where(Advertisement.is_active.is_(True), Advertisement.is_featured.is_(True))
            .order_by(Advertisement.created_at.desc())
        )
        if take >= 0:
            rows = list((await session.scalars(query.limit(take))).all())
        else:
            rows = list((await session.scalars(query.limit(abs(take)))).all())
            rows.reverse()
        return {"success": True, "data": [serialize_advertisement(a) for a in rows]}


@router.get("/{ad_id}", summary="Get advertisement")
async def get_advertisement(ad_id: str, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to fetch advertisement"}):
        await _deactivate_expired(session)
        parsed_id = js_parse_int(ad_id)
        if parsed_id is None:
            raise ValueError("Invalid id")
        item = await session.get(Advertisement, parsed_id)
        if item is None:
            raise ApiError(404, {"success": False, "error": "Advertisement not found"})
        return {"success": True, "data": serialize_advertisement(item)}


@router.post("/{ad_id}/view", summary="Increment advertisement views")
async def increment_advertisement_views(ad_id: str, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to increment views"}):
        parsed_id = js_parse_int(ad_id)
        if parsed_id is None:
            raise ValueError("Invalid id")
        result = await session.execute(
            update(Advertisement)
            .where(Advertisement.id == parsed_id)
            .values(views=Advertisement.views + 1, updated_at=utcnow())
            .returning(Advertisement.views)
        )
        row = result.first()
        if row is None:
            raise ValueError("Not found")
        return {"success": True, "data": {"views": row[0]}}


@router.post("/{ad_id}/apply", summary="Increment advertisement applicants")
async def increment_advertisement_applicants(ad_id: str, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to track application"}):
        parsed_id = js_parse_int(ad_id)
        if parsed_id is None:
            raise ValueError("Invalid id")
        result = await session.execute(
            update(Advertisement)
            .where(Advertisement.id == parsed_id)
            .values(applicants=Advertisement.applicants + 1, updated_at=utcnow())
            .returning(Advertisement.applicants)
        )
        row = result.first()
        if row is None:
            raise ValueError("Not found")
        return {"success": True, "data": {"applicants": row[0]}}


@router.post("", status_code=201, summary="Create advertisement (admin)")
async def create_advertisement(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "error": "Failed to create advertisement"}):
        title = body.get("title")
        full_description = body.get("fullDescription")
        company = body.get("company")
        category = body.get("category")
        location = body.get("location")
        if not all(js_truthy(v) for v in (title, full_description, company, category, location)):
            raise ApiError(400, {"success": False, "error": "Missing required fields"})
        final_image_url = body.get("imageUrl") if "imageUrl" in body else body.get("image_url")
        now = utcnow()
        item = Advertisement(
            title=title,
            full_description=full_description,
            company=company,
            category=category,
            image_url=final_image_url,
            location=location,
            deadline=parse_js_date(body["deadline"]) if js_truthy(body.get("deadline")) else None,
            contact_phone=body.get("contactPhone"),
            contact_email=body.get("contactEmail"),
            contact_website=body.get("contactWebsite"),
            contact_address=body.get("contactAddress"),
            requirements=to_array_field(body.get("requirements")),
            benefits=to_array_field(body.get("benefits")),
            is_featured=bool(js_truthy(body.get("isFeatured"))),
            placement=body.get("placement") if js_truthy(body.get("placement")) else "homepage_banner",
            expires_at=parse_js_date(body["expiresAt"]) if js_truthy(body.get("expiresAt")) else None,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        session.add(item)
        await session.flush()
        return {
            "success": True,
            "data": serialize_advertisement(item),
            "message": "Advertisement created successfully",
        }


@router.put("/{ad_id}", summary="Update advertisement (admin)")
async def update_advertisement(ad_id: str, request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "error": "Failed to update advertisement"}):
        parsed_id = js_parse_int(ad_id)
        if parsed_id is None:
            raise ValueError("Invalid id")
        values: dict[str, Any] = {}
        truthy_map = {
            "title": "title",
            "fullDescription": "full_description",
            "company": "company",
            "category": "category",
            "location": "location",
            "placement": "placement",
        }
        for js_key, column in truthy_map.items():
            if js_truthy(body.get(js_key)):
                values[column] = body.get(js_key)
        final_image_url = body.get("imageUrl") if "imageUrl" in body else body.get("image_url", _UNSET)
        if final_image_url is not _UNSET:
            values["image_url"] = final_image_url
        if "deadline" in body:
            values["deadline"] = parse_js_date(body["deadline"]) if js_truthy(body.get("deadline")) else None
        if "expiresAt" in body:
            values["expires_at"] = (
                parse_js_date(body["expiresAt"]) if js_truthy(body.get("expiresAt")) else None
            )
        optional_map = {
            "contactPhone": "contact_phone",
            "contactEmail": "contact_email",
            "contactWebsite": "contact_website",
            "contactAddress": "contact_address",
        }
        for js_key, column in optional_map.items():
            if js_key in body:
                values[column] = body.get(js_key)
        if "requirements" in body:
            values["requirements"] = to_array_field(body.get("requirements"))
        if "benefits" in body:
            values["benefits"] = to_array_field(body.get("benefits"))
        for js_key, column in (("isActive", "is_active"), ("isFeatured", "is_featured")):
            if js_key in body:
                if not isinstance(body.get(js_key), bool):
                    raise TypeError(f"{js_key} must be boolean")
                values[column] = body.get(js_key)
        values["updated_at"] = utcnow()
        result = await session.execute(
            update(Advertisement)
            .where(Advertisement.id == parsed_id)
            .values(**values)
            .returning(Advertisement)
        )
        item = result.scalar_one_or_none()
        if item is None:
            raise ValueError("Advertisement not found")
        return {
            "success": True,
            "data": serialize_advertisement(item),
            "message": "Advertisement updated successfully",
        }


@router.delete("/{ad_id}", summary="Delete advertisement (admin)")
async def delete_advertisement(ad_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "error": "Failed to delete advertisement"}):
        parsed_id = js_parse_int(ad_id)
        if parsed_id is None:
            raise ValueError("Invalid id")
        result = await session.execute(delete(Advertisement).where(Advertisement.id == parsed_id))
        if rowcount(result) == 0:
            raise ValueError("Advertisement not found")
        return {"success": True, "message": "Advertisement deleted successfully"}


__all__ = ["router"]

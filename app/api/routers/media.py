"""Media library routes (admin only)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from sqlalchemy import func, or_, select, update

from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int, js_truthy, utcnow
from app.models.communications import Popup
from app.models.content import Article
from app.models.promotions import Ad, Advertisement, Auction, Media
from app.schemas.serializers import serialize_media

router = APIRouter(prefix="/media", tags=["Media"])


@router.get("", summary="List media (admin)")
async def list_media(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        params = request.query_params
        q = params.get("q")
        take = js_parse_int(params.get("limit", "60"))
        skip = js_parse_int(params.get("offset", "0"))
        if take is None or skip is None:
            raise ValueError("Invalid pagination")
        conditions = []
        if q:
            pattern = f"%{q}%"
            conditions.append(
                or_(
                    Media.file_name.like(pattern),
                    Media.alt_text.like(pattern),
                    Media.url.like(pattern),
                )
            )
        base = select(Media)
        count_query = select(func.count(Media.id))
        for condition in conditions:
            base = base.where(condition)
            count_query = count_query.where(condition)
        total = int((await session.scalar(count_query)) or 0)
        rows = list(
            (await session.scalars(base.order_by(Media.created_at.desc()).offset(skip).limit(take))).all()
        )
        return {"success": True, "media": [serialize_media(m) for m in rows], "total": total}


@router.post("/register", status_code=201, summary="Register uploaded media (admin)")
async def register_media(
    request: Request, response: Response, _admin: AdminUser, session: SessionDep
) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "message": "Server error"}):
        url = body.get("url")
        if not js_truthy(url):
            raise ApiError(400, {"success": False, "message": "url is required"})
        size_raw = body.get("size")
        width_raw = body.get("width")
        height_raw = body.get("height")
        size = js_parse_int(size_raw) if js_truthy(size_raw) else None
        width = js_parse_int(width_raw) if js_truthy(width_raw) else None
        height = js_parse_int(height_raw) if js_truthy(height_raw) else None
        if js_truthy(size_raw) and size is None:
            raise ValueError("Invalid size")
        if js_truthy(width_raw) and width is None:
            raise ValueError("Invalid width")
        if js_truthy(height_raw) and height is None:
            raise ValueError("Invalid height")
        public_id = body.get("publicId") or None
        file_name = body.get("fileName") or None
        mime_type = body.get("mimeType") or None
        alt_text = body.get("altText") or None

        # Registering the same upload twice must reuse the existing gallery row.
        existing = await session.scalar(select(Media).where(Media.url == url).limit(1))
        if (
            existing is None
            and file_name
            and mime_type
            and size is not None
            and width is not None
            and height is not None
        ):
            existing = await session.scalar(
                select(Media)
                .where(
                    Media.file_name == file_name,
                    Media.mime_type == mime_type,
                    Media.size == size,
                    Media.width == width,
                    Media.height == height,
                )
                .order_by(Media.id.asc())
                .limit(1)
            )
        if existing is not None:
            changed = False
            if not existing.alt_text and alt_text:
                existing.alt_text = alt_text
                changed = True
            if not existing.file_name and file_name:
                existing.file_name = file_name
                changed = True
            if existing.size is None and size is not None:
                existing.size = size
                changed = True
            if existing.width is None and width is not None:
                existing.width = width
                changed = True
            if existing.height is None and height is not None:
                existing.height = height
                changed = True
            if existing.public_id is None and public_id:
                existing.public_id = public_id
                changed = True
            if changed:
                existing.updated_at = utcnow()
                session.add(existing)
                await session.flush()
            response.status_code = 200
            return {"success": True, "media": serialize_media(existing)}

        now = utcnow()
        media = Media(
            url=url,
            public_id=public_id,
            file_name=file_name,
            mime_type=mime_type,
            size=size,
            width=width,
            height=height,
            alt_text=alt_text,
            usage_count=0,
            created_at=now,
            updated_at=now,
        )
        session.add(media)
        await session.flush()
        return {"success": True, "media": serialize_media(media)}


async def _find_media_references(session: Any, media: Media) -> list[dict[str, Any]]:
    """Every content row that points at this exact image URL."""
    url = media.url
    articles = list(
        (
            await session.scalars(
                select(Article).where(or_(Article.image_url == url, Article.content.contains(url)))
            )
        ).all()
    )
    ads = list(
        (
            await session.scalars(
                select(Ad).where(or_(Ad.image_url == url, Ad.mobile_image_url == url))
            )
        ).all()
    )
    advertisements = list(
        (await session.scalars(select(Advertisement).where(Advertisement.image_url == url))).all()
    )
    popups = list((await session.scalars(select(Popup).where(Popup.image_url == url))).all())
    auctions = list((await session.scalars(select(Auction).where(Auction.images.contains(url)))).all())

    references: list[dict[str, Any]] = []
    for article in articles:
        if article.image_url == url:
            references.append(
                {
                    "type": "article",
                    "field": "cover",
                    "label": "Article cover",
                    "id": article.id,
                    "title": article.title,
                }
            )
        if url in str(article.content or ""):
            references.append(
                {
                    "type": "article",
                    "field": "content",
                    "label": "Article content",
                    "id": article.id,
                    "title": article.title,
                }
            )
    for ad in ads:
        if ad.image_url == url:
            references.append(
                {
                    "type": "ad",
                    "field": "desktop",
                    "label": "Ad desktop image",
                    "id": ad.id,
                    "title": ad.title,
                }
            )
        if ad.mobile_image_url == url:
            references.append(
                {
                    "type": "ad",
                    "field": "mobile",
                    "label": "Ad mobile image",
                    "id": ad.id,
                    "title": ad.title,
                }
            )
    for advertisement in advertisements:
        references.append(
            {
                "type": "advertisement",
                "field": "image",
                "label": "Advertisement image",
                "id": advertisement.id,
                "title": advertisement.title,
            }
        )
    for popup in popups:
        references.append(
            {
                "type": "popup",
                "field": "image",
                "label": "Popup image",
                "id": popup.id,
                "title": popup.title,
            }
        )
    for auction in auctions:
        image_urls = [part.strip() for part in str(auction.images or "").split(",") if part.strip()]
        if url in image_urls:
            references.append(
                {
                    "type": "auction",
                    "field": "images",
                    "label": "Auction image",
                    "id": auction.id,
                    "title": auction.title,
                }
            )
    return references


@router.get("/{media_id}/references", summary="List content using this image (admin)")
async def media_references(media_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        parsed_id = js_parse_int(media_id)
        if parsed_id is None:
            raise ApiError(400, {"success": False, "message": "Invalid id"})
        media = await session.get(Media, parsed_id)
        if media is None:
            raise ApiError(404, {"success": False, "message": "Image not found"})
        references = await _find_media_references(session, media)
        return {"success": True, "media": serialize_media(media), "references": references}


@router.delete("/{media_id}", summary="Delete a gallery image after confirmation (admin)")
async def delete_media(media_id: str, request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "message": "Server error"}):
        parsed_id = js_parse_int(media_id)
        if parsed_id is None:
            raise ApiError(400, {"success": False, "message": "Invalid id"})
        media = await session.get(Media, parsed_id)
        if media is None:
            raise ApiError(404, {"success": False, "message": "Image not found"})
        if body.get("confirm") is not True:
            raise ApiError(
                400,
                {
                    "success": False,
                    "message": "Confirmation is required before deleting an image",
                },
            )
        references = await _find_media_references(session, media)
        if references and body.get("acknowledgeReferences") is not True:
            raise ApiError(
                409,
                {
                    "success": False,
                    "message": "This image is referenced by existing content",
                    "references": references,
                },
            )
        await session.delete(media)
        await session.flush()
        return {
            "success": True,
            "message": "Image deleted from gallery",
            "id": parsed_id,
            "references": references,
        }


@router.post("/{media_id}/use", summary="Increment media usage (admin)")
async def use_media(media_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        parsed_id = js_parse_int(media_id)
        if parsed_id is None:
            raise ApiError(400, {"success": False, "message": "Invalid id"})
        result = await session.execute(
            update(Media)
            .where(Media.id == parsed_id)
            .values(usage_count=Media.usage_count + 1, updated_at=utcnow())
            .returning(Media)
        )
        media = result.scalar_one_or_none()
        if media is None:
            raise ValueError("Media not found")
        return {"success": True, "media": serialize_media(media)}


__all__ = ["router"]

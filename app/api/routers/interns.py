"""Intern workspace: invites, limited intern article APIs, admin review and stats."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text

from app.core.deps import AdminUser, CurrentUser, SessionDep
from app.core.errors import ApiError
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_parse_int
from app.core.security import hash_password
from app.services.intern_emails import (
    send_intern_invite_email,
    send_intern_submission_email,
)
from app.services.intern_schema import ensure_intern_schema

logger = logging.getLogger("impala.interns")
router = APIRouter(tags=["Interns"])


def _iso(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _mapping(row: Any) -> dict[str, Any]:
    return dict(row._mapping) if hasattr(row, "_mapping") else dict(row)


def _site_base() -> str:
    return (os.environ.get("PUBLIC_SITE_BASE") or "https://www.impalanews.com").rstrip("/")


def _normalize_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.strip().split())
    if len(cleaned) < 2 or len(cleaned) > 80:
        return None
    return cleaned


def _normalize_email(value: Any) -> str:
    return str(value or "").strip().lower()


def _is_valid_email(value: str) -> bool:
    return bool(re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", value))


def _hash_token(token: str) -> str:
    return hashlib.sha256(str(token).encode()).hexdigest()


def _text_from_html(value: Any) -> str:
    raw = re.sub(r"<(script|style)[^>]*>[\s\S]*?</\1>", " ", str(value or ""), flags=re.I)
    raw = re.sub(r"<[^>]+>", " ", raw)
    raw = raw.replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", raw).strip()


def _slugify(title: Any) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", str(title or "").lower()).strip("-")
    return base or "article"


async def _unique_slug(session: SessionDep, title: Any, exclude_id: int | None = None) -> str:
    base = _slugify(title)
    candidate = base
    counter = 1
    while True:
        row = (
            await session.execute(
                text("SELECT id FROM articles WHERE slug = :slug"), {"slug": candidate}
            )
        ).first()
        if row is None or (exclude_id is not None and int(row[0]) == exclude_id):
            return candidate
        candidate = f"{base}-{counter}"
        counter += 1


def _serialize_intern_basic(row: dict[str, Any]) -> dict[str, Any]:
    pending = bool(row.get("invite_pending"))
    active = bool(row.get("is_active"))
    return {
        "id": row.get("id"),
        "name": row.get("name") or "",
        "email": row.get("email"),
        "status": "invited" if pending else "active" if active else "inactive",
        "isActive": active,
        "invitePending": pending,
        "createdAt": _iso(row.get("created_at")),
    }


def _serialize_intern_row(row: dict[str, Any]) -> dict[str, Any]:
    total_views = int(row.get("total_views") or 0)
    published = int(row.get("published") or 0)
    base = _serialize_intern_basic(row)
    base["stats"] = {
        "totalArticles": int(row.get("total_articles") or 0),
        "draft": int(row.get("draft") or 0),
        "pending": int(row.get("pending") or 0),
        "changesRequested": int(row.get("changes_requested") or 0),
        "rejected": int(row.get("rejected") or 0),
        "published": published,
        "totalViews": total_views,
        "avgViews": round(total_views / published) if published > 0 else 0,
        "comments": int(row.get("comments") or 0),
        "listens": int(row.get("total_listens") or 0),
    }
    return base


def _article_payload(row: Any) -> dict[str, Any]:
    d = _mapping(row)
    return {
        "id": d["id"],
        "title": d["title"],
        "slug": d["slug"],
        "excerpt": d.get("excerpt") or "",
        "imageUrl": d.get("image_url"),
        "categoryId": d.get("category_id"),
        "categoryName": d.get("category_name"),
        "status": d["status"],
        "views": int(d.get("views") or 0),
        "listenCount": int(d.get("listen_count") or 0),
        "comments": int(d.get("comments") or 0),
        "reviewNote": d.get("review_note"),
        "submittedAt": _iso(d.get("submitted_at")),
        "reviewedAt": _iso(d.get("reviewed_at")),
        "publishedAt": _iso(d.get("published_at")),
        "createdAt": _iso(d.get("created_at")),
        "updatedAt": _iso(d.get("updated_at")),
    }


async def get_intern_user(user: CurrentUser, session: SessionDep) -> dict[str, Any]:
    await ensure_intern_schema(session)
    row = (
        await session.execute(
            text(
                "SELECT id, name, email, role::text AS role, is_active "
                "FROM users WHERE id = :id"
            ),
            {"id": user.get("id")},
        )
    ).first()
    if row is None or row.role != "intern":
        raise ApiError(403, {"success": False, "message": "Intern access required."})
    if not row.is_active:
        raise ApiError(
            403,
            {"success": False, "message": "Your account is inactive. Contact an administrator."},
        )
    return {"id": row.id, "name": row.name or "", "email": row.email}


InternUser = Annotated[dict[str, Any], Depends(get_intern_user)]

INTERN_STATS_SELECT = """
  SELECT u.id, u.name, u.email, u.is_active, u.invite_pending, u.created_at,
    (SELECT COUNT(*) FROM articles a WHERE a.author_id = u.id)::int AS total_articles,
    (SELECT COUNT(*) FROM articles a WHERE a.author_id = u.id AND a.status::text = 'draft')::int AS draft,
    (SELECT COUNT(*) FROM articles a WHERE a.author_id = u.id AND a.status::text = 'pending_review')::int AS pending,
    (SELECT COUNT(*) FROM articles a WHERE a.author_id = u.id AND a.status::text = 'changes_requested')::int AS changes_requested,
    (SELECT COUNT(*) FROM articles a WHERE a.author_id = u.id AND a.status::text = 'rejected')::int AS rejected,
    (SELECT COUNT(*) FROM articles a WHERE a.author_id = u.id AND a.status::text = 'published')::int AS published,
    (SELECT COALESCE(SUM(a.views), 0) FROM articles a WHERE a.author_id = u.id)::int AS total_views,
    (SELECT COALESCE(SUM(a.listen_count), 0) FROM articles a WHERE a.author_id = u.id)::int AS total_listens,
    (SELECT COUNT(*) FROM comments c JOIN articles a ON a.id = c.article_id
      WHERE a.author_id = u.id AND c.is_approved = TRUE)::int AS comments
  FROM users u
"""

OWN_ARTICLE_SELECT = """
  SELECT a.id, a.title, a.slug, a.excerpt, a.image_url, a.status::text AS status,
    a.views, a.listen_count, a.review_note, a.submitted_at, a.reviewed_at,
    a.published_at, a.created_at, a.updated_at, a.category_id,
    c.name AS category_name,
    (SELECT COUNT(*) FROM comments cm WHERE cm.article_id = a.id AND cm.is_approved = TRUE)::int AS comments
  FROM articles a
  LEFT JOIN categories c ON c.id = a.category_id
"""


async def _daily_views(session: SessionDep, author_id: int) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                """
                SELECT to_char(d.day, 'YYYY-MM-DD') AS day, COALESCE(SUM(v.views), 0)::int AS views
                FROM generate_series(
                  ((now() AT TIME ZONE 'utc')::date - interval '13 days'),
                  (now() AT TIME ZONE 'utc')::date,
                  interval '1 day'
                ) AS d(day)
                LEFT JOIN article_view_daily v
                  ON v.day = d.day::date
                  AND v.article_id IN (SELECT id FROM articles WHERE author_id = :author_id)
                GROUP BY d.day
                ORDER BY d.day ASC
                """
            ),
            {"author_id": author_id},
        )
    ).all()
    return [{"date": str(r.day), "views": int(r.views or 0)} for r in rows]


async def _recent_comments(session: SessionDep, author_id: int, limit: int = 8) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                "SELECT c.id, c.content, c.author_name, c.created_at, c.article_id, "
                "a.title AS article_title, a.slug AS article_slug "
                "FROM comments c JOIN articles a ON a.id = c.article_id "
                "WHERE a.author_id = :author_id AND c.is_approved = TRUE "
                "ORDER BY c.created_at DESC LIMIT :limit"
            ),
            {"author_id": author_id, "limit": limit},
        )
    ).all()
    return [
        {
            "id": r.id,
            "content": r.content,
            "authorName": r.author_name or "Reader",
            "createdAt": _iso(r.created_at),
            "articleId": r.article_id,
            "articleTitle": r.article_title,
            "articleSlug": r.article_slug,
        }
        for r in rows
    ]


async def _send_invite(session: SessionDep, intern_id: int, email: str, name: str, admin_id: Any) -> None:
    await session.execute(
        text(
            "UPDATE intern_invites SET consumed_at = (now() AT TIME ZONE 'utc') "
            "WHERE user_id = :user_id AND consumed_at IS NULL"
        ),
        {"user_id": intern_id},
    )
    token = secrets.token_hex(32)
    await session.execute(
        text(
            "INSERT INTO intern_invites (user_id, email, token_hash, expires_at, created_by) "
            "VALUES (:user_id, :email, :token_hash, "
            "((now() AT TIME ZONE 'utc') + interval '7 days'), :created_by)"
        ),
        {
            "user_id": intern_id,
            "email": email,
            "token_hash": _hash_token(token),
            "created_by": admin_id,
        },
    )
    invite_url = f"{_site_base()}/admin/intern-setup?token={token}"
    await send_intern_invite_email(email, name or "there", invite_url)


# ============================================================
# Admin: intern management
# ============================================================


@router.get("/admin/interns/overview", summary="Admin intern overview")
async def intern_overview(_admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to load intern overview"}):
        await ensure_intern_schema(session)
        row = _mapping(
            (
                await session.execute(
                    text(
                        "SELECT "
                        "(SELECT COUNT(*) FROM users WHERE role::text = 'intern')::int AS total_interns, "
                        "(SELECT COUNT(*) FROM users WHERE role::text = 'intern' AND is_active = TRUE)::int AS active_interns, "
                        "(SELECT COUNT(*) FROM users WHERE role::text = 'intern' AND invite_pending = TRUE)::int AS pending_invites, "
                        "(SELECT COUNT(*) FROM articles a JOIN users u ON u.id = a.author_id "
                        " WHERE u.role::text = 'intern' AND a.status::text = 'pending_review')::int AS pending_reviews"
                    )
                )
            ).first()
            or {}
        )
        return {
            "success": True,
            "overview": {
                "totalInterns": int(row.get("total_interns") or 0),
                "activeInterns": int(row.get("active_interns") or 0),
                "pendingInvites": int(row.get("pending_invites") or 0),
                "pendingReviews": int(row.get("pending_reviews") or 0),
            },
        }


@router.get("/admin/interns/submissions", summary="Intern submissions for review")
async def intern_submissions(
    request: Request, _admin: AdminUser, session: SessionDep
) -> Any:
    async with api_guard({"success": False, "message": "Failed to load submissions"}):
        await ensure_intern_schema(session)
        status = request.query_params.get("status") or "pending_review"
        rows = (
            await session.execute(
                text(
                    "SELECT a.id, a.title, a.slug, a.excerpt, a.image_url, a.status::text AS status, "
                    "a.submitted_at, a.reviewed_at, a.review_note, a.published_at, a.created_at, "
                    "a.updated_at, a.views, a.listen_count, a.author_id, "
                    "u.name AS intern_name, u.email AS intern_email, c.name AS category_name, "
                    "(SELECT COUNT(*) FROM comments cm WHERE cm.article_id = a.id AND cm.is_approved = TRUE)::int AS comments "
                    "FROM articles a JOIN users u ON u.id = a.author_id "
                    "LEFT JOIN categories c ON c.id = a.category_id "
                    "WHERE u.role::text = 'intern' "
                    "AND (:all_status OR a.status::text = :status) "
                    "ORDER BY COALESCE(a.submitted_at, a.updated_at) DESC LIMIT 100"
                ),
                {"all_status": status == "all", "status": status},
            )
        ).all()
        submissions = []
        for row in rows:
            item = _article_payload(row)
            d = _mapping(row)
            item["intern"] = {
                "id": d["author_id"],
                "name": d.get("intern_name") or "",
                "email": d.get("intern_email") or "",
            }
            submissions.append(item)
        return {"success": True, "submissions": submissions}


@router.get("/admin/interns", summary="List interns")
async def list_interns(_admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to load interns"}):
        await ensure_intern_schema(session)
        rows = (
            await session.execute(
                text(
                    INTERN_STATS_SELECT
                    + " WHERE u.role::text = 'intern' ORDER BY u.created_at DESC"
                )
            )
        ).all()
        return {
            "success": True,
            "interns": [_serialize_intern_row(_mapping(row)) for row in rows],
        }


@router.post("/admin/interns", status_code=201, summary="Invite a new intern")
async def create_intern(request: Request, admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to create intern"}):
        await ensure_intern_schema(session)
        body = await read_json_body(request)
        name = _normalize_name(body.get("name"))
        email = _normalize_email(body.get("email"))
        if not name:
            raise ApiError(400, {"success": False, "message": "Name must be between 2 and 80 characters"})
        if not _is_valid_email(email):
            raise ApiError(400, {"success": False, "message": "Enter a valid email address"})
        existing = (
            await session.execute(text("SELECT id FROM users WHERE email = :email"), {"email": email})
        ).first()
        if existing is not None:
            raise ApiError(409, {"success": False, "message": "An account with this email already exists."})
        password_hash = await asyncio.to_thread(hash_password, secrets.token_hex(32))
        intern_id = await session.scalar(
            text(
                "INSERT INTO users (email, password_hash, role, name, is_active, invite_pending, created_at, updated_at) "
                "VALUES (:email, :password_hash, 'intern'::\"UserRole\", :name, FALSE, TRUE, "
                "(now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')) RETURNING id"
            ),
            {"email": email, "password_hash": password_hash, "name": name},
        )
        try:
            await _send_invite(session, int(intern_id), email, name, admin.get("id"))
        except Exception:
            logger.exception("Send intern invite failed")
            raise ApiError(
                502,
                {"success": False, "message": "Could not send the invitation email. Please try again."},
            ) from None
        row = (
            await session.execute(text("SELECT * FROM users WHERE id = :id"), {"id": intern_id})
        ).first()
        return {
            "success": True,
            "message": f"Invitation email sent to {email}.",
            "intern": _serialize_intern_basic(_mapping(row)),
        }


@router.post("/admin/interns/{intern_id}/resend-invite", summary="Resend intern invite")
async def resend_intern_invite(intern_id: str, admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Could not resend the invitation email. Please try again."}):
        await ensure_intern_schema(session)
        parsed = js_parse_int(intern_id)
        if parsed is None:
            raise ApiError(400, {"success": False, "message": "Invalid intern ID"})
        row = (await session.execute(text("SELECT * FROM users WHERE id = :id"), {"id": parsed})).first()
        if row is None or row.role != "intern":
            raise ApiError(404, {"success": False, "message": "Intern not found"})
        if not row.invite_pending:
            raise ApiError(400, {"success": False, "message": "This intern has already set up their account."})
        try:
            await _send_invite(session, int(row.id), row.email, row.name or "there", admin.get("id"))
        except Exception:
            logger.exception("Resend intern invite failed")
            raise ApiError(
                502,
                {"success": False, "message": "Could not resend the invitation email. Please try again."},
            ) from None
        return {"success": True, "message": f"Invitation email resent to {row.email}."}


@router.patch("/admin/interns/{intern_id}/status", summary="Deactivate or reactivate intern")
async def update_intern_status(
    intern_id: str, request: Request, _admin: AdminUser, session: SessionDep
) -> Any:
    async with api_guard({"success": False, "message": "Failed to update intern status"}):
        await ensure_intern_schema(session)
        parsed = js_parse_int(intern_id)
        if parsed is None:
            raise ApiError(400, {"success": False, "message": "Invalid intern ID"})
        body = await read_json_body(request)
        if not isinstance(body.get("active"), bool):
            raise ApiError(400, {"success": False, "message": "active must be a boolean"})
        row = (await session.execute(text("SELECT * FROM users WHERE id = :id"), {"id": parsed})).first()
        if row is None or row.role != "intern":
            raise ApiError(404, {"success": False, "message": "Intern not found"})
        if row.invite_pending:
            raise ApiError(
                400,
                {"success": False, "message": "This intern has not finished setting up their account yet."},
            )
        updated = (
            await session.execute(
                text(
                    "UPDATE users SET is_active = :active, updated_at = (now() AT TIME ZONE 'utc') "
                    "WHERE id = :id RETURNING *"
                ),
                {"active": body["active"], "id": parsed},
            )
        ).first()
        if body["active"] is False:
            await session.execute(
                text("DELETE FROM admin_trusted_devices WHERE user_id = :id"), {"id": parsed}
            )
        return {"success": True, "intern": _serialize_intern_basic(_mapping(updated))}


@router.get("/admin/interns/{intern_id}/performance", summary="Intern performance")
async def intern_performance(intern_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to load intern performance"}):
        await ensure_intern_schema(session)
        parsed = js_parse_int(intern_id)
        if parsed is None:
            raise ApiError(400, {"success": False, "message": "Invalid intern ID"})
        intern_row = (
            await session.execute(
                text(INTERN_STATS_SELECT + " WHERE u.id = :id AND u.role::text = 'intern' LIMIT 1"),
                {"id": parsed},
            )
        ).first()
        if intern_row is None:
            raise ApiError(404, {"success": False, "message": "Intern not found"})
        article_rows = (
            await session.execute(
                text(
                    OWN_ARTICLE_SELECT
                    + " WHERE a.author_id = :id ORDER BY COALESCE(a.submitted_at, a.updated_at) DESC"
                ),
                {"id": parsed},
            )
        ).all()
        intern = _serialize_intern_row(_mapping(intern_row))
        return {
            "success": True,
            "intern": intern,
            "summary": intern["stats"],
            "dailyViews": await _daily_views(session, parsed),
            "articles": [_article_payload(row) for row in article_rows],
            "recentComments": await _recent_comments(session, parsed),
        }


async def _load_submission(session: SessionDep, article_id: int) -> dict[str, Any] | None:
    row = (
        await session.execute(
            text(
                "SELECT a.id, a.title, a.slug, a.status::text AS status, a.author_id "
                "FROM articles a JOIN users u ON u.id = a.author_id "
                "WHERE a.id = :id AND u.role::text = 'intern' LIMIT 1"
            ),
            {"id": article_id},
        )
    ).first()
    return _mapping(row) if row is not None else None


@router.post("/admin/interns/submissions/{article_id}/approve", summary="Publish intern submission")
async def approve_submission(article_id: str, admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to publish submission"}):
        await ensure_intern_schema(session)
        parsed = js_parse_int(article_id)
        if parsed is None:
            raise ApiError(400, {"success": False, "message": "Invalid submission ID"})
        submission = await _load_submission(session, parsed)
        if submission is None:
            raise ApiError(404, {"success": False, "message": "Intern submission not found"})
        if submission["status"] not in ("pending_review", "changes_requested"):
            raise ApiError(
                409, {"success": False, "message": "Only submissions waiting for review can be published."}
            )
        updated = (
            await session.execute(
                text(
                    "UPDATE articles SET status = 'published'::\"ArticleStatus\", "
                    "published_at = COALESCE(published_at, (now() AT TIME ZONE 'utc')), "
                    "reviewed_at = (now() AT TIME ZONE 'utc'), reviewed_by = :admin_id, "
                    "review_note = NULL, updated_at = (now() AT TIME ZONE 'utc') "
                    "WHERE id = :id RETURNING id, slug, status::text AS status, published_at"
                ),
                {"id": parsed, "admin_id": admin.get("id")},
            )
        ).first()
        a = _mapping(updated)
        return {
            "success": True,
            "message": "Article published.",
            "article": {
                "id": a["id"],
                "slug": a["slug"],
                "status": a["status"],
                "published_at": _iso(a.get("published_at")),
            },
        }


async def _review_with_note(
    session: SessionDep, admin: AdminUser, article_id: str, body: dict[str, Any], next_status: str, field: str, empty_message: str
) -> dict[str, Any]:
    await ensure_intern_schema(session)
    parsed = js_parse_int(article_id)
    if parsed is None:
        raise ApiError(400, {"success": False, "message": "Invalid submission ID"})
    note = str(body.get(field) or "").strip() if isinstance(body.get(field), str) else ""
    if len(note) < 3 or len(note) > 1000:
        raise ApiError(400, {"success": False, "message": empty_message})
    submission = await _load_submission(session, parsed)
    if submission is None:
        raise ApiError(404, {"success": False, "message": "Intern submission not found"})
    if submission["status"] not in ("pending_review", "changes_requested"):
        raise ApiError(
            409, {"success": False, "message": "This submission is no longer waiting for review."}
        )
    updated = (
        await session.execute(
            text(
                "UPDATE articles SET status = CAST(:status AS \"ArticleStatus\"), "
                "review_note = :note, reviewed_at = (now() AT TIME ZONE 'utc'), "
                "reviewed_by = :admin_id, updated_at = (now() AT TIME ZONE 'utc') "
                "WHERE id = :id RETURNING id, slug, status::text AS status, review_note"
            ),
            {"id": parsed, "status": next_status, "note": note, "admin_id": admin.get("id")},
        )
    ).first()
    a = _mapping(updated)
    return {
        "success": True,
        "message": "Changes requested from intern." if next_status == "changes_requested" else "Submission rejected.",
        "article": {"id": a["id"], "slug": a["slug"], "status": a["status"], "review_note": a.get("review_note")},
    }


@router.post("/admin/interns/submissions/{article_id}/request-changes", summary="Request changes")
async def request_changes(article_id: str, request: Request, admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to update submission"}):
        body = await read_json_body(request)
        return await _review_with_note(
            session, admin, article_id, body, "changes_requested", "note",
            "Write a short note explaining the requested changes.",
        )


@router.post("/admin/interns/submissions/{article_id}/reject", summary="Reject submission")
async def reject_submission(article_id: str, request: Request, admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to update submission"}):
        body = await read_json_body(request)
        return await _review_with_note(
            session, admin, article_id, body, "rejected", "reason",
            "Write a short reason for rejecting this submission.",
        )


# ============================================================
# Public: invitation setup
# ============================================================


async def _find_invite(session: SessionDep, token: str) -> dict[str, Any] | None:
    if not isinstance(token, str) or len(token) < 32:
        return None
    row = (
        await session.execute(
            text(
                "SELECT i.id, i.email, i.expires_at, i.consumed_at, u.id AS user_id, u.name, "
                "u.invite_pending, u.is_active FROM intern_invites i "
                "JOIN users u ON u.id = i.user_id "
                "WHERE i.token_hash = :token_hash AND i.consumed_at IS NULL "
                "AND i.expires_at > (now() AT TIME ZONE 'utc') AND u.invite_pending = TRUE LIMIT 1"
            ),
            {"token_hash": _hash_token(token)},
        )
    ).first()
    return _mapping(row) if row is not None else None


@router.get("/intern-invite/{token}", summary="Validate intern invitation")
async def get_invite(token: str, session: SessionDep) -> Any:
    async with api_guard({"success": False, "valid": False, "message": "Failed to check invitation"}):
        await ensure_intern_schema(session)
        invite = await _find_invite(session, token)
        if invite is None:
            raise ApiError(400, {"success": False, "valid": False, "message": "This invitation link is invalid or has expired."})
        return {
            "success": True,
            "valid": True,
            "name": invite.get("name") or "",
            "email": invite.get("email"),
            "expiresAt": _iso(invite.get("expires_at")),
        }


@router.post("/intern-invite/{token}/accept", summary="Accept intern invitation")
async def accept_invite(token: str, request: Request, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to set up account"}):
        await ensure_intern_schema(session)
        body = await read_json_body(request)
        password = body.get("password") if isinstance(body.get("password"), str) else ""
        if len(password) < 8:
            raise ApiError(400, {"success": False, "message": "Password must be at least 8 characters."})
        if len(password) > 128:
            raise ApiError(400, {"success": False, "message": "Password is too long."})
        invite = await _find_invite(session, token)
        if invite is None:
            raise ApiError(400, {"success": False, "message": "This invitation link is invalid or has expired."})
        password_hash = await asyncio.to_thread(hash_password, password)
        await session.execute(
            text(
                "UPDATE users SET password_hash = :password_hash, is_active = TRUE, "
                "invite_pending = FALSE, updated_at = (now() AT TIME ZONE 'utc') WHERE id = :id"
            ),
            {"password_hash": password_hash, "id": invite["user_id"]},
        )
        await session.execute(
            text(
                "UPDATE intern_invites SET consumed_at = (now() AT TIME ZONE 'utc') "
                "WHERE user_id = :id AND consumed_at IS NULL"
            ),
            {"id": invite["user_id"]},
        )
        return {"success": True, "message": "Your account is ready. You can sign in now."}


# ============================================================
# Intern workspace
# ============================================================


async def _fetch_own_article(session: SessionDep, intern_id: int, article_id: int) -> dict[str, Any] | None:
    row = (
        await session.execute(
            text(OWN_ARTICLE_SELECT + " WHERE a.id = :id AND a.author_id = :intern_id LIMIT 1"),
            {"id": article_id, "intern_id": intern_id},
        )
    ).first()
    return _mapping(row) if row is not None else None


async def _own_comments(session: SessionDep, article_id: int) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                "SELECT id, content, author_name, created_at FROM comments "
                "WHERE article_id = :article_id AND is_approved = TRUE "
                "ORDER BY created_at DESC LIMIT 100"
            ),
            {"article_id": article_id},
        )
    ).all()
    return [
        {
            "id": r.id,
            "content": r.content,
            "authorName": r.author_name or "Reader",
            "createdAt": _iso(r.created_at),
        }
        for r in rows
    ]


@router.get("/intern/stats", summary="Intern own stats")
async def intern_stats(intern: InternUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to load your stats"}):
        await ensure_intern_schema(session)
        stat = _mapping(
            (
                await session.execute(
                    text(
                        "SELECT COUNT(*)::int AS total, "
                        "COUNT(*) FILTER (WHERE status::text = 'draft')::int AS draft, "
                        "COUNT(*) FILTER (WHERE status::text = 'pending_review')::int AS pending, "
                        "COUNT(*) FILTER (WHERE status::text = 'changes_requested')::int AS changes_requested, "
                        "COUNT(*) FILTER (WHERE status::text = 'rejected')::int AS rejected, "
                        "COUNT(*) FILTER (WHERE status::text = 'published')::int AS published, "
                        "COALESCE(SUM(views), 0)::int AS total_views, "
                        "COALESCE(SUM(listen_count), 0)::int AS total_listens "
                        "FROM articles WHERE author_id = :id"
                    ),
                    {"id": intern["id"]},
                )
            ).first()
            or {}
        )
        comments = int(
            await session.scalar(
                text(
                    "SELECT COUNT(*) FROM comments c JOIN articles a ON a.id = c.article_id "
                    "WHERE a.author_id = :id AND c.is_approved = TRUE"
                ),
                {"id": intern["id"]},
            )
            or 0
        )
        recent = (
            await session.execute(
                text(
                    OWN_ARTICLE_SELECT
                    + " WHERE a.author_id = :id ORDER BY a.updated_at DESC LIMIT 5"
                ),
                {"id": intern["id"]},
            )
        ).all()
        published = int(stat.get("published") or 0)
        total_views = int(stat.get("total_views") or 0)
        return {
            "success": True,
            "stats": {
                "totalArticles": int(stat.get("total") or 0),
                "draft": int(stat.get("draft") or 0),
                "pending": int(stat.get("pending") or 0),
                "changesRequested": int(stat.get("changes_requested") or 0),
                "rejected": int(stat.get("rejected") or 0),
                "published": published,
                "totalViews": total_views,
                "avgViews": round(total_views / published) if published > 0 else 0,
                "comments": comments,
                "listens": int(stat.get("total_listens") or 0),
                "dailyViews": await _daily_views(session, intern["id"]),
                "recentArticles": [_article_payload(r) for r in recent],
                "recentComments": await _recent_comments(session, intern["id"]),
            },
        }


@router.get("/intern/articles", summary="Intern own articles")
async def intern_articles(intern: InternUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to load your articles"}):
        await ensure_intern_schema(session)
        rows = (
            await session.execute(
                text(OWN_ARTICLE_SELECT + " WHERE a.author_id = :id ORDER BY a.updated_at DESC"),
                {"id": intern["id"]},
            )
        ).all()
        return {"success": True, "articles": [_article_payload(r) for r in rows]}


@router.get("/intern/articles/{article_id}", summary="Intern own article detail")
async def intern_article_detail(article_id: str, intern: InternUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to load article"}):
        await ensure_intern_schema(session)
        parsed = js_parse_int(article_id)
        if parsed is None:
            raise ApiError(400, {"success": False, "message": "Invalid article ID"})
        row = await _fetch_own_article(session, intern["id"], parsed)
        if row is None:
            raise ApiError(404, {"success": False, "message": "Article not found"})
        full = (
            await session.execute(
                text(
                    "SELECT content, youtube_url, author_name FROM articles "
                    "WHERE id = :id AND author_id = :intern_id"
                ),
                {"id": parsed, "intern_id": intern["id"]},
            )
        ).first()
        payload = _article_payload(row)
        payload["content"] = (full.content if full else "") or ""
        payload["youtubeUrl"] = full.youtube_url if full else None
        payload["authorName"] = (full.author_name if full else None) or intern["name"]
        payload["commentsList"] = await _own_comments(session, parsed)
        return {"success": True, "article": payload}


@router.get("/intern/articles/{article_id}/comments", summary="Comments on intern article")
async def intern_article_comments(article_id: str, intern: InternUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to load comments"}):
        await ensure_intern_schema(session)
        parsed = js_parse_int(article_id)
        if parsed is None:
            raise ApiError(400, {"success": False, "message": "Invalid article ID"})
        if await _fetch_own_article(session, intern["id"], parsed) is None:
            raise ApiError(404, {"success": False, "message": "Article not found"})
        return {"success": True, "comments": await _own_comments(session, parsed)}


def _validate_article_input(body: dict[str, Any], partial: bool = False) -> tuple[dict[str, Any] | None, str | None]:
    out: dict[str, Any] = {}
    if not partial or "title" in body:
        title = body.get("title").strip() if isinstance(body.get("title"), str) else ""
        if len(title) < 3 or len(title) > 200:
            return None, "Title must be between 3 and 200 characters."
        out["title"] = title
    if not partial or "content" in body:
        content = body.get("content", "")
        if content is not None and not isinstance(content, str):
            return None, "Content must be text."
        out["content"] = content if isinstance(content, str) else ""
    if "excerpt" in body and body.get("excerpt") is not None:
        if not isinstance(body.get("excerpt"), str):
            return None, "Summary must be text."
        excerpt = body["excerpt"].strip()
        if len(excerpt) > 500:
            return None, "Summary must be 500 characters or fewer."
        out["excerpt"] = excerpt
    elif "excerpt" in body:
        out["excerpt"] = ""
    if "imageUrl" in body:
        image = body.get("imageUrl")
        if image is not None and not isinstance(image, str):
            return None, "Image URL must be text."
        image_url = image.strip() if isinstance(image, str) else ""
        if len(image_url) > 1000:
            return None, "Image URL is too long."
        out["imageUrl"] = image_url or None
    if not partial or "categoryId" in body:
        raw = body.get("categoryId")
        try:
            category_id = int(raw)
        except (TypeError, ValueError):
            category_id = 0
        if category_id <= 0:
            return None, "Choose a category for this article."
        out["categoryId"] = category_id
    return out, None


@router.post("/intern/articles", status_code=201, summary="Create intern draft")
async def create_intern_article(request: Request, intern: InternUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to save draft"}):
        await ensure_intern_schema(session)
        body = await read_json_body(request)
        data, error = _validate_article_input(body)
        if error or data is None:
            raise ApiError(400, {"success": False, "message": error})
        category = (
            await session.execute(
                text("SELECT id, name FROM categories WHERE id = :id"),
                {"id": data["categoryId"]},
            )
        ).first()
        if category is None:
            raise ApiError(400, {"success": False, "message": "Category not found."})
        slug = await _unique_slug(session, data["title"])
        article_id = await session.scalar(
            text(
                "INSERT INTO articles (title, slug, content, excerpt, image_url, author_name, "
                "author_id, category_id, status, is_breaking, is_featured, views, listen_count, "
                "created_at, updated_at) VALUES (:title, :slug, :content, :excerpt, :image_url, :author_name, "
                ":author_id, :category_id, 'draft'::\"ArticleStatus\", FALSE, FALSE, 0, 0, "
                "(now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')) RETURNING id"
            ),
            {
                "title": data["title"],
                "slug": slug,
                "content": data.get("content", ""),
                "excerpt": data.get("excerpt") or None,
                "image_url": data.get("imageUrl"),
                "author_name": intern["name"] or intern["email"],
                "author_id": intern["id"],
                "category_id": data["categoryId"],
            },
        )
        row = await _fetch_own_article(session, intern["id"], int(article_id))
        payload = _article_payload(row)
        payload["content"] = data.get("content", "")
        return {"success": True, "article": payload}


@router.put("/intern/articles/{article_id}", summary="Update intern draft")
async def update_intern_article(article_id: str, request: Request, intern: InternUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to save draft"}):
        await ensure_intern_schema(session)
        parsed = js_parse_int(article_id)
        if parsed is None:
            raise ApiError(400, {"success": False, "message": "Invalid article ID"})
        existing = (
            await session.execute(
                text("SELECT * FROM articles WHERE id = :id AND author_id = :intern_id"),
                {"id": parsed, "intern_id": intern["id"]},
            )
        ).first()
        if existing is None:
            raise ApiError(404, {"success": False, "message": "Article not found"})
        if existing.status not in ("draft", "changes_requested"):
            raise ApiError(409, {"success": False, "message": "This article can no longer be edited."})
        body = await read_json_body(request)
        data, error = _validate_article_input(body, partial=True)
        if error or data is None:
            raise ApiError(400, {"success": False, "message": error})
        sets: list[str] = []
        params: dict[str, Any] = {"id": parsed}
        if "title" in data:
            sets.append("title = :title")
            params["title"] = data["title"]
            if data["title"] != existing.title:
                sets.append("slug = :slug")
                params["slug"] = await _unique_slug(session, data["title"], exclude_id=parsed)
        if "content" in data:
            sets.append("content = :content")
            params["content"] = data["content"]
        if "excerpt" in data:
            sets.append("excerpt = :excerpt")
            params["excerpt"] = data["excerpt"] or None
        if "imageUrl" in data:
            sets.append("image_url = :image_url")
            params["image_url"] = data["imageUrl"]
        if "categoryId" in data:
            category = (
                await session.execute(
                    text("SELECT id FROM categories WHERE id = :id"), {"id": data["categoryId"]}
                )
            ).first()
            if category is None:
                raise ApiError(400, {"success": False, "message": "Category not found."})
            sets.append("category_id = :category_id")
            params["category_id"] = data["categoryId"]
        sets.append("updated_at = (now() AT TIME ZONE 'utc')")
        if sets:
            await session.execute(
                text(f"UPDATE articles SET {', '.join(sets)} WHERE id = :id"), params
            )
        row = await _fetch_own_article(session, intern["id"], parsed)
        payload = _article_payload(row)
        full = (
            await session.execute(
                text("SELECT content FROM articles WHERE id = :id"), {"id": parsed}
            )
        ).first()
        payload["content"] = full.content if full else ""
        return {"success": True, "article": payload}


@router.post("/intern/articles/{article_id}/submit", summary="Submit intern draft for review")
async def submit_intern_article(article_id: str, intern: InternUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Failed to submit article"}):
        await ensure_intern_schema(session)
        parsed = js_parse_int(article_id)
        if parsed is None:
            raise ApiError(400, {"success": False, "message": "Invalid article ID"})
        existing = (
            await session.execute(
                text("SELECT * FROM articles WHERE id = :id AND author_id = :intern_id"),
                {"id": parsed, "intern_id": intern["id"]},
            )
        ).first()
        if existing is None:
            raise ApiError(404, {"success": False, "message": "Article not found"})
        if existing.status not in ("draft", "changes_requested"):
            raise ApiError(409, {"success": False, "message": "This article has already been submitted."})
        title = (existing.title or "").strip()
        if len(title) < 3 or len(title) > 200:
            raise ApiError(400, {"success": False, "message": "Title must be between 3 and 200 characters."})
        if len(_text_from_html(existing.content)) < 20:
            raise ApiError(
                400,
                {"success": False, "message": "Write at least 20 characters of content before submitting."},
            )
        await session.execute(
            text(
                "UPDATE articles SET status = 'pending_review'::\"ArticleStatus\", "
                "submitted_at = (now() AT TIME ZONE 'utc'), review_note = NULL, "
                "reviewed_at = NULL, reviewed_by = NULL, updated_at = (now() AT TIME ZONE 'utc') "
                "WHERE id = :id"
            ),
            {"id": parsed},
        )
        review_url = f"{_site_base()}/admin/tools/interns?tab=submissions"
        try:
            await send_intern_submission_email(
                intern["name"] or intern["email"], title, existing.excerpt or "", review_url
            )
        except Exception:
            logger.warning("Intern submission email failed", exc_info=True)
        row = await _fetch_own_article(session, intern["id"], parsed)
        payload = _article_payload(row)
        payload["content"] = existing.content or ""
        return {"success": True, "message": "Submitted for review.", "article": payload}


__all__ = ["router"]

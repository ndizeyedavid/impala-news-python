"""Newsletter subscription + admin broadcast/digest/job routes."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import delete, select, update

from app.core.config import settings
from app.core.deps import AdminUser, SessionDep
from app.core.errors import ApiError, TextError, json_response
from app.core.http import api_guard, read_json_body
from app.core.jsutil import js_number, js_parse_int, js_truthy, utcnow
from app.core.public_cache import public_cache
from app.core.sql import rowcount
from app.models.communications import EmailBroadcast, EmailJob, NewsletterSubscriber
from app.models.content import Article, Category
from app.schemas.serializers import (
    serialize_broadcast,
    serialize_email_job,
    serialize_subscriber,
)
from app.services.email_jobs import email_job_manager
from app.services.email_template import build_email, digest_body, site_base, unsubscribe_url
from app.services.mail import send_email
from app.services.newsletter_service import (
    compose_broadcast,
    unsubscribe_headers,
    unsubscribe_html,
    welcome_email_html,
    welcome_subject,
)
from app.services.text import is_email

logger = logging.getLogger("impala.newsletter")
router = APIRouter(prefix="/newsletter", tags=["Newsletter"])


@router.post("/subscribe", status_code=201, summary="Subscribe to the newsletter")
async def subscribe(request: Request, session: SessionDep) -> Any:
    body = await read_json_body(request)
    try:
        email = body.get("email")
        name = body.get("name")
        trimmed = str(email or "").strip().lower()
        if not trimmed or not is_email(trimmed):
            raise ApiError(400, {"success": False, "message": "A valid email is required"})
        existing = await session.scalar(
            select(NewsletterSubscriber).where(NewsletterSubscriber.email == trimmed)
        )
        if existing and existing.is_active:
            return json_response({"success": True, "message": "You are already subscribed!"}, status_code=200)
        if existing and not existing.is_active:
            existing.is_active = True
            await session.flush()
        else:
            subscriber = NewsletterSubscriber(
                email=trimmed,
                name=str(name).strip() if js_truthy(name) else None,
                is_active=True,
                subscribed_at=utcnow(),
            )
            session.add(subscriber)
            await session.flush()
        # Persist the subscription before attempting the welcome email.
        await session.commit()

        confirm_email: dict[str, Any] = {"sent": False, "error": None}
        try:
            html = welcome_email_html(trimmed, name)
            await send_email(
                to=trimmed,
                subject=welcome_subject(),
                headers=unsubscribe_headers(trimmed),
                html=html,
            )
            confirm_email = {"sent": True, "error": None}
        except Exception as exc:
            msg = str(exc) or "Email send failed"
            logger.error("Confirmation email failed: %s", msg)
            confirm_email = {"sent": False, "error": msg}
        return json_response(
            {"success": True, "message": "Subscribed successfully!", "confirmEmail": confirm_email},
            status_code=201,
        )
    except ApiError:
        raise
    except Exception:
        logger.exception("Newsletter subscribe error")
        raise ApiError(500, {"success": False, "message": "Server error"}) from None


@router.get("/unsubscribe", summary="One-click unsubscribe page")
async def unsubscribe(request: Request, session: SessionDep) -> Response:
    email = str(request.query_params.get("email") or "").strip().lower()
    try:
        if email:
            await session.execute(
                update(NewsletterSubscriber)
                .where(NewsletterSubscriber.email == email)
                .values(is_active=False)
            )
            public_cache.clear()
        return HTMLResponse(content=unsubscribe_html(), status_code=200)
    except Exception:
        logger.exception("Unsubscribe error")
        raise TextError(500, "Unsubscribe failed.", media_type="text/html; charset=utf-8") from None


@router.get("", summary="List newsletter subscribers (admin)")
async def list_subscribers(_admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        subscribers = list(
            (
                await session.scalars(
                    select(NewsletterSubscriber).order_by(NewsletterSubscriber.subscribed_at.desc())
                )
            ).all()
        )
        return {"success": True, "subscribers": [serialize_subscriber(s) for s in subscribers]}


@router.patch("/{subscriber_id}/toggle", summary="Toggle subscriber active state (admin)")
async def toggle_subscriber(subscriber_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        parsed_id = js_parse_int(subscriber_id)
        if parsed_id is None:
            raise ValueError("Invalid id")
        sub = await session.get(NewsletterSubscriber, parsed_id)
        if sub is None:
            raise ApiError(404, {"success": False, "message": "Not found"})
        sub.is_active = not sub.is_active
        await session.flush()
        return {"success": True, "subscriber": serialize_subscriber(sub)}


@router.delete("/{subscriber_id}", summary="Delete subscriber (admin)")
async def delete_subscriber(subscriber_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        parsed_id = js_parse_int(subscriber_id)
        if parsed_id is None:
            raise ValueError("Invalid id")
        result = await session.execute(
            delete(NewsletterSubscriber).where(NewsletterSubscriber.id == parsed_id)
        )
        if rowcount(result) == 0:
            raise ValueError("Subscriber not found")
        return {"success": True, "message": "Subscriber removed"}


@router.get("/broadcasts", summary="Broadcast history (admin)")
async def list_broadcasts(_admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        rows = list(
            (
                await session.scalars(
                    select(EmailBroadcast).order_by(EmailBroadcast.created_at.desc()).limit(50)
                )
            ).all()
        )
        return {"success": True, "broadcasts": [serialize_broadcast(b) for b in rows]}


@router.post("/preview", summary="Preview composed broadcast email (admin)")
async def preview_broadcast(request: Request, _admin: AdminUser) -> Any:
    body = await read_json_body(request)
    if not isinstance(body, dict):
        body = {}
    html = compose_broadcast(body).replace("__UNSUB__", unsubscribe_url("reader@example.com"))
    return {"success": True, "html": html}


@router.get("/jobs/{job_id}", summary="Poll newsletter delivery job (admin)")
async def get_email_job(job_id: str, _admin: AdminUser, session: SessionDep) -> Any:
    async with api_guard({"success": False, "message": "Server error"}):
        parsed_id = js_parse_int(job_id)
        if parsed_id is None:
            raise ApiError(404, {"success": False, "message": "Job not found"})
        job = await session.get(EmailJob, parsed_id)
        if job is None:
            raise ApiError(404, {"success": False, "message": "Job not found"})
        if job.status in ("queued", "running") and not email_job_manager.is_running(parsed_id):
            await email_job_manager.start(parsed_id)
            session.expire_all()
            job = await session.get(EmailJob, parsed_id)
            if job is None:
                raise ApiError(404, {"success": False, "message": "Job not found"})
        return {"success": True, "job": serialize_email_job(job)}


async def _broadcast_recipients(session, audience: Any, emails: Any) -> list[str]:
    overrides = settings.broadcast_overrides
    if overrides:
        return list(overrides)
    if audience == "custom":
        raw = emails if isinstance(emails, list) else str(emails or "").split(",")
        targets = [str(item).strip().lower() for item in raw]
        targets = [item for item in targets if item]
        if not targets:
            return []
        subs = list(
            (
                await session.scalars(
                    select(NewsletterSubscriber).where(NewsletterSubscriber.email.in_(targets))
                )
            ).all()
        )
        if subs:
            return [sub.email for sub in subs]
        return targets
    if audience == "inactive":
        subs = list(
            (
                await session.scalars(
                    select(NewsletterSubscriber).where(NewsletterSubscriber.is_active.is_(False))
                )
            ).all()
        )
        return [sub.email for sub in subs]
    if audience == "all":
        subs = list(
            (
                await session.scalars(select(NewsletterSubscriber).order_by(NewsletterSubscriber.id.asc()))
            ).all()
        )
        return [sub.email for sub in subs]
    subs = list(
        (
            await session.scalars(
                select(NewsletterSubscriber).where(NewsletterSubscriber.is_active.is_(True))
            )
        ).all()
    )
    return [sub.email for sub in subs]


@router.post("/send", summary="Start a broadcast email job (admin)")
async def send_broadcast(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "message": "Server error"}):
        subject = body.get("subject")
        body_html = body.get("bodyHtml")
        html = compose_broadcast(body) if js_truthy(body_html) else body.get("html")
        if not js_truthy(subject) or not js_truthy(html):
            raise ApiError(400, {"success": False, "message": "A subject and a message are required"})
        job_type = body.get("type", "custom")
        audience = body.get("audience", "active")
        if not isinstance(job_type, str) or not isinstance(audience, str):
            raise TypeError("Invalid job metadata")
        recipients = await _broadcast_recipients(session, audience, body.get("emails"))
        if not recipients:
            return {"success": True, "sent": 0, "failed": 0, "message": "No recipients found."}
        now = utcnow()
        job = EmailJob(
            kind="broadcast",
            status="queued",
            subject=str(subject),
            type=job_type,
            audience=audience,
            total=len(recipients),
            sent=0,
            failed=0,
            article_count=None,
            payload=json.dumps({"html": str(html), "recipients": recipients}, ensure_ascii=False),
            error=None,
            created_at=now,
            updated_at=now,
        )
        session.add(job)
        await session.flush()
        job_id = job.id
        await session.commit()
        await email_job_manager.start(job_id)
        return json_response(
            {
                "success": True,
                "status": "queued",
                "jobId": job_id,
                "total": len(recipients),
                "sent": 0,
                "failed": 0,
            },
            status_code=202,
        )


@router.post("/send-digest", summary="Start a digest email job (admin)")
async def send_digest(request: Request, _admin: AdminUser, session: SessionDep) -> Any:
    body = await read_json_body(request)
    async with api_guard({"success": False, "message": "Server error"}):
        subject = body.get("subject")
        since_raw = body.get("sinceDays", 7)
        since_number = js_number(since_raw)
        if since_number is None:
            raise ValueError("Invalid sinceDays")
        limit_raw = body.get("limit", 10)
        limit_number = js_number(limit_raw)
        if limit_number is None or not float(limit_number).is_integer():
            raise ValueError("Invalid limit")
        limit = int(limit_number)
        since = utcnow() - timedelta(milliseconds=since_number * 86400000.0)

        query = (
            select(Article, Category)
            .join(Category, Article.category_id == Category.id)
            .where(Article.status == "published", Article.published_at >= since)
            .order_by(Article.published_at.desc())
        )
        if limit >= 0:
            rows = list((await session.execute(query.limit(limit))).all())
        else:
            rows = list((await session.execute(query.limit(abs(limit)))).all())
            rows.reverse()
        if not rows:
            return {"success": True, "sent": 0, "message": "No recent articles to send."}

        articles = [
            {
                "id": article.id,
                "title": article.title,
                "excerpt": article.excerpt,
                "slug": article.slug,
                "imageUrl": article.image_url,
                "category": {"name": category.name, "nameRw": category.name_rw},
            }
            for article, category in rows
        ]
        html = build_email(
            email="__UNSUB__",
            preheader=articles[0]["title"],
            kicker="The Rwanda Briefing",
            headline="Stories you may have missed.",
            body_html=digest_body(articles, "A roundup of what happened this week in Rwanda and beyond."),
            cta={"label": "See all the news", "url": site_base()},
        )
        email_subject = str(subject) if js_truthy(subject) else "Impala News: the stories you may have missed"
        history_subject = str(subject) if js_truthy(subject) else "Impala.News: weekly digest"
        recipients = settings.broadcast_overrides
        if not recipients:
            subs = list(
                (
                    await session.scalars(
                        select(NewsletterSubscriber)
                        .where(NewsletterSubscriber.is_active.is_(True))
                        .order_by(NewsletterSubscriber.id.asc())
                    )
                ).all()
            )
            recipients = [sub.email for sub in subs]
        now = utcnow()
        job = EmailJob(
            kind="digest",
            status="queued",
            subject=history_subject,
            type="digest",
            audience="active",
            total=len(recipients),
            sent=0,
            failed=0,
            article_count=len(articles),
            payload=json.dumps(
                {"html": html, "emailSubject": email_subject, "recipients": list(recipients)},
                ensure_ascii=False,
            ),
            error=None,
            created_at=now,
            updated_at=now,
        )
        session.add(job)
        await session.flush()
        job_id = job.id
        await session.commit()
        await email_job_manager.start(job_id)
        return json_response(
            {
                "success": True,
                "status": "queued",
                "jobId": job_id,
                "total": len(recipients),
                "sent": 0,
                "failed": 0,
                "articles": len(articles),
            },
            status_code=202,
        )


__all__ = ["router"]

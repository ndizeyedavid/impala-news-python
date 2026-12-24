"""Background newsletter broadcast/digest job runner with DB persistence."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from sqlalchemy import update

from app.core.database import SessionLocal
from app.core.jsutil import utcnow
from app.models.communications import EmailBroadcast, EmailJob
from app.services.mail import deliver_one

logger = logging.getLogger("impala.email_jobs")


class EmailJobManager:
    def __init__(self) -> None:
        self._tasks: dict[int, asyncio.Task[Any]] = {}
        self._lock = asyncio.Lock()

    def is_running(self, job_id: int) -> bool:
        task = self._tasks.get(job_id)
        return bool(task and not task.done())

    async def start(self, job_id: int) -> None:
        async with self._lock:
            existing = self._tasks.get(job_id)
            if existing and not existing.done():
                return
            task = asyncio.create_task(self._run(job_id))
            self._tasks[job_id] = task
            task.add_done_callback(lambda finished, jid=job_id: self._cleanup(jid, finished))

    def _cleanup(self, job_id: int, task: asyncio.Task[Any]) -> None:
        if self._tasks.get(job_id) is task:
            self._tasks.pop(job_id, None)

    async def _run(self, job_id: int) -> None:
        try:
            async with SessionLocal() as session:
                job = await session.get(EmailJob, job_id)
                if job is None:
                    return
                payload = json.loads(job.payload or "{}")
                recipients: list[str] = [str(e) for e in payload.get("recipients", [])]
                html = str(payload.get("html") or "")
                email_subject = str(payload.get("emailSubject") or job.subject)
                job.status = "running"
                job.error = None
                job.updated_at = utcnow()
                await session.commit()
                sent = int(job.sent)
                failed = int(job.failed)
                total = len(recipients)
                start_index = sent + failed

            for index in range(start_index, total):
                email = recipients[index]
                try:
                    await deliver_one(email, email_subject, html)
                    sent += 1
                except Exception as exc:
                    failed += 1
                    logger.error("Broadcast failed for %s: %s", email, exc)
                async with SessionLocal() as session:
                    await session.execute(
                        update(EmailJob)
                        .where(EmailJob.id == job_id)
                        .values(sent=sent, failed=failed, updated_at=utcnow())
                    )
                    await session.commit()

            now = utcnow()
            async with SessionLocal() as session:
                job = await session.get(EmailJob, job_id)
                if job is None:
                    return
                broadcast = EmailBroadcast(
                    subject=job.subject,
                    type=job.type,
                    audience=job.audience,
                    recipient_count=sent,
                    status="partial" if failed else "sent",
                    created_at=now,
                )
                session.add(broadcast)
                job.sent = sent
                job.failed = failed
                job.status = "completed"
                job.error = None
                job.updated_at = now
                await session.commit()
        except asyncio.CancelledError:
            await self._mark_failed(job_id, "Job cancelled")
            raise
        except Exception as exc:
            logger.exception("Email job %s failed", job_id)
            await self._mark_failed(job_id, str(exc) or "Email job failed")

    async def _mark_failed(self, job_id: int, message: str) -> None:
        try:
            async with SessionLocal() as session:
                await session.execute(
                    update(EmailJob)
                    .where(EmailJob.id == job_id)
                    .values(status="failed", error=message[:500], updated_at=utcnow())
                )
                await session.commit()
        except Exception:
            logger.exception("Could not mark email job %s failed", job_id)

    async def cancel_all(self) -> None:
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


email_job_manager = EmailJobManager()

__all__ = ["EmailJobManager", "email_job_manager"]

"""HTTP entrypoint for the Impala News video render worker.

The render endpoint is asynchronous: POST /render queues a job and returns a
job id immediately, and GET /job/<id> reports progress and the final result.
Long renders (several minutes on small CPUs) therefore never depend on a
single long-lived HTTP connection or proxy timeout.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

from renderer import WorkerError, env_value, render_video

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def load_env_file(path: str) -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


load_env_file(os.path.join(BASE_DIR, ".env"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("impala.video.worker")

RENDER_LOCK = threading.Lock()
JOBS: Dict[str, Dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
JOB_TTL_SECONDS = 60 * 60
MAX_JOBS = 60
MAX_BODY_BYTES = 4 * 1024 * 1024


def cleanup_jobs() -> None:
    now = time.time()
    with JOBS_LOCK:
        for job_id in list(JOBS):
            job = JOBS[job_id]
            if (
                job["status"] in ("ready", "failed")
                and now - float(job.get("finishedAt") or now) > JOB_TTL_SECONDS
            ):
                JOBS.pop(job_id, None)
        while len(JOBS) > MAX_JOBS:
            oldest = min(JOBS, key=lambda key: float(JOBS[key].get("createdAt") or 0))
            JOBS.pop(oldest, None)


def run_job(job_id: str, payload: Dict[str, Any]) -> None:
    article_id = (payload.get("article") or {}).get("id")
    started_at = time.time()
    with RENDER_LOCK:
        with JOBS_LOCK:
            if job_id not in JOBS:
                return
            JOBS[job_id]["status"] = "rendering"
            JOBS[job_id]["startedAt"] = started_at
        logger.info("Render started for article %s (job %s)", article_id, job_id)
        try:
            result = render_video(payload)
            with JOBS_LOCK:
                if job_id in JOBS:
                    JOBS[job_id].update(
                        status="ready",
                        result=result,
                        finishedAt=time.time(),
                    )
            logger.info(
                "Render finished for article %s in %.1fs",
                article_id,
                time.time() - started_at,
            )
        except WorkerError as exc:
            logger.error("Render failed: %s", exc)
            with JOBS_LOCK:
                if job_id in JOBS:
                    JOBS[job_id].update(
                        status="failed",
                        error=str(exc)[:600],
                        finishedAt=time.time(),
                    )
        except Exception as exc:
            logger.error("Render crashed: %s\n%s", exc, traceback.format_exc())
            with JOBS_LOCK:
                if job_id in JOBS:
                    JOBS[job_id].update(
                        status="failed",
                        error="Video render failed",
                        finishedAt=time.time(),
                    )


class VideoWorkerHandler(BaseHTTPRequestHandler):
    server_version = "ImpalaVideoWorker/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _send(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        token = env_value("WORKER_TOKEN")
        if not token:
            return True
        header = str(self.headers.get("Authorization") or "")
        return header == "Bearer " + token

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/health", "/"):
            self._send(
                200,
                {
                    "ok": True,
                    "service": "impala-video-worker",
                    "ffmpeg": bool(shutil.which("ffmpeg")),
                    "ffprobe": bool(shutil.which("ffprobe")),
                    "aiProvider": env_value("AI_PROVIDER", "groq"),
                    "ttsConfigured": bool(
                        env_value("TTS_API_URL") and env_value("TTS_API_TOKEN")
                    ),
                    "cloudinaryConfigured": bool(
                        env_value("CLOUDINARY_CLOUD_NAME")
                        and env_value("CLOUDINARY_UPLOAD_PRESET")
                    ),
                },
            )
            return
        if path.startswith("/job/"):
            if not self._authorized():
                self._send(401, {"success": False, "error": "Unauthorized"})
                return
            cleanup_jobs()
            job_id = path[len("/job/") :].strip()
            with JOBS_LOCK:
                job = dict(JOBS[job_id]) if job_id in JOBS else None
            if not job:
                self._send(404, {"success": False, "error": "Job not found"})
                return
            payload: Dict[str, Any] = {
                "success": job["status"] != "failed",
                "jobId": job_id,
                "status": job["status"],
            }
            if job.get("result") is not None:
                payload["result"] = job["result"]
            if job.get("error"):
                payload["error"] = job["error"]
            self._send(200, payload)
            return
        self._send(404, {"success": False, "error": "Not found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path != "/render":
            self._send(404, {"success": False, "error": "Not found"})
            return
        if not self._authorized():
            self._send(401, {"success": False, "error": "Unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send(400, {"success": False, "error": "Invalid request body"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception as exc:
            self._send(400, {"success": False, "error": f"Invalid JSON: {exc}"})
            return
        if not isinstance(payload, dict) or not isinstance(payload.get("article"), dict):
            self._send(400, {"success": False, "error": "article payload is required"})
            return

        cleanup_jobs()
        job_id = uuid.uuid4().hex
        now = time.time()
        with JOBS_LOCK:
            JOBS[job_id] = {
                "status": "queued",
                "createdAt": now,
                "finishedAt": None,
                "result": None,
                "error": None,
            }
        worker = threading.Thread(
            target=run_job, args=(job_id, payload), name=f"render-{job_id[:8]}", daemon=True
        )
        worker.start()
        self._send(202, {"success": True, "jobId": job_id, "status": "queued"})


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    host = env_value("HOST", "0.0.0.0")
    port = int(env_value("PORT", "80") or 80)
    server = ReusableThreadingHTTPServer((host, port), VideoWorkerHandler)
    logger.info("Impala video worker listening on http://%s:%s", host, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

"""HTTP entrypoint for the Impala News video render worker."""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import traceback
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
MAX_BODY_BYTES = 4 * 1024 * 1024


class VideoWorkerHandler(BaseHTTPRequestHandler):
    server_version = "ImpalaVideoWorker/1.0"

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
        if path not in ("/health", "/"):
            self._send(404, {"success": False, "error": "Not found"})
            return
        self._send(
            200,
            {
                "ok": True,
                "service": "impala-video-worker",
                "ffmpeg": bool(shutil.which("ffmpeg")),
                "ffprobe": bool(shutil.which("ffprobe")),
                "aiProvider": env_value("AI_PROVIDER", "groq"),
                "ttsConfigured": bool(env_value("TTS_API_URL") and env_value("TTS_API_TOKEN")),
                "cloudinaryConfigured": bool(
                    env_value("CLOUDINARY_CLOUD_NAME")
                    and env_value("CLOUDINARY_UPLOAD_PRESET")
                ),
            },
        )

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

        try:
            with RENDER_LOCK:
                logger.info(
                    "Render requested for article %s",
                    (payload.get("article") or {}).get("id"),
                )
                result = render_video(payload)
            self._send(200, result)
        except WorkerError as exc:
            logger.error("Render failed: %s", exc)
            self._send(500, {"success": False, "error": str(exc)[:600]})
        except Exception as exc:
            logger.error("Render crashed: %s\n%s", exc, traceback.format_exc())
            self._send(500, {"success": False, "error": "Video render failed"})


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

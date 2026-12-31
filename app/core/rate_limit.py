"""In-memory sliding-window rate limiter (parity with Express routers)."""

from __future__ import annotations

import time

from fastapi import Request

WINDOW_MS = 10 * 60 * 1000


def client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for") or ""
    first = forwarded.split(",")[0].strip()
    if first:
        return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class RateLimiter:
    def __init__(self, max_per_window: int, window_ms: int = WINDOW_MS):
        self.max_per_window = max_per_window
        self.window_ms = window_ms
        self._recent: dict[str, list[float]] = {}

    def reset(self) -> None:
        self._recent.clear()

    def allowed(self, request: Request) -> bool:
        who = client_key(request)
        now = time.time() * 1000.0
        times = [t for t in self._recent.get(who, []) if now - t < self.window_ms]
        if len(times) >= self.max_per_window:
            self._recent[who] = times
            return False
        times.append(now)
        self._recent[who] = times
        if len(self._recent) > 5000:
            for key in list(self._recent):
                if not any(now - t < self.window_ms for t in self._recent[key]):
                    del self._recent[key]
        return True


contact_rate_limiter = RateLimiter(max_per_window=3)
feedback_rate_limiter = RateLimiter(max_per_window=5)
ai_summary_rate_limiter = RateLimiter(max_per_window=20)
ai_summary_feedback_rate_limiter = RateLimiter(max_per_window=30)
ai_ask_rate_limiter = RateLimiter(max_per_window=25)
ai_chat_rate_limiter = RateLimiter(max_per_window=40)
ai_title_rate_limiter = RateLimiter(max_per_window=40)

__all__ = [
    "RateLimiter",
    "ai_ask_rate_limiter",
    "ai_chat_rate_limiter",
    "ai_summary_feedback_rate_limiter",
    "ai_summary_rate_limiter",
    "ai_title_rate_limiter",
    "client_key",
    "contact_rate_limiter",
    "feedback_rate_limiter",
]

"""Request parsing helpers that stay permissive like Express."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Request

from app.core.errors import ApiError, GlobalError, TextError

logger = logging.getLogger("impala.routes")


async def read_json_body(request: Request) -> dict[str, Any]:
    """Parse JSON or urlencoded bodies like Express' json/urlencoded middleware."""
    content_type = request.headers.get("content-type", "")
    mime = content_type.split(";", 1)[0].strip().lower()

    if mime == "application/json" or mime.endswith("+json"):
        raw = await request.body()
        if not raw or not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except Exception as exc:  # malformed JSON -> global 500 envelope
            raise GlobalError(str(exc)) from exc
        if isinstance(data, dict):
            return data
        if isinstance(data, list):
            # Express strict JSON accepts arrays; field lookups yield undefined.
            return {}
        raise GlobalError("Unexpected token in JSON")

    if mime == "application/x-www-form-urlencoded":
        try:
            form = await request.form()
        except Exception as exc:
            raise GlobalError(str(exc)) from exc
        return {key: value for key, value in form.multi_items() if isinstance(value, str)}

    # Other content types are not parsed by express.json/urlencoded; req.body is {}.
    return {}


@asynccontextmanager
async def api_guard(payload: dict[str, Any]):
    """Map unexpected route errors to a router-specific 500 payload."""
    try:
        yield
    except (ApiError, GlobalError, TextError):
        raise
    except Exception as exc:
        logger.exception("Route error: %s", exc)
        raise ApiError(500, payload) from exc


__all__ = ["api_guard", "read_json_body"]

"""Domain exceptions and Express-compatible error/exception handlers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import settings
from app.core.jsutil import escape_html

logger = logging.getLogger("impala.errors")

JSON_MEDIA_TYPE = "application/json; charset=utf-8"


class ApiError(Exception):
    """JSON error response with an exact router-specific body."""

    def __init__(self, status_code: int, payload: dict[str, Any], headers: dict[str, str] | None = None):
        super().__init__(f"ApiError {status_code}")
        self.status_code = status_code
        self.payload = payload
        self.headers = headers


class TextError(Exception):
    """Plain/HTML text response raised from route code."""

    def __init__(self, status_code: int, text: str, media_type: str = "text/plain; charset=utf-8"):
        super().__init__(text)
        self.status_code = status_code
        self.text = text
        self.media_type = media_type


class GlobalError(Exception):
    """Unhandled error that should render the global 500 error envelope."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def global_500_payload(message: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"message": "Internal server error"}
    if settings.is_development and message is not None:
        payload["error"] = message
    return payload


class ExpressJSONResponse(JSONResponse):
    media_type = JSON_MEDIA_TYPE


def json_response(content: Any, status_code: int = 200, headers: dict[str, str] | None = None) -> Response:
    """JSON response with Express's ``application/json; charset=utf-8`` content type."""
    return ExpressJSONResponse(content=content, status_code=status_code, headers=headers)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error_handler(_request: Request, exc: ApiError) -> Response:
        return json_response(exc.payload, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(TextError)
    async def text_error_handler(_request: Request, exc: TextError) -> Response:
        return Response(content=exc.text, status_code=exc.status_code, media_type=exc.media_type)

    @app.exception_handler(GlobalError)
    async def global_error_handler(_request: Request, exc: GlobalError) -> Response:
        logger.error("Error: %s", exc.message)
        return json_response(global_500_payload(exc.message), status_code=500)

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
        # Express returns its default 404 (and 404 for wrong methods) as HTML text.
        if exc.status_code in (404, 405):
            method = escape_html(request.method)
            path = escape_html(request.url.path)
            return Response(
                content=f"Cannot {method} {path}",
                status_code=404,
                media_type="text/html; charset=utf-8",
            )
        return json_response(
            {"detail": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None)
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> Response:
        logger.error("Validation error escaped to handler: %s", exc)
        return json_response(global_500_payload(str(exc)), status_code=500)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> Response:
        logger.exception("Error: unhandled exception")
        return json_response(global_500_payload(str(exc)), status_code=500)


__all__ = [
    "ApiError",
    "ExpressJSONResponse",
    "GlobalError",
    "JSON_MEDIA_TYPE",
    "TextError",
    "global_500_payload",
    "json_response",
    "register_exception_handlers",
]

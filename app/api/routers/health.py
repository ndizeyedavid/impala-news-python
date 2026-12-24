"""Health endpoint."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["Health"])


@router.get("/health", summary="Health check")
async def health() -> dict[str, object]:
    return {"ok": True, "message": "Prisma API is running"}


__all__ = ["router"]

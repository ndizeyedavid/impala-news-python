"""Local image upload routes (admin only) with path-safe deletion."""

from __future__ import annotations

import os
import random
import re
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from starlette.datastructures import UploadFile

from app.core.config import settings
from app.core.deps import AdminUser
from app.core.errors import ApiError, GlobalError
from app.models.base import Base  # noqa: F401  (keep model metadata imported early)

router = APIRouter(prefix="/upload", tags=["Uploads"])

_ALLOWED_TYPES = re.compile(r"jpeg|jpg|png|gif|webp|svg")
MAX_FILE_SIZE = 5 * 1024 * 1024
MAX_MULTIPLE_FILES = 10


def _basename(value: str) -> str:
    return re.split(r"[\\/]", value)[-1]


def _unique_filename(original_name: str) -> str:
    base = _basename(original_name)
    name_without_ext, ext = os.path.splitext(base)
    unique_suffix = f"{int(time.time() * 1000)}-{round(random.random() * 1_000_000_000)}"
    return f"{name_without_ext}-{unique_suffix}{ext}"


def _allowed(original_name: str, mime_type: str | None) -> bool:
    ext = os.path.splitext(_basename(original_name))[1]
    mimetype = mime_type or ""
    return bool(_ALLOWED_TYPES.search(ext.lower()) and _ALLOWED_TYPES.search(mimetype))


async def _save_upload(upload: UploadFile) -> dict[str, Any]:
    original_name = upload.filename or ""
    if not _allowed(original_name, upload.content_type):
        raise GlobalError("Only image files are allowed (jpeg, jpg, png, gif, webp, svg)")
    data = await upload.read()
    if len(data) > MAX_FILE_SIZE:
        raise GlobalError("File too large")
    filename = _unique_filename(original_name)
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    file_path = upload_dir / filename
    try:
        file_path.write_bytes(data)
    except Exception as exc:
        raise GlobalError(str(exc)) from exc
    return {
        "url": f"/uploads/{filename}",
        "filename": filename,
        "originalName": original_name,
        "size": len(data),
    }


async def _parse_form(request: Request):
    try:
        return await request.form()
    except Exception as exc:
        raise GlobalError(str(exc)) from exc


@router.post("/single", summary="Upload one image (admin, field 'image')")
async def upload_single(request: Request, _admin: AdminUser) -> Any:
    form = await _parse_form(request)
    other_files = [
        key for key, value in form.multi_items() if isinstance(value, UploadFile) and key != "image"
    ]
    if other_files:
        raise GlobalError("Unexpected field")
    uploads = [value for value in form.getlist("image") if isinstance(value, UploadFile)]
    if len(uploads) > 1:
        raise GlobalError("Unexpected field")
    if not uploads:
        raise ApiError(400, {"success": False, "error": "No file uploaded"})
    result = await _save_upload(uploads[0])
    return {"success": True, **result}


@router.post("/multiple", summary="Upload up to 10 images (admin, field 'images')")
async def upload_multiple(request: Request, _admin: AdminUser) -> Any:
    form = await _parse_form(request)
    other_files = [
        key for key, value in form.multi_items() if isinstance(value, UploadFile) and key != "images"
    ]
    if other_files:
        raise GlobalError("Unexpected field")
    uploads = [value for value in form.getlist("images") if isinstance(value, UploadFile)]
    if len(uploads) > MAX_MULTIPLE_FILES:
        raise GlobalError("Too many files")
    if not uploads:
        raise ApiError(400, {"success": False, "error": "No files uploaded"})
    files = [await _save_upload(upload) for upload in uploads]
    return {"success": True, "files": files, "count": len(files)}


@router.delete("/{filename}", summary="Delete an uploaded file (admin)")
async def delete_upload(filename: str, _admin: AdminUser) -> Any:
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or "\x00" in filename
        or ".." in filename
        or _basename(filename) != filename
    ):
        raise ApiError(400, {"success": False, "error": "Invalid filename"})
    upload_dir = Path(settings.upload_dir).resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)
    file_path = (upload_dir / filename).resolve()
    try:
        file_path.relative_to(upload_dir)
    except ValueError as exc:
        raise ApiError(400, {"success": False, "error": "Invalid filename"}) from exc
    if not file_path.exists():
        raise ApiError(404, {"success": False, "error": "File not found"})
    try:
        if file_path.is_dir():
            raise IsADirectoryError(filename)
        file_path.unlink()
    except Exception as exc:
        raise ApiError(500, {"success": False, "error": "Failed to delete file"}) from exc
    return {"success": True, "message": "File deleted successfully"}


__all__ = ["router"]

"""Shared upload validation: size cap, extension allow-list, magic-byte checks."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from fastapi import HTTPException, UploadFile

from app.core.config import settings

# Common magic bytes for the file types the app accepts.
_MAGIC = {
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
    "gif": (b"GIF87a", b"GIF89a"),
    "webp": (b"RIFF",),
    "pdf": (b"%PDF-",),
    "zip": (b"PK\x03\x04", b"PK\x05\x06"),
    "xlsx": (b"PK\x03\x04", b"PK\x05\x06"),
    "docx": (b"PK\x03\x04",),
    "mp3": (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"),
    "ogg": (b"OggS",),
    "wav": (b"RIFF",),
}


def _ext(filename: str) -> str:
    return Path(str(filename or "")).suffix.lower().lstrip(".")


async def read_upload_limited(
    file: UploadFile,
    *,
    max_bytes: int | None = None,
    allowed_ext: Iterable[str] | None = None,
    check_magic: bool = True,
) -> bytes:
    """Read an upload with a hard byte cap and optional extension/magic checks.

    Raises 413 when the file is too large and 400 when the type is not allowed.
    """
    limit = int(max_bytes if max_bytes is not None else settings.UPLOAD_MAX_BYTES)
    name = str(getattr(file, "filename", "") or "")
    ext = _ext(name)
    if allowed_ext is not None:
        allowed = {e.lower().lstrip(".") for e in allowed_ext}
        if ext not in allowed:
            raise HTTPException(
                status_code=400,
                detail="Unsupported file type. Allowed: " + ", ".join(sorted(allowed)),
            )

    content = await file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(
            status_code=413,
            detail=f"File is too large. Maximum size is {limit // (1024 * 1024)} MB.",
        )
    if not content:
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")

    if check_magic and ext in _MAGIC:
        if not any(content.startswith(sig) for sig in _MAGIC[ext]):
            raise HTTPException(
                status_code=400,
                detail="File content does not match its type.",
            )
    return content

"""Resolve screenshot references inside this installation, never the previous one."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re

from . import storage
from .yingdao import MAX_IMAGE_BYTES


def stored_reference(path, uid):
    """New downloads are referenced relative to the checkout, even after a move."""
    expected = storage.DATA_DIR / "screenshots" / f"{uid}.png"
    if Path(path) == expected:
        return f"data/screenshots/{uid}.png"
    return path


def _matches(reference, expected):
    # Treat old roots as opaque text. Do not resolve, stat or open a ledger path.
    if not isinstance(reference, str) or not reference or "\0" in reference:
        return False
    value = reference.replace("\\", "/")
    if value.startswith("//") or ".." in value.split("/"):
        return False
    if Path(reference) == expected:
        return True
    portable = f"data/screenshots/{expected.name}"
    if value == portable:
        return True
    if not value.endswith("/" + portable):
        return False
    return (PurePosixPath(value).is_absolute() and ":" not in value
            or PureWindowsPath(value).is_absolute() and value.count(":") == 1)


def screenshot_path(job, *, max_bytes=MAX_IMAGE_BYTES):
    uid = job.get("jobUuid")
    if (not isinstance(uid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", uid)
            or (hasattr(os.path, "isreserved") and os.path.isreserved(uid + ".png"))):
        return None
    root = storage.DATA_DIR / "screenshots"
    expected = root / (uid + ".png")
    if not _matches(job.get("screenshotPath"), expected):
        return None
    try:
        if (root.resolve(strict=True) != storage.DATA_DIR.resolve() / "screenshots"
                or expected.resolve(strict=True) != root.resolve() / expected.name):
            return None
        info = expected.stat()
        if info.st_nlink == 1 and 0 < info.st_size <= max_bytes and expected.is_file():
            return expected
    except (OSError, RuntimeError):
        pass
    return None


def analysis_image(job):
    """Only open the verified local file when actually preparing an AI request."""
    path = screenshot_path(job)
    if path:
        try:
            with path.open("rb") as stream:
                if stream.read(8).startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
                    return str(path)
        except OSError:
            pass
    return ""

"""Atomic publication of compact JSON status snapshots."""

from __future__ import annotations

import errno
import json
import os
import pathlib
import sys
import tempfile
import time

__all__ = ["publish"]

_WINDOWS = os.name == "nt"
_REPLACE_ATTEMPTS = 5
_RETRY_BASE_DELAY = 0.02
_RETRY_MAX_DELAY = 0.16
_RETRYABLE_WINERRORS = frozenset({5, 32, 33})
_RETRYABLE_ERRNOS = frozenset(
    code
    for code in (errno.EACCES, getattr(errno, "EBUSY", None))
    if code is not None
)


def _is_windows() -> bool:
    return _WINDOWS or os.name == "nt" or sys.platform == "win32"


def _reject_symlink_target(path: pathlib.Path) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing to publish to symlink target: {path}")


def _is_sharing_failure(exc: OSError) -> bool:
    return (
        isinstance(exc, PermissionError)
        or getattr(exc, "winerror", None) in _RETRYABLE_WINERRORS
        or exc.errno in _RETRYABLE_ERRNOS
    )


def _replace(source: str, target: pathlib.Path) -> None:
    windows = _is_windows()
    attempts = _REPLACE_ATTEMPTS if windows else 1
    for attempt in range(1, attempts + 1):
        _reject_symlink_target(target)
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            if attempt >= attempts or not windows or not _is_sharing_failure(exc):
                raise
            delay = _RETRY_BASE_DELAY * (2 ** (attempt - 1))
            time.sleep(min(delay, _RETRY_MAX_DELAY))


def _encode(record: dict) -> bytes:
    text = json.dumps(
        record,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return text.encode("utf-8")


def _write_and_sync(fd: int, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        written = os.write(fd, remaining)
        if written <= 0:
            raise OSError("short write while publishing status snapshot")
        remaining = remaining[written:]
    os.fsync(fd)


def _discard_temp(temp_path: str | None) -> None:
    if temp_path is None:
        return
    try:
        os.unlink(temp_path)
    except OSError:
        pass


def publish(path: pathlib.Path, record: dict) -> None:
    """Publish ``record`` as a compact UTF-8 JSON snapshot at ``path``."""
    if not isinstance(path, pathlib.Path):
        raise TypeError("path must be a pathlib.Path")
    if not isinstance(record, dict):
        raise TypeError("record must be a dict")

    payload = _encode(record)
    _reject_symlink_target(path)

    fd = -1
    temp_path: str | None = None
    try:
        fd, temp_path = tempfile.mkstemp(
            prefix=".atomic-report-",
            suffix=".tmp",
            dir=path.parent,
        )
        _write_and_sync(fd, payload)
        os.close(fd)
        fd = -1
        _replace(temp_path, path)
        temp_path = None
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        _discard_temp(temp_path)
        raise

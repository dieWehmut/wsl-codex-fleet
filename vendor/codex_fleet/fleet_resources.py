from __future__ import annotations

import ctypes
import os
import sys

_MIB = 1024 * 1024
_MEMINFO_PATH = "/proc/meminfo"
_CGROUP_MAX_PATH = "/sys/fs/cgroup/memory.max"
_CGROUP_CURRENT_PATH = "/sys/fs/cgroup/memory.current"


def admission_limit(jobs: int, free: int | None, reserve: int, worker: int) -> int:
    """Bound simultaneous launches before newly forked processes grow.

    Each live child occupies one slot until it is reaped. This is a planning
    estimate, not an OS-enforced per-process limit.
    """
    if any(type(x) is not int or x < 0 for x in (jobs, reserve, worker)) or not jobs:
        raise ValueError("invalid admission parameters")
    if not worker and not reserve:
        return jobs
    if type(free) is not int or free < reserve:
        return 0
    return min(jobs, (free - reserve) // worker) if worker else jobs


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def _parse_nonnegative_int(text: str) -> int | None:
    if type(text) is not str:
        return None
    value = text.strip()
    if not value or not value.isascii() or not value.isdigit():
        return None
    return int(value)


def _parse_memavailable_kib(text: str) -> int | None:
    if type(text) is not str:
        return None
    for line in text.splitlines():
        fields = line.split()
        if not fields or fields[0] != "MemAvailable:":
            continue
        if len(fields) != 3 or fields[2] != "kB":
            return None
        return _parse_nonnegative_int(fields[1])
    return None


def _parse_cgroup_max(text: str) -> int | None:
    if type(text) is not str:
        return None
    if text.strip() == "max":
        return None
    return _parse_nonnegative_int(text)


def _bytes_to_mib(value: int | None) -> int | None:
    if type(value) is not int or value < 0:
        return None
    return value // _MIB


def _available_from_text(
    meminfo: str,
    cgroup_max: str | None = None,
    cgroup_current: str | None = None,
) -> int | None:
    available_kib = _parse_memavailable_kib(meminfo)
    if available_kib is None:
        return None
    available_bytes = available_kib * 1024
    limit = _parse_cgroup_max(cgroup_max) if cgroup_max is not None else None
    if limit is not None:
        if cgroup_current is None:
            return None
        used = _parse_nonnegative_int(cgroup_current)
        if used is None:
            return None
        available_bytes = min(available_bytes, max(0, limit - used))
    return _bytes_to_mib(available_bytes)


def _read_text(path: str) -> str | None:
    try:
        with open(path, "r", encoding="ascii") as stream:
            return stream.read()
    except (OSError, UnicodeError):
        return None


def _linux_available_mib() -> int | None:
    meminfo = _read_text(_MEMINFO_PATH)
    if meminfo is None:
        return None
    cgroup_max = _read_text(_CGROUP_MAX_PATH)
    cgroup_current = (
        _read_text(_CGROUP_CURRENT_PATH) if cgroup_max is not None else None
    )
    return _available_from_text(meminfo, cgroup_max, cgroup_current)


def _windows_available_bytes() -> int | None:
    status = _MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(status)
    try:
        function = ctypes.windll.kernel32.GlobalMemoryStatusEx
        succeeded = function(ctypes.byref(status))
    except (AttributeError, OSError):
        return None
    if not succeeded:
        return None
    value = status.ullAvailPhys
    return value if type(value) is int and value >= 0 else None


def available_mib() -> int | None:
    """Return memory available for admission in whole MiB, if determinable."""
    if os.name == "nt":
        return _bytes_to_mib(_windows_available_bytes())
    if sys.platform.startswith("linux"):
        return _linux_available_mib()
    return None

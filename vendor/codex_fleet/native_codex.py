"""Build a safe argument vector for an installed OpenAI Codex CLI."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

_SUPPORTED_POSIX = {"linux", "darwin"}
_NPM_SCRIPT = Path("node_modules") / "@openai" / "codex" / "bin" / "codex.js"


def resolve_cli(command: str = "codex") -> list[str]:
    """Return an argv prefix for Codex without using a command shell.

    Absolute executable paths are accepted for tests. Absolute or discovered
    Python paths are run with the current interpreter. On Windows, npm command
    shims are bypassed in favor of their official JavaScript entry point.
    """
    if type(command) is not str:
        raise TypeError("command must be a string")
    if not command.strip():
        raise ValueError("command must not be empty")
    if sys.platform != "win32" and sys.platform not in _SUPPORTED_POSIX:
        raise RuntimeError(f"unsupported platform: {sys.platform}")

    absolute = os.path.isabs(command)
    executable = command if absolute else shutil.which(command)
    if executable is None:
        raise FileNotFoundError(f"Codex executable not found: {command}")
    if type(executable) is not str or not executable:
        raise RuntimeError("shutil.which returned an invalid executable path")

    if Path(executable).suffix.lower() == ".py":
        if not absolute:
            raise RuntimeError("Python stubs must be specified by absolute path")
        return [sys.executable, executable]

    if sys.platform != "win32":
        if Path(executable).suffix.lower() in {".cmd", ".bat", ".ps1"}:
            raise RuntimeError(f"unsupported Codex launcher: {executable}")
        return [executable]

    suffix = Path(executable).suffix.lower()
    if suffix == ".exe":
        return [executable]
    if suffix not in {".cmd", ".bat"}:
        raise RuntimeError(f"unsupported Windows Codex launcher: {executable}")

    script = Path(executable).parent / _NPM_SCRIPT
    if not script.is_file():
        raise FileNotFoundError(f"official Codex npm entry point not found: {script}")
    node = shutil.which("node.exe")
    if node is None:
        raise FileNotFoundError("node.exe is required to run the Codex npm shim")
    if type(node) is not str or not node:
        raise RuntimeError("shutil.which returned an invalid node.exe path")
    return [node, str(script)]

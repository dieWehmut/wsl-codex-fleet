import re
import unicodedata

_DRIVE_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")
_DISTRIBUTION_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_WINDOWS_INVALID = frozenset('<>:"|?*')
_WINDOWS_DEVICES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "CLOCK$",
    "CONIN$",
    "CONOUT$",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


def _validate_common(path: str) -> None:
    if not path:
        raise ValueError("path must be absolute")
    if any(unicodedata.category(char) == "Cc" for char in path):
        raise ValueError("control characters are not allowed")
    if len(path) > 1 and path[0] in "/\\" and path[1] in "/\\":
        raise ValueError("UNC and device paths are not allowed")


def _convert_windows(path: str) -> str:
    root = "/mnt/" + path[0].lower()
    rest = path[3:].replace("\\", "/")
    if not rest:
        return root

    segments = rest.split("/")
    if segments[-1] == "":
        segments.pop()
    for segment in segments:
        if segment in {"", ".", ".."}:
            raise ValueError("empty, relative, and traversal segments are not allowed")
        if any(char in _WINDOWS_INVALID for char in segment):
            raise ValueError("invalid Windows path character")
        if segment.endswith((" ", ".")):
            raise ValueError("ambiguous trailing space or dot")
        device = segment.split(".", 1)[0].rstrip(" ").upper()
        if device in _WINDOWS_DEVICES:
            raise ValueError("Windows device names are not allowed")
    return root + "/" + "/".join(segments)


def _validate_linux(path: str) -> str:
    if "\\" in path:
        raise ValueError("backslashes in Linux paths are ambiguous")
    segments = path[1:].split("/")
    if segments[-1] == "":
        segments.pop()
    if any(segment in {"", ".", ".."} for segment in segments):
        raise ValueError("empty, relative, and traversal segments are not allowed")
    if segments and segments[0] == "dev":
        raise ValueError("Linux device paths are not allowed")
    return path


def linux_path(path: str) -> str:
    if type(path) is not str:
        raise TypeError("path must be str")
    _validate_common(path)
    if _DRIVE_ABSOLUTE.match(path) is not None:
        return _convert_windows(path)
    if path.startswith("/"):
        return _validate_linux(path)
    raise ValueError("path must be an absolute Windows or Linux path")


def valid_name(name: str) -> bool:
    return type(name) is str and _DISTRIBUTION_NAME.fullmatch(name) is not None

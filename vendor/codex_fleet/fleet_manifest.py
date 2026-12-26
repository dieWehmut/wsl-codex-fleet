import json
import os
import re

_MAX_BYTES = 8 * 1024 * 1024
_MAX_PROMPT = 200_000
_TASK_KEYS = frozenset({"id", "name", "prompt", "cwd", "timeoutMs", "sandbox"})
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_RESERVED_IDS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _object_without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("invalid JSON number")


def _valid_unicode(value):
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _canonical_directory(path, base=None):
    if type(path) is not str or not path or any(ord(c)<32 for c in path) or not _valid_unicode(path):
        raise ValueError("invalid cwd")
    try:
        combined = path if base is None or os.path.isabs(path) else os.path.join(base, path)
        canonical = os.path.realpath(os.path.abspath(combined))
    except (OSError, ValueError, RuntimeError):
        raise ValueError("invalid cwd") from None
    if not os.path.isdir(canonical):
        raise ValueError("cwd is not a directory")
    return canonical


def _identifier(task):
    has_id = "id" in task
    has_name = "name" in task
    if not has_id and not has_name:
        raise ValueError("task id is required")
    if has_id and type(task["id"]) is not str:
        raise ValueError("id must be a string")
    if has_name and type(task["name"]) is not str:
        raise ValueError("name must be a string")
    if has_id and has_name and task["id"] != task["name"]:
        raise ValueError("conflicting id and name")
    value = task["id"] if has_id else task["name"]
    if not _ID_RE.fullmatch(value) or value.endswith("."):
        raise ValueError("unsafe task id")
    if value.split(".", 1)[0].upper() in _RESERVED_IDS:
        raise ValueError("unsafe task id")
    return value


def _paths_overlap(first, second):
    if os.name != "nt":
        # Default Windows drives mounted by WSL can resolve two spellings
        # to the same location even though Linux normcase is a no-op.
        if re.match(r"^/mnt/[A-Za-z](?:/|$)", first):
            first=first.casefold()
        if re.match(r"^/mnt/[A-Za-z](?:/|$)", second):
            second=second.casefold()
    first = os.path.normcase(first)
    second = os.path.normcase(second)
    try:
        common = os.path.commonpath((first, second))
    except ValueError:
        return False
    return common == first or common == second


def parse_manifest(
    data: bytes, default_cwd: str, default_timeout_ms: int = 600_000
) -> list[dict]:
    if type(data) is not bytes:
        raise ValueError("manifest must be bytes")
    if len(data) > _MAX_BYTES:
        raise ValueError("manifest is too large")
    if type(default_timeout_ms) is not int or default_timeout_ms <= 0:
        raise ValueError("invalid default timeout")
    base = _canonical_directory(default_cwd)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("manifest is not UTF-8") from None
    try:
        root = json.loads(
            text,
            object_pairs_hook=_object_without_duplicates,
            parse_constant=_reject_constant,
        )
    except (json.JSONDecodeError, RecursionError):
        raise ValueError("invalid JSON") from None

    if type(root) is list:
        tasks = root
    elif type(root) is dict and set(root) == {"tasks"} and type(root["tasks"]) is list:
        tasks = root["tasks"]
    else:
        raise ValueError("manifest must be an array or tasks object")
    if not tasks:
        raise ValueError("empty task manifest")

    results = []
    identifiers = set()
    placed = []
    writers = []
    for task in tasks:
        if type(task) is not dict:
            raise ValueError("task must be an object")
        if set(task) - _TASK_KEYS:
            raise ValueError("unknown task key")
        identifier = _identifier(task)
        folded = identifier.casefold()
        if folded in identifiers:
            raise ValueError("duplicate task id")
        identifiers.add(folded)

        if "prompt" not in task or type(task["prompt"]) is not str:
            raise ValueError("prompt must be a string")
        prompt = task["prompt"]
        if len(prompt) > _MAX_PROMPT:
            raise ValueError("prompt is too long")
        if not prompt.strip() or "\0" in prompt:
            raise ValueError("prompt is blank or contains NUL")
        if not _valid_unicode(prompt):
            raise ValueError("prompt is not valid Unicode")

        timeout = task.get("timeoutMs", default_timeout_ms)
        if type(timeout) is not int or not 0 < timeout <= 2**53 - 1:
            raise ValueError("invalid task timeout")
        sandbox = task.get("sandbox", "read-only")
        if type(sandbox) is not str or sandbox not in {"read-only", "workspace-write"}:
            raise ValueError("invalid sandbox")
        cwd = _canonical_directory(task.get("cwd", base), base)

        others = placed if sandbox == "workspace-write" else writers
        if any(_paths_overlap(cwd, old) for old in others):
            raise ValueError("overlapping writable cwd")
        placed.append(cwd)
        if sandbox == "workspace-write":
            writers.append(cwd)
        results.append(
            {
                "id": identifier,
                "prompt": prompt,
                "cwd": cwd,
                "timeoutMs": timeout,
                "sandbox": sandbox,
            }
        )
    return results

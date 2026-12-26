#!/usr/bin/python3
import hashlib
import json
import math
import subprocess
import sys
import time


JsonObject = dict[str, object]
THREAD_ID = "fake-thread"


def emit(event: JsonObject) -> None:
    sys.stdout.write(json.dumps(event, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def thread_started() -> JsonObject:
    return {"type": "thread.started", "thread_id": THREAD_ID}


def succeed(raw_prompt: bytes, warning: bool = False) -> int:
    emit(thread_started())
    emit({"type": "turn.started"})
    if warning:
        emit({
            "type": "item.completed",
            "item": {"id": "warning", "type": "error", "message": "warning"},
        })
    emit({
        "type": "item.completed",
        "item": {
            "id": "item_0",
            "type": "agent_message",
            "text": hashlib.sha256(raw_prompt).hexdigest(),
        },
    })
    emit({
        "type": "turn.completed",
        "usage": {
            "input_tokens": 12,
            "cached_input_tokens": 4,
            "output_tokens": 3,
        },
    })
    return 0


def run_child() -> int:
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", "import time; time.sleep(3600)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=False,
    )
    try:
        return child.wait()
    except KeyboardInterrupt:
        return 130


def run_prompt(raw_prompt: bytes) -> int:
    try:
        prompt = raw_prompt.decode("utf-8")
    except UnicodeDecodeError:
        sys.stderr.write("prompt must be valid UTF-8\n")
        return 2

    if prompt.startswith("child"):
        return run_child()
    if prompt.startswith("nonzero"):
        sys.stderr.write("requested nonzero exit\n")
        return 7
    if prompt.startswith("quota"):
        emit({"type": "error", "status": 429, "message": "quota exceeded"})
        return 0
    if prompt.startswith("fail"):
        emit({"type": "turn.failed", "error": {"message": "requested failure"}})
        return 0
    if prompt.startswith("malformed"):
        sys.stdout.write("not json\n")
        sys.stdout.flush()
        return 0
    if prompt.startswith("partial"):
        emit(thread_started())
        emit({"type": "turn.started"})
        return 0
    if prompt.startswith("delay:"):
        try:
            delay = float(prompt[len("delay:"):].strip())
        except ValueError:
            sys.stderr.write("delay must be a finite nonnegative number\n")
            return 2
        if not math.isfinite(delay) or delay < 0:
            sys.stderr.write("delay must be a finite nonnegative number\n")
            return 2
        time.sleep(delay)
        return succeed(raw_prompt)
    if prompt.startswith("warn"):
        return succeed(raw_prompt, warning=True)
    if prompt.startswith("ok"):
        return succeed(raw_prompt)
    sys.stderr.write("unsupported prompt\n")
    return 2


def valid_exec_args(args: list[str]) -> bool:
    index = 0
    while index < len(args) and args[index] != "exec":
        option = args[index]
        if index + 1 >= len(args):
            return False
        value = args[index + 1]
        if option == "--disable":
            if value not in ("multi_agent", "multi_agent_v2"):
                return False
        elif option == "-c":
            if value != "approval_policy=never":
                return False
        elif option not in ("-C", "-s"):
            return False
        index += 2
    return args[index:] == ["exec", "--json", "-"]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["--version"]:
        sys.stdout.write("codex-cli 0.0.0\n")
        return 0
    if args == ["login", "status"]:
        sys.stdout.write("Logged in\n")
        return 0
    if not valid_exec_args(args):
        sys.stderr.write("usage: fake_codex.py [options] exec --json -\n")
        return 2
    return run_prompt(sys.stdin.buffer.read())


if __name__ == "__main__":
    raise SystemExit(main())

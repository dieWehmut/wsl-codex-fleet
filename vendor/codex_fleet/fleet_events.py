"""Streaming reducer for Codex exec JSON events."""

import json
from typing import Any

_MAX_ANSWER_BYTES = 1024 * 1024
_LIMIT_CODES = frozenset({
    "429",
    "insufficient_quota",
    "model_quota_exceeded",
    "model_rate_limit_exceeded",
    "quota_exceeded",
    "rate_limit",
    "rate_limit_error",
    "rate_limit_exceeded",
    "ratelimit",
})
_QUOTA_PHRASES = (
    "exceeded your current quota",
    "exceeded your quota",
    "insufficient quota",
    "model quota",
    "quota exceeded for model",
)


def _valid_count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _bounded_answer(text: str) -> str:
    encoded = text.encode("utf-8", "replace")
    return encoded[:_MAX_ANSWER_BYTES].decode("utf-8", "ignore")


def _reject_constant(_: str) -> None:
    raise ValueError("non-standard JSON number")


def _is_model_limit(event: dict[str, Any]) -> bool:
    sources = [event]
    nested = event.get("error")
    if isinstance(nested, dict):
        sources.append(nested)
    elif isinstance(nested, str):
        sources.append({"message": nested})
    for source in list(sources):
        for key in ("details", "codex_error_info"):
            child = source.get(key)
            if isinstance(child, dict):
                sources.append(child)
    for source in sources:
        for key in ("code", "kind", "status", "status_code", "type"):
            value = source.get(key)
            if type(value) is int and value == 429:
                return True
            if isinstance(value, str):
                code = value.strip().casefold().replace("-", "_").replace(" ", "_")
                if code in _LIMIT_CODES:
                    return True
        message = source.get("message")
        if isinstance(message, str):
            text = message.casefold()
            if any(phrase in text for phrase in _QUOTA_PHRASES):
                return True
            if any(phrase in text for phrase in ("rate limit", "rate-limit", "rate_limit")):
                return True
            if "too many requests" in text:
                return True
    return False


class EventStream:
    def __init__(self) -> None:
        self._thread_id: str | None = None
        self._answer = ""
        self._usage = {
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
        }
        self._warnings = 0
        self._turn_completed = False
        self._terminal_status: str | None = None
        self._terminal_reason: str | None = None

    def _stop(self, status: str, reason: str) -> None:
        if self._terminal_status is None:
            self._terminal_status = status
            self._terminal_reason = reason

    def _invalid_event(self) -> None:
        self._stop("failed", "invalid_event")

    def _item_completed(self, event: dict[str, Any]) -> None:
        item = event.get("item")
        if not isinstance(item, dict) or not isinstance(item.get("type"), str):
            self._invalid_event()
            return
        item_type = item["type"]
        if item_type == "agent_message":
            text = item.get("text")
            if not isinstance(text, str):
                self._invalid_event()
                return
            self._answer = _bounded_answer(text)
        elif item_type == "error":
            self._warnings += 1

    def _accept_completion(self, event: dict[str, Any]) -> None:
        usage = event.get("usage")
        if not isinstance(usage, dict):
            self._invalid_event()
            return
        updated: dict[str, int] = {}
        for key in self._usage:
            value = usage.get(key, 0)
            if not _valid_count(value):
                self._invalid_event()
                return
            updated[key] = value
        self._usage = updated
        self._turn_completed = True

    def feed(self, line: str) -> None:
        if not isinstance(line, str):
            raise TypeError("line must be str")
        if self._terminal_status is not None:
            return
        try:
            event = json.loads(line, parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            self._stop("failed", "malformed_json")
            return
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            self._invalid_event()
            return
        event_type = event["type"]
        if event_type == "thread.started":
            thread_id = event.get("thread_id")
            if not isinstance(thread_id, str):
                self._invalid_event()
            else:
                self._thread_id = thread_id
        elif event_type == "item.completed":
            self._item_completed(event)
        elif event_type == "turn.completed":
            self._accept_completion(event)
        elif event_type in ("error", "turn.failed"):
            if _is_model_limit(event):
                self._stop("limited", "model_limit")
            elif (event_type=="error" and isinstance(event.get("message"),str)
                  and event["message"].startswith("Reconnecting...")):
                # Observed with 0.169. A later turn.completed and a clean
                # exit are still mandatory. This never launches a retry.
                self._warnings += 1
            else:
                self._stop("failed", "fatal_error")
        elif event_type == "turn.started":
            return

    def finish(self, returncode: int) -> dict[str, Any]:
        if type(returncode) is not int:
            raise TypeError("returncode must be int")
        if self._terminal_status is not None:
            status = self._terminal_status
            reason = self._terminal_reason
        elif returncode != 0:
            status, reason = "failed", "nonzero_returncode"
        elif not self._turn_completed:
            status, reason = "failed", "missing_completion"
        else:
            status, reason = "completed", "ok"
        return {
            "status": status,
            "reason": reason,
            "thread_id": self._thread_id,
            "answer": self._answer,
            "usage": dict(self._usage),
            "warnings": self._warnings,
        }

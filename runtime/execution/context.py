from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

_IN_EXECUTOR: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "runtime.executor._IN_EXECUTOR",
    default=False,
)
_EXECUTION_BUSINESS_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "runtime.executor._EXECUTION_BUSINESS_ID",
    default="",
)


_REPLY_CAPTURE: contextvars.ContextVar[tuple[str, list[dict[str, Any]]] | None] = contextvars.ContextVar(
    "runtime.executor._REPLY_CAPTURE",
    default=None,
)


@contextmanager
def reply_capture_scope(user_id: str) -> Iterator[list[dict[str, Any]]]:
    """Replies to this one verified person are shown in their open app instead of a new chat message."""
    replies: list[dict[str, Any]] = []
    token = _REPLY_CAPTURE.set((str(user_id), replies))
    try:
        yield replies
    finally:
        _REPLY_CAPTURE.reset(token)


def capture_reply(*, user_id: str, text: str, reply_markup: Any) -> bool:
    capture = _REPLY_CAPTURE.get()
    if capture is None or capture[0] != str(user_id):
        return False
    assert_called_from_executor()
    capture[1].append({"text": str(text or ""), "reply_markup": reply_markup})
    return True


def is_executor_context_active() -> bool:
    return bool(_IN_EXECUTOR.get())


def assert_called_from_executor(why: str = "SIDE_EFFECT_REQUIRES_EXECUTOR") -> None:
    if not is_executor_context_active():
        raise RuntimeError(why)


def current_execution_business_id() -> str:
    return str(_EXECUTION_BUSINESS_ID.get() or "").strip()


@contextmanager
def execution_business_scope(business_id: str | None) -> Iterator[None]:
    token = _EXECUTION_BUSINESS_ID.set(str(business_id or "").strip())
    try:
        yield
    finally:
        _EXECUTION_BUSINESS_ID.reset(token)


@contextmanager
def executor_context(name: str = "runtime_executor") -> Iterator[None]:
    _ = name
    token = _IN_EXECUTOR.set(True)
    try:
        yield
    finally:
        _IN_EXECUTOR.reset(token)


__all__ = ["capture_reply", "reply_capture_scope", "is_executor_context_active", "assert_called_from_executor", "current_execution_business_id", "execution_business_scope", "executor_context"]

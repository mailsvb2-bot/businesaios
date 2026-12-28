from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True)
class LLMMessage:
    role: Role
    content: str


@dataclass(frozen=True)
class LLMRequest:
    """Canonical request contract for all LLM providers."""

    messages: list[LLMMessage]
    model: str
    temperature: float = 0.4
    top_p: float = 1.0
    max_tokens: int = 450
    timeout_s: float = 20.0
    metadata: dict[str, Any] | None = None
    model_profile_id: str | None = None
    prompt_versions: dict[str, str] | None = None


@dataclass(frozen=True)
class LLMUsage:
    """Normalized provider usage; detail counts are subsets of prompt/completion."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_input_tokens: int = 0
    reasoning_output_tokens: int = 0


@dataclass(frozen=True)
class LLMResponse:
    content: str
    finish_reason: str = "stop"
    usage: LLMUsage | None = None
    raw: dict[str, Any] | None = None

    @property
    def text(self) -> str:
        """Compatibility alias for older code paths.

        Canonical field name is content. Keep text as a read-only alias so
        legacy callers do not fork a second response shape.
        """
        return str(self.content or "")


class LLMClient(Protocol):
    """Minimal client contract shared across provider implementations."""

    async def generate(self, req: LLMRequest) -> LLMResponse:
        return await asyncio.to_thread(self.generate_sync, req)

    def generate_sync(self, req: LLMRequest) -> LLMResponse:
        ...

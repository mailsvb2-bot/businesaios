from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..contracts import LLMClient, LLMRequest, LLMResponse, LLMUsage
from ..redaction import safe_metadata

OpenAICompatTransport = Callable[[str, str, dict[str, Any], int], dict[str, Any]]


@dataclass(frozen=True)
class OpenAICompatConfig:
    base_url: str
    api_key: str
    default_model: str = "gpt-4.1-mini"
    transport: OpenAICompatTransport | None = None


class OpenAICompatClient(LLMClient):
    """OpenAI-compatible client (Responses API preferred).

    Network is executed by `transport` wired from runtime.effects.
    """

    def __init__(self, cfg: OpenAICompatConfig) -> None:
        self._cfg = cfg

    def _payload_for(self, req: LLMRequest) -> dict[str, Any]:
        chat = self._cfg.base_url.rstrip("/").endswith("/chat/completions") or self._cfg.base_url.startswith("https://foundation-models.api.cloud.ru/")
        payload: dict[str, Any] = {"model": req.model or self._cfg.default_model, "temperature": req.temperature, "top_p": req.top_p}
        if chat:
            payload["messages"] = [{"role": m.role, "content": m.content} for m in req.messages]
            payload["max_tokens"] = req.max_tokens
        else:
            payload["input"] = [{"role": m.role, "content": [{"type": "input_text", "text": m.content}]} for m in req.messages]
            payload["max_output_tokens"] = req.max_tokens
            if req.metadata:
                payload["metadata"] = safe_metadata(req.metadata)
        return payload

    @staticmethod
    def _response_from(data: dict[str, Any]) -> LLMResponse:
        text = _extract_text(data)
        usage = _extract_usage(data)
        finish = _extract_finish(data)
        return LLMResponse(
            content=text,
            finish_reason=finish,
            usage=usage,
            raw=(dict(data) if isinstance(data, dict) else None),
        )

    def generate_sync(self, req: LLMRequest) -> LLMResponse:
        """Synchronous generation (used by sync runtimes).

        NOTE:
        - Transport is executed in sealed runtime effects.
        - We keep this method sync to avoid asyncio.run() overhead.
        """
        if self._cfg.transport is None:
            raise RuntimeError("llm_transport_missing")

        payload = self._payload_for(req)
        timeout_s = int(max(3.0, float(req.timeout_s)))
        data = self._cfg.transport(self._cfg.base_url, self._cfg.api_key, payload, timeout_s)
        return self._response_from(data)

    async def generate(self, req: LLMRequest) -> LLMResponse:
        if self._cfg.transport is None:
            raise RuntimeError("llm_transport_missing")

        payload = self._payload_for(req)
        timeout_s = int(max(3.0, float(req.timeout_s)))
        data = await asyncio.to_thread(self._cfg.transport, self._cfg.base_url, self._cfg.api_key, payload, timeout_s)
        return self._response_from(data)


def _extract_text(data: dict[str, Any]) -> str:
    if isinstance(data.get("output_text"), str) and data["output_text"].strip():
        return data["output_text"].strip()
    out = data.get("output")
    if isinstance(out, list):
        parts = []
        for item in out:
            for c in (item.get("content", []) or []):
                if isinstance(c, dict) and c.get("type") in {"output_text", "text"}:
                    t = c.get("text")
                    if isinstance(t, str) and t.strip():
                        parts.append(t.strip())
        if parts:
            return "\n".join(parts).strip()
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") or {}
        if isinstance(msg.get("content"), str):
            return msg["content"].strip()
    return ""


def _extract_usage(data: dict[str, Any]) -> LLMUsage | None:
    u = data.get("usage")
    if not isinstance(u, dict):
        return None
    pt = u.get("prompt_tokens", u.get("input_tokens"))
    ct = u.get("completion_tokens", u.get("output_tokens"))
    tt = u.get("total_tokens", 0)
    prompt_details = u.get("prompt_tokens_details", u.get("input_tokens_details", {}))
    completion_details = u.get("completion_tokens_details", u.get("output_tokens_details", {}))
    if not isinstance(prompt_details, dict) or not isinstance(completion_details, dict):
        return None
    cached = prompt_details.get("cached_tokens", 0)
    cache_write = u.get("cache_creation_input_tokens", 0)
    reasoning = completion_details.get("reasoning_tokens", 0)
    values = (pt, ct, tt, cached, cache_write, reasoning)
    if any(type(value) is not int or value < 0 for value in values):
        return None
    return LLMUsage(
        prompt_tokens=pt,
        completion_tokens=ct,
        total_tokens=tt,
        cached_input_tokens=cached,
        cache_write_input_tokens=cache_write,
        reasoning_output_tokens=reasoning,
    )

def _extract_finish(data: dict[str, Any]) -> str:
    if isinstance(data.get("finish_reason"), str):
        return data["finish_reason"]
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        fr = choices[0].get("finish_reason")
        if isinstance(fr, str):
            return fr
    return "stop"

__all__ = [
    "OpenAICompatTransport",
    "OpenAICompatConfig",
    "OpenAICompatClient",
]

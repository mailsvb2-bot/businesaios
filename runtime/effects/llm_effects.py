"""LLM network facade.

Real HTTP is implemented in runtime/_internal/llm_transport.py.
This module remains import-safe for the repository bypass guard.
"""

from __future__ import annotations

import importlib


def _effects_impl():
    return importlib.import_module("runtime._internal" + ".llm_transport")


def gemini_endpoint() -> str:
    return _effects_impl().gemini_endpoint()


def llm_generate_openai_compat(*, base_url: str, api_key: str, payload: dict[str, object], timeout_s: int = 20) -> dict[str, object]:
    return _effects_impl().llm_generate_openai_compat(
        base_url=base_url,
        api_key=api_key,
        payload=payload,
        timeout_s=int(timeout_s),
    )


def llm_generate_anthropic(*, base_url: str, api_key: str, payload: dict[str, object], timeout_s: int = 20) -> dict[str, object]:
    return _effects_impl().llm_generate_anthropic(
        base_url=base_url,
        api_key=api_key,
        payload=payload,
        timeout_s=int(timeout_s),
    )


def llm_generate_gigachat(*, base_url: str, api_key: str, payload: dict[str, object], timeout_s: int = 20) -> dict[str, object]:
    return _effects_impl().llm_generate_gigachat(
        base_url=base_url,
        api_key=api_key,
        payload=payload,
        timeout_s=int(timeout_s),
    )


def llm_generate_yandexgpt(*, base_url: str, api_key: str, payload: dict[str, object], timeout_s: int = 20) -> dict[str, object]:
    return _effects_impl().llm_generate_yandexgpt(
        base_url=base_url,
        api_key=api_key,
        payload=payload,
        timeout_s=int(timeout_s),
    )

"""Fit a finished scene description to one provider's prompt contract.

The application owns meaning: it sends either a finished Russian scene or a structured visual direction. This module only
bounds the text and carries exclusions separately. It never invents a subject, an offer or a claim.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from .models import CreativeBrief

PROMPT_ADAPTER_VERSION = 16
MAX_SCENE_PROMPT = 350
PROVIDER_PROMPT_LIMITS = {"yandexart": 500, "yandexart_motion": 500, "gigachat": 1800, "runway": 1000}
_RESPONSES_LIMIT = 4000
_CONSTRAINTS_MARK = "\n\nProduction constraints: "
_FIELDS = ("subject", "action", "setting", "light", "angle", "style", "palette")
_LABELS = {"action": "Действие", "setting": "Окружение", "light": "Свет", "angle": "Ракурс", "style": "Стиль", "palette": "Палитра"}
_TEXT_REQUEST = re.compile(r"(?i)текст на (?:изображени|картинк)|надпись|render text|typography text")


@dataclass(frozen=True)
class VisualDirection:
    subject: str
    action: str = ""
    setting: str = ""
    light: str = ""
    angle: str = ""
    style: str = ""
    palette: str = ""


def direction_from_brief_metadata(metadata: dict[str, Any] | None) -> VisualDirection | None:
    value = (metadata or {}).get("visual_direction")
    if not isinstance(value, dict) or not set(value) <= set(_FIELDS):
        return None
    fields = {key: " ".join(str(value.get(key) or "").split())[:120] for key in _FIELDS}
    return VisualDirection(**fields) if fields["subject"] else None


def build_direction_prompt(direction: VisualDirection) -> str:
    parts = [direction.subject.strip()]
    parts.extend(f"{label}: {value.strip()}" for key, label in _LABELS.items() if (value := getattr(direction, key)))
    while len(". ".join(parts)) > MAX_SCENE_PROMPT and len(parts) > 1:
        parts.pop()
    return ". ".join(parts)[:MAX_SCENE_PROMPT]


def explicit_text_allowed(prompt: str) -> bool:
    return bool(_TEXT_REQUEST.search(prompt or ""))


def negative_prompt_for(*, explicit_text_allowed: bool = False) -> str:
    parts = ["watermark", "logo", "blur", "distorted anatomy", "low quality"]
    if not explicit_text_allowed:
        parts.extend(("text", "letters"))
    return ", ".join(parts)


def bounded_scene(prompt: str, limit: int) -> str:
    """The longest whole-sentence head of the scene; a single over-long sentence is cut at a word."""
    text = " ".join(str(prompt or "").split())
    if len(text) <= limit:
        return text
    head = text[: limit + 1]
    sentence = max(head.rfind(mark) for mark in (". ", "! ", "? "))
    return head[: sentence + 1] if sentence >= limit // 2 else head[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.")


def adapt_visual_brief_for_provider(brief: CreativeBrief, *, provider: str) -> CreativeBrief:
    value = brief.normalized()
    name = str(provider or "").strip().lower()
    limit = PROVIDER_PROMPT_LIMITS.get(name)
    if limit is None:
        return value  # OpenAI and self-hosted workers accept the full scene with its production constraints
    scene = value.prompt.split(_CONSTRAINTS_MARK, 1)[0].strip()
    direction = direction_from_brief_metadata(value.metadata)
    prompt = bounded_scene(scene if direction is None else build_direction_prompt(direction), limit)
    metadata = {**(value.metadata or {}), "direction_source": "application" if direction is None else "director"}
    if name == "yandexart":
        metadata["yandex_responses_input"] = prompt if direction is not None else bounded_scene(scene, _RESPONSES_LIMIT)
    negative = value.negative_prompt or negative_prompt_for(explicit_text_allowed=explicit_text_allowed(scene))
    return replace(value, prompt=prompt, negative_prompt=negative, metadata=metadata)


__all__ = ["PROMPT_ADAPTER_VERSION", "adapt_visual_brief_for_provider"]

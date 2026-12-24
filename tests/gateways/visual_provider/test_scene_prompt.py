from __future__ import annotations

from gateways.visual_provider.engine import _apply_visual_safety
from gateways.visual_provider.models import CreativeBrief
from gateways.visual_provider.prompt_adapter import (
    VisualDirection,
    adapt_visual_brief_for_provider,
    bounded_scene,
    build_direction_prompt,
    direction_from_brief_metadata,
    negative_prompt_for,
)


def test_direction_is_positive_bounded_and_russian():
    direction = VisualDirection(
        subject="белая чашка кофе",
        setting="утреннее кафе",
        light="мягкий дневной",
        style="фотореализм",
        palette="бежевые цвета",
    )
    prompt = build_direction_prompt(direction)
    assert prompt.startswith("белая чашка кофе")
    assert "Свет:" in prompt
    assert "без текста" not in prompt
    assert len(prompt) <= 350


def test_negative_prompt_does_not_block_requested_text():
    assert "text" in negative_prompt_for(explicit_text_allowed=False)
    assert "text" not in negative_prompt_for(explicit_text_allowed=True)


def test_metadata_direction_rejects_non_dictionary_and_unknown_keys():
    assert direction_from_brief_metadata({"visual_direction": "bad"}) is None
    assert direction_from_brief_metadata({"visual_direction": {"subject": "кофе", "price": "200"}}) is None


def test_service_sanitizes_invented_claims_before_provider():
    from gateways.visual_provider.service import VisualGatewayService

    payload = {"prompt": "чашка кофе", "brand_context": ""}
    approved = VisualGatewayService._safe_visual_direction(
        {"subject": "чашка кофе", "light": "мягкий свет", "action": "скидка 90%"},
        payload,
    )
    assert approved is not None
    assert approved["subject"] == "чашка кофе"
    assert approved["light"] == "мягкий свет"
    assert approved["action"] == ""
    assert VisualGatewayService._safe_visual_direction({"subject": "чашка", "light": "ровно 90 ламп"}, payload)["light"] == ""


def _brief(prompt, **kw):
    return CreativeBrief(kind="image", prompt=prompt, country_code="RU", **kw)


def test_finished_scene_reaches_russian_providers_whole_and_keeps_application_exclusions():
    scene = "Мастер меняет смеситель на кухне. " + "Деталь интерьера видна отчётливо. " * 12
    scene = scene.strip()[:498]
    for provider in ("yandexart", "yandexart_motion", "gigachat"):
        out = adapt_visual_brief_for_provider(_apply_visual_safety(_brief(scene, negative_prompt="водяной знак, буквы")), provider=provider)
        assert out.prompt == scene.strip() and out.negative_prompt == "водяной знак, буквы"
        assert "Production constraints" not in out.prompt


def test_long_scene_is_cut_at_a_sentence_and_never_exceeds_the_limit():
    text = "Первое предложение о саде. " * 40
    assert len(bounded_scene(text, 500)) <= 500 and bounded_scene(text, 500).endswith(".")
    assert len(bounded_scene("слово" * 300, 500)) <= 500


def test_requested_text_is_not_excluded_by_the_default_negative():
    out = adapt_visual_brief_for_provider(_brief("Афиша, надпись «Открытие»"), provider="yandexart")
    assert "letters" not in out.negative_prompt


def test_direction_wins_and_unknown_provider_gets_the_full_brief():
    brief = _brief("Сад", metadata={"visual_direction": {"subject": "Сад", "light": "закат"}})
    assert adapt_visual_brief_for_provider(brief, provider="gigachat").prompt == "Сад. Свет: закат"
    assert adapt_visual_brief_for_provider(brief, provider="selfhosted").prompt == "Сад"

from __future__ import annotations

import pytest

from core.growth.ads.creative.semantics import semantic_flags


@pytest.mark.parametrize(("request_text", "expected", "absent"), [
    ("Мастер меняет старый смеситель на новый", set(), {"presentation_change"}),
    ("Замена раковины на кухне", {"object_replacement"}, {"transformation"}),
    ("Поменяй стиль на акварель", {"presentation_change"}, {"object_replacement", "transformation"}),
    ("Ёжик слушает подкаст и становится добрым", {"listening", "transformation", "visible_state"}, {"storyboard"}),
    ("Кухня до и после ремонта, превращение", {"transformation", "storyboard", "comparison"}, set()),
    ("Афиша, надпись «Открытие»", {"explicit_text"}, {"transformation"}),
    ("Чашка кофе", set(), {"transformation", "object_replacement"}),
])
def test_owner_wording_becomes_closed_meaning_markers(request_text, expected, absent):
    flags = set(semantic_flags(request_text))
    assert expected <= flags and not absent & flags


def test_every_marker_is_accepted_by_the_generation_server():
    from gateways.visual_provider.service import _SEMANTIC_QA_FLAGS

    text = ("Сначала мастер держит книгу, читает, слушает, смотрит, использует кран, пьёт и бежит; потом становится добрым, портрет, "
            "надпись, до и после. Замена трубы. Плавный переход: поменяй стиль на акварель")
    flags = semantic_flags(text)
    assert len(flags) > 12 and set(flags) <= _SEMANTIC_QA_FLAGS and len(set(flags)) == len(flags)

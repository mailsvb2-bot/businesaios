"""P2-42: Программа -> Уроки -> Материалы урока on the existing ProgramPublicationRegistry contract."""
from __future__ import annotations

from pathlib import Path

import pytest

from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore

LESSONS = [
    {"title": "Вводный урок", "content_kind": "link", "content_ref": "https://example.org/l1",
     "materials": [{"title": "Видео 1", "content_kind": "video", "content_ref": "asset-v1"},
                   {"title": "Видео 2", "content_kind": "video", "content_ref": "asset-v2"},
                   {"title": "Конспект", "content_kind": "document", "content_ref": "asset-d1"}]},
    {"title": "Практика", "content_kind": "task", "content_ref": "asset-t1"},
]


def _registry():
    return ProgramPublicationRegistry(event_store=MemoryEventStore(), idempotency_store=InMemoryIdempotencyStore())


def test_materials_are_refused_while_the_flag_is_off(monkeypatch):
    monkeypatch.delenv("BAI_PROGRAM_LESSON_MATERIALS_ENABLED", raising=False)
    with pytest.raises(ValueError, match="program_lesson_fields_invalid"):
        _registry().publish(tenant_id="t", business_id="b", actor_id="o", title="Курс", lessons=LESSONS, idempotency_key="k1")


def test_several_materials_per_lesson_are_published_atomically_and_read_back(monkeypatch):
    monkeypatch.setenv("BAI_PROGRAM_LESSON_MATERIALS_ENABLED", "1")
    registry = _registry()
    program = registry.publish(tenant_id="t", business_id="b", actor_id="o", title="Курс", lessons=LESSONS, idempotency_key="k1")
    first = program["lessons"][0]
    assert [m["title"] for m in first["materials"]] == ["Видео 1", "Видео 2", "Конспект"]
    assert [m["position"] for m in first["materials"]] == [1, 2, 3]
    assert "materials" not in program["lessons"][1]  # lessons without materials keep the old shape
    # Stored facts stay readable even after the flag is switched off again.
    monkeypatch.delenv("BAI_PROGRAM_LESSON_MATERIALS_ENABLED")
    assert registry.get(tenant_id="t", business_id="b", program_id=program["id"])["lessons"][0]["materials"] == first["materials"]


@pytest.mark.parametrize("bad, code", [
    ([{"title": "a", "content_kind": "audio", "content_ref": "x"}], "program_content_kind_invalid"),  # no audio courses
    ([{"title": "a", "content_kind": "link", "content_ref": "http://plain.example"}], "program_link_https_required"),
    ([{"title": "a", "content_kind": "video"}], "program_lesson_material_fields_invalid"),
    ([], "program_lesson_materials_count_invalid"),
    ([{"title": f"m{i}", "content_kind": "video", "content_ref": f"v{i}"} for i in range(11)], "program_lesson_materials_count_invalid"),
])
def test_material_validation_is_as_strict_as_the_lesson(monkeypatch, bad, code):
    monkeypatch.setenv("BAI_PROGRAM_LESSON_MATERIALS_ENABLED", "1")
    lessons = [{"title": "Урок", "content_kind": "text", "content_ref": "t", "materials": bad}]
    with pytest.raises(ValueError, match=code):
        _registry().publish(tenant_id="t", business_id="b", actor_id="o", title="Курс", lessons=lessons, idempotency_key="k1")


def test_ui_edits_materials_inside_each_lesson_behind_flag():
    ui = (Path(__file__).resolve().parents[3] / "frontend" / "src" / "ProgramPublicationWorkspace.jsx").read_text(encoding="utf-8")
    assert "VITE_BAI_PROGRAM_LESSON_MATERIALS" in ui and "Материалы урока" in ui
    assert 'KINDS.filter(([kind]) => kind !== "audio")' in ui
    assert "lessons: lessons.map(lessonPayload)" in ui and "const raw = lessons.map(lessonPayload);" in ui


@pytest.mark.parametrize("ref", ["asset-1", "file:///etc/hosts", "http://example.org/v", "https://a:b@example.org/v",
                                "https://example.org:65536/v", "https://[bad", "https://example.org/ hello",
                                "https://example.org\\@evil.invalid"])
def test_opaque_or_unsafe_material_blocks_entire_message(ref):
    item = dict(content_kind="video", content_ref=ref)
    assert not ProgramPublicationRegistry.supports_lesson_message(item)
    assert not ProgramPublicationRegistry.supports_lesson_message(dict(content_kind="text", content_ref="Hi", materials=[item]))

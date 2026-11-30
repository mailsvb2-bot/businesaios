"""P2-44: learners and progress from existing enrollments and provider outcomes (no new module)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_progress_view_reads_only_existing_enrollments_and_provider_outcomes() -> None:
    ui = (ROOT / "frontend" / "src" / "ProgramPublicationWorkspace.jsx").read_text(encoding="utf-8")
    assert "VITE_BAI_PROGRAM_LEARNER_PROGRESS" in ui and "Ученики и прогресс" in ui
    view = ui[ui.index("{LEARNER_PROGRESS && enrollments.length ? ("):ui.index("{SIMPLE_LESSON_SEND && enrollments.length ? (() =>")]
    assert "providerOutcomes[enrollment.id]" in view and 'item.status === "provider_accepted"' in view
    assert "fetch(" not in view and "postJson" not in view and "getJson" not in view
    assert "прохождение урока не подтверждаются" in view  # completion is never invented


def test_backend_sources_exist_in_main() -> None:
    registry = (ROOT / "application" / "commerce" / "phase18_program_publication_registry.py").read_text(encoding="utf-8")
    assert "def list_enrollments(" in registry and "def list_lesson_provider_outcomes(" in registry
    assert '"lesson_completion_confirmed": False' in registry

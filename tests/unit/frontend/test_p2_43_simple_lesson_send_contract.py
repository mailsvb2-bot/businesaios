"""P2-43: learner -> lesson -> send -> check result, approval IDs hidden, server protections unchanged."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "frontend" / "src"


def test_four_step_flow_behind_flag() -> None:
    ui = (ROOT / "ProgramPublicationWorkspace.jsx").read_text(encoding="utf-8")
    assert "VITE_BAI_SIMPLE_LESSON_SEND" in ui
    for step in ("1. Ученик", "2. Урок", "3. Отправить на подтверждение", "4. Проверить результат"):
        assert step in ui, step


def test_approval_id_is_not_typed_in_the_simple_flow_but_server_checks_stay() -> None:
    ui = (ROOT / "ProgramPublicationWorkspace.jsx").read_text(encoding="utf-8")
    simple = ui[ui.index('{SIMPLE_LESSON_SEND && enrollments.length ? (() =>'):ui.index("Подробный режим")]
    assert "<input" not in simple  # no approval ID field in the simple flow
    assert 'const approvalKey = key + ":" + channel' in simple
    assert "suggestedApprovalIds[approvalKey]" in simple  # exact enrollment/lesson/channel
    assert "lessonUnresolved(enrollment, lesson)" in simple  # no duplicate while acceptance is unresolved
    # Same server boundaries as before: prepare -> Центр действий (approval), reconcile -> provider proof.
    assert "prepareLesson(enrollment, lesson, channel)" in simple
    assert "reconcileLesson(enrollment, lesson, channel, approvalId)" in simple
    assert "<details" in ui and "Подробный режим (технические идентификаторы)" in ui
    assert "lessonSendable(lesson)" in simple  # media without canonical route stays blocked

from pathlib import Path


def test_business_memory_projection_owner_exists() -> None:
    shim = Path('execution/business_memory_projection.py').read_text(encoding='utf-8')
    assert 'CANON_BUSINESS_MEMORY_PROJECTION_COMPAT_SHIM = True' in shim
    assert 'CANON_BUSINESS_MEMORY_PROJECTION_FINAL_OWNER = "application.memory.business_operating_memory"' in shim
    owner = Path('application/memory/business_operating_memory.py').read_text(encoding='utf-8')
    assert 'def project_business_memory_contract_bundle(' in owner
    assert 'def project_business_memory_meta_payloads(' in owner


def test_approval_gate_fingerprint_owner_exists() -> None:
    text = Path('execution/approval_gate_fingerprint.py').read_text(encoding='utf-8')
    assert 'CANON_APPROVAL_GATE_FINGERPRINT_OWNER = True' in text
    gate_text = Path('execution/approval_execution_gate.py').read_text(encoding='utf-8')
    assert 'from execution.approval_gate_fingerprint import build_execution_subject_fingerprint' in gate_text


def test_closed_loop_support_owner_exists() -> None:
    text = Path('execution/closed_loop_support.py').read_text(encoding='utf-8')
    assert 'def build_recovery_summary' in text
    orchestrator_text = Path('execution/closed_loop_orchestrator.py').read_text(encoding='utf-8')
    support = Path('execution/closed_loop_orchestrator_support.py').read_text(encoding='utf-8')
    assert 'from execution.closed_loop_orchestrator_support import (' in orchestrator_text
    for name in ('build_recovery_summary', 'normalize_approval_context', 'build_approval_handoff'):
        assert f'{name} as _{name}' in support
        assert f'def _{name}(' not in support
        assert f'_{name}(' in orchestrator_text

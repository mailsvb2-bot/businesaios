from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]

RISK_TERMS: dict[str, tuple[str, ...]] = {
    "P0_NO_SECOND_BRAIN": (
        "second_brain",
        "second-brain",
        "second brain",
        "no_second_brain",
        "anti_second_brain",
    ),
    "P0_SINGLE_DECISIONCORE": (
        "DecisionCore",
        "decision_core_singleton",
        "single_decision_core",
        "single_decisioncore",
        "no_second_decision_core",
    ),
    "P0_SINGLE_PATH": (
        "single_path",
        "singleton_execution_path",
        "single-path",
        "single path",
        "one execution contract",
        "single_entrypoint",
        "single entrypoint",
    ),
    "P0_ARCHITECTURE_BYPASS": (
        "architecture bypass",
        "architecture_bypass",
        "bypass scanner",
    ),
    "P0_RUNTIME_ACTIONS_REGISTRY": (
        "runtime actions registry",
        "runtime action",
        "actions_registry",
        "registration_manifest",
    ),
    "P0_DOCTOR_CONTRACT": (
        "doctor",
        "project shape",
        "workflow entrypoint",
        "empty ci files",
    ),
    "P1_ADMIN_SURFACE": (
        "admin",
        "control_plane",
        "control-plane",
        "approvals",
        "operator_override",
    ),
    "P1_EVIDENCE_REPLAY": (
        "evidence",
        "replay",
        "proof",
        "decision_ledger",
    ),
    "P1_CANONICAL_FLOW": (
        "signal",
        "state",
        "decision",
        "policy",
        "guard",
        "execution",
        "verification",
        "archive",
    ),
}

GATES_TO_INDEX = (
    "doctor",
    "fast",
    "full",
    "business-critical",
    "targeted-domain",
    "integrity",
    "test-quality",
    "all-tests",
)


@dataclass(frozen=True)
class ActiveRiskCoverage:
    risk_id: str
    test_files_found: list[str]
    active_gates: list[str]
    active_steps: list[str]
    status: str
    files_by_step: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class TestInventory:
    total_test_files: int
    all_tests_gate_present: bool
    pytest_root: str


@dataclass(frozen=True)
class ActiveTestIndex:
    risks: list[ActiveRiskCoverage]
    inventory: TestInventory

    def to_json(self) -> dict[str, Any]:
        return {
            "inventory": asdict(self.inventory),
            "risks": [asdict(item) for item in self.risks],
        }


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(term.lower() in lowered for term in terms)


def _test_inventory() -> dict[str, str]:
    # Match pytest.ini. These are selection candidates, never proof of a passed run.
    return {
        path.relative_to(ROOT).as_posix(): _read(path)
        for path in sorted((ROOT / "tests").rglob("test_*.py")) if path.is_file()
    }


def _gate_plan_steps() -> dict[str, tuple[str, ...]]:
    from scripts.ci.plan_registry import plan_for_gate

    out: dict[str, tuple[str, ...]] = {}
    for gate in GATES_TO_INDEX:
        plan = plan_for_gate(gate)

        steps = getattr(plan, "steps", ())
        names: list[str] = []
        for step in steps:
            if isinstance(step, str):
                names.append(step)
            else:
                names.append(str(getattr(step, "name", step)))
        out[gate] = tuple(names)
    return out


def _selected_files(files: list[str], targets: dict[str, tuple[str, ...]]) -> dict[str, list[str]]:
    selected = {}
    for step, roots in targets.items():
        matches = [path for path in files if any(path == root or path.startswith(root + "/") for root in roots)]
        if matches:
            selected[step] = matches
    return selected


def build_active_test_index() -> ActiveTestIndex:
    from scripts.ci import step_ids
    from scripts.ci.config import project_shape_config
    from scripts.ci.step_all_tests import TEST_ROOT
    from scripts.ci.step_registry import registered_step_names

    cfg = project_shape_config(ROOT)
    gate_steps = _gate_plan_steps()
    inventory_files = _test_inventory()
    suites = {
        step_ids.unit_tests(): cfg.unit_targets,
        step_ids.integration_tests(): cfg.optional_integration_targets,
        step_ids.business_critical_tests(): ("tests/business_critical",),
        step_ids.all_tests(): (TEST_ROOT,),
    }
    targets = {
        step: roots for step, roots in suites.items()
        if any(step in plan for plan in gate_steps.values())
        and step in registered_step_names()
    }
    risks: list[ActiveRiskCoverage] = []
    for risk_id, terms in RISK_TERMS.items():
        tests = [path for path, body in inventory_files.items() if _contains_any(f"{path}\n{body}", terms)]
        selected = _selected_files(tests, targets)
        gates = sorted(gate for gate, plan in gate_steps.items() if selected.keys() & set(plan))
        steps = sorted(selected)

        if steps == [step_ids.all_tests()]:
            status = "all_tests_only"
        elif tests and gates:
            status = "active"
        elif tests and not gates:
            status = "tests_found_but_no_active_gate_detected"
        else:
            status = "missing"

        risks.append(
            ActiveRiskCoverage(
                risk_id=risk_id,
                test_files_found=tests,
                active_gates=gates,
                active_steps=steps,
                status=status,
                files_by_step=selected,
            )
        )

    inventory = TestInventory(
        total_test_files=len(inventory_files),
        all_tests_gate_present=step_ids.all_tests() in targets and step_ids.all_tests() in gate_steps.get("all-tests", ()),
        pytest_root=TEST_ROOT,
    )
    return ActiveTestIndex(risks=risks, inventory=inventory)

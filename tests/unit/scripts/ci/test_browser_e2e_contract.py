from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

from scripts.ci import browser_evidence, execution, step_browser_e2e
from scripts.ci.plan_registry import allowed_gates, plan_for_gate, requires_release_runtime_environment
from scripts.ci.step_registry import handler_for_step
from scripts.ci.subprocess_io import CommandOutcome

TITLE = "onboarding creates a read-only OWNER workspace without persisting the API key"
SPEC = "onboarding-workspace.spec.js"
NO_PROVIDER_TITLE = "owner can create a protected workspace without selecting any integration"
STEP_SHA = "8d6789a4b0d9d30fcc28c8577045cdc3731613c1296bae8c59ce437d8db6f8b1"
SOURCE_SHA = "973b4c5a6233ec15ce17f26ec832c43d5487df3756f53f22dd834f0aedf3a160"
EVENT_TITLE = "event landing owner journey: draft stays private, publish becomes public, unpublish revokes access"
EVENT_SPEC = "event-landing-journey.spec.js"
EVENT_SOURCE_SHA = "bb97a853f730079803d21bf12fb19db8cd12494759061fc97b9bb4b83be86ba2"
SUPPORT_TITLE = "support console rejects owner credentials and processes bounded cases without key persistence"
SUPPORT_SPEC = "support-operator-journey.spec.js"
SUPPORT_SOURCE_SHA = "b4a134166583e33787ba3ad2695dfc0bdf3cc851cdd687a69cd13b9591710258"
PROGRAM_TITLE = "owner creates and publishes a multi-lesson program through the canonical catalog"
PROGRAM_SPEC = "program-publication-journey.spec.js"
PROGRAM_SOURCE_SHA = "7cb8dc79fcfe5a7dbbaaee5f961ce32c7976486eb3e224f0627b8b9167262575"
COMMERCIAL_CASES = (
    ("commercial_qualification_draft_verified", "owner validates commercial evidence and creates, cancels and replaces a confirmed experiment draft", "rejected", "experiment"),
    ("commercial_qualification_draft_ambiguous", "owner recovers ambiguous experiment save and cancellation without duplicate execution", "delivered", "experiment"),
    ("commercial_crm_followup_rejected", "owner reconciles rejected CRM follow-up before preparing a distinct request", "rejected", "followup"),
    ("commercial_crm_followup_delivered", "owner reconciles provider-confirmed CRM follow-up without claiming recipient delivery", "delivered", "followup"),
    ("commercial_order_psp_recovery", "owner quotes, creates and recovers a canonical sale through PSP and refund without inventing revenue", "rejected", "payment"),
    ("commercial_currency_reconciliation", "owner reconciles separately scoped currency evidence without stale profit claims", "rejected", "reconciliation"),
    ("mature_growth_review_completion", "owner does not repeat growth review actions omitted from bounded history", "rejected", "growth-completion"),
)
COMMERCIAL_SPEC = "commercial-sale-journey.spec.js"
COMMERCIAL_SOURCE_SHA = "c5d9ce8580a67784a4e7db2af714f63b3e8e4bd52085a2ca430a8277c6aad91c"
DIRECTORY_TITLE = "platform directory search is scoped, audited and cleared on revocation"
DIRECTORY_SPEC = "platform-directory-journey.spec.js"
DIRECTORY_SOURCE_SHA = "dab3b0d2dcb32bedbba080addf495b7778b6d71f0cccb59021f07be2d6e5b0ba"
RECOVERY_TITLE = "owner recovers an existing lesson approval without browser-local IDs or a duplicate send"
RECOVERY_SPEC = "program-lesson-recovery.spec.js"
RECOVERY_SOURCE_SHA = "b67afcacae301fe77d652421ed3b50836bd9f7b4850f240ebd6763d8ae69fdc8"
CALENDAR_TITLE = "owner publication calendar distinguishes unprovisioned accounts and manual status"
CALENDAR_SPEC = "publication-calendar-journey.spec.js"
CALENDAR_SOURCE_SHA = "befce83ed5c9c52b5cb1c713dd503f92d16a4c9f218b1f49fb5af4b7456a197f"
ACCOUNT_REVIEW_TITLE = "owner requests and two account holders independently confirm access without merging"
ACCOUNT_REVIEW_SPEC = "account-review-journey.spec.js"
ACCOUNT_REVIEW_SOURCE_SHA = "49c5a6dd0df788236ff58e69e28d4a2801764a847df8d23010f3a06b47174be5"
CUSTOMER_HISTORY_TITLE = "owner sees imported history only for the selected customer without overwriting current work"
CUSTOMER_HISTORY_SPEC = "customer-imported-history.spec.js"
CUSTOMER_HISTORY_SOURCE_SHA = "44ba92b370ebf0fc6f9511677c1963e058fb4627fa0fc694898bd6aeb8080ac3"
PUBLIC_MARKET_TITLE = "owner reads scoped public market evidence without inventing buyer demand"
PUBLIC_MARKET_SPEC = "public-market-observation.spec.js"
PUBLIC_MARKET_SOURCE_SHA = "b2a93759e6229c47f2c87cb4f4d4e02c7cf81ecf09ade9fec474e36ede33ec19"
SPEND_TITLE = "owner sees partial cabinet spend, rereads without spending and recovers"
SPEND_SPEC = "confirmed-ad-spend-journey.spec.js"
SPEND_SOURCE_SHA = "b5e0f4319c2ecf4ef9e3d0abf1d6f6664b94d3b95bc96e6a6125990c82cb43e9"
EVENT_PROMOTION_TITLE = "owner calculates promotion for the exact published event without launching an ad"
EVENT_PROMOTION_SPEC = "event-promotion-journey.spec.js"
EVENT_PROMOTION_SOURCE_SHA = "ac966e23c00e36f379fa7ac1b179613fecdc593e493d3133d5e10d64e9d8d627"
DRAFT_MESSENGER_TITLE = "owner reviews exact messenger draft without silently substituting another recipient"
DRAFT_MESSENGER_SPEC = "decision-draft-messenger-journey.spec.js"
DRAFT_MESSENGER_SOURCE_SHA = "55f35b7039e3e8709ef5ebad6921152216c33aa1f795c669a0c085bef2c11871"
BROWSER_SCENARIOS = (
    (TITLE, SPEC), (NO_PROVIDER_TITLE, SPEC), (EVENT_TITLE, EVENT_SPEC), (SUPPORT_TITLE, SUPPORT_SPEC),
    (PROGRAM_TITLE, PROGRAM_SPEC), *((case[1], COMMERCIAL_SPEC) for case in COMMERCIAL_CASES), (DIRECTORY_TITLE, DIRECTORY_SPEC),
    (RECOVERY_TITLE, RECOVERY_SPEC), (CALENDAR_TITLE, CALENDAR_SPEC), (ACCOUNT_REVIEW_TITLE, ACCOUNT_REVIEW_SPEC), (CUSTOMER_HISTORY_TITLE, CUSTOMER_HISTORY_SPEC),
    (PUBLIC_MARKET_TITLE, PUBLIC_MARKET_SPEC), (SPEND_TITLE, SPEND_SPEC),
    (EVENT_PROMOTION_TITLE, EVENT_PROMOTION_SPEC), (DRAFT_MESSENGER_TITLE, DRAFT_MESSENGER_SPEC),
)
STEP_SHAPE = json.loads(Path("tests/fixtures/playwright/onboarding-step-shape.json").read_text(encoding="utf-8"))
MATRIX = [
    {"name": "Mobile Safari", "device": "iPhone 12", "engine": "webkit", "surface": "mobile"},
    {"name": "webkit", "device": "Desktop Safari", "engine": "webkit", "surface": "desktop"},
    {"name": "Mobile Chrome", "device": "Pixel 5", "engine": "chromium", "surface": "mobile"},
    {"name": "firefox", "device": "Desktop Firefox", "engine": "firefox", "surface": "desktop"},
    {"name": "chromium", "device": "Desktop Chrome", "engine": "chromium", "surface": "desktop"},
]


def test_browser_contract_plans_provisioning_and_security_are_locked() -> None:
    contract = json.loads(Path(browser_evidence.BROWSER_PROJECT_MATRIX).read_text(encoding="utf-8"))
    assert contract == {
        "schema": browser_evidence.BROWSER_PROJECT_MATRIX_SCHEMA,
        "projects": MATRIX,
        "scenarios": [{
            "id": "onboarding_owner_workspace", "title": TITLE, "file": SPEC,
            "detail_step_sha256": STEP_SHA, "source_sha256": SOURCE_SHA,
        }, {
            "id": "onboarding_owner_no_provider", "title": NO_PROVIDER_TITLE, "file": SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": SOURCE_SHA,
        }, {
            "id": "event_landing_owner_publication", "title": EVENT_TITLE, "file": EVENT_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": EVENT_SOURCE_SHA,
        }, {
            "id": "support_operator_claim_resolve", "title": SUPPORT_TITLE, "file": SUPPORT_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": SUPPORT_SOURCE_SHA,
        }, {
            "id": "program_publication_owner_journey", "title": PROGRAM_TITLE, "file": PROGRAM_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": PROGRAM_SOURCE_SHA,
        }, *({"id": case[0], "title": case[1], "file": COMMERCIAL_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": COMMERCIAL_SOURCE_SHA,
        } for case in COMMERCIAL_CASES), {
            "id": "platform_directory_access_review", "title": DIRECTORY_TITLE, "file": DIRECTORY_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": DIRECTORY_SOURCE_SHA,
        }, {
            "id": "program_lesson_approval_recovery", "title": RECOVERY_TITLE, "file": RECOVERY_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": RECOVERY_SOURCE_SHA,
        }, {
            "id": "owner_publication_calendar", "title": CALENDAR_TITLE, "file": CALENDAR_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": CALENDAR_SOURCE_SHA,
        }, {
            "id": "account_consolidation_dual_review", "title": ACCOUNT_REVIEW_TITLE, "file": ACCOUNT_REVIEW_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": ACCOUNT_REVIEW_SOURCE_SHA,
        }, {
            "id": "customer_imported_history_selection", "title": CUSTOMER_HISTORY_TITLE, "file": CUSTOMER_HISTORY_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": CUSTOMER_HISTORY_SOURCE_SHA,
        }, {
            "id": "public_market_owner_observation", "title": PUBLIC_MARKET_TITLE, "file": PUBLIC_MARKET_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": PUBLIC_MARKET_SOURCE_SHA,
        }, {
            "id": "confirmed_ad_spend_refresh_owner", "title": SPEND_TITLE, "file": SPEND_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": SPEND_SOURCE_SHA,
        }, {
            "id": "event_promotion_owner_read_only", "title": EVENT_PROMOTION_TITLE, "file": EVENT_PROMOTION_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": EVENT_PROMOTION_SOURCE_SHA,
        }, {
            "id": "owner_decision_draft_messenger_scope", "title": DRAFT_MESSENGER_TITLE, "file": DRAFT_MESSENGER_SPEC,
            "proof_mode": "source_locked_execution", "source_sha256": DRAFT_MESSENGER_SOURCE_SHA,
        }],
    }
    assert browser_evidence.browser_project_names() == tuple(item["name"] for item in MATRIX)
    config = Path("frontend/playwright.config.js").read_text(encoding="utf-8")
    scenario_path = Path("frontend/e2e/onboarding-workspace.spec.js")
    scenario = scenario_path.read_text(encoding="utf-8")
    assert hashlib.sha256(scenario_path.read_bytes()).hexdigest() == SOURCE_SHA
    assert hashlib.sha256(Path("frontend/e2e/event-landing-journey.spec.js").read_bytes()).hexdigest() == EVENT_SOURCE_SHA
    operator_spec = Path("frontend/e2e/support-operator-journey.spec.js")
    assert hashlib.sha256(operator_spec.read_bytes()).hexdigest() == SUPPORT_SOURCE_SHA
    assert hashlib.sha256(Path("frontend/e2e/program-publication-journey.spec.js").read_bytes()).hexdigest() == PROGRAM_SOURCE_SHA
    commercial_spec = Path("frontend/e2e") / COMMERCIAL_SPEC
    assert hashlib.sha256(commercial_spec.read_bytes()).hexdigest() == COMMERCIAL_SOURCE_SHA
    commercial_source = commercial_spec.read_text(encoding="utf-8")
    for _, title, mode, phase in COMMERCIAL_CASES:
        assert f'test("{title}"' in commercial_source
        assert commercial_source.count(f'await exerciseSale(page, info, "{mode}", "{phase}");') == 1
    directory_spec = Path("frontend/e2e") / DIRECTORY_SPEC
    assert hashlib.sha256(directory_spec.read_bytes()).hexdigest() == DIRECTORY_SOURCE_SHA
    assert f'test("{DIRECTORY_TITLE}"' in directory_spec.read_text(encoding="utf-8")
    recovery_spec = Path("frontend/e2e") / RECOVERY_SPEC
    assert hashlib.sha256(recovery_spec.read_bytes()).hexdigest() == RECOVERY_SOURCE_SHA
    assert f'test("{RECOVERY_TITLE}"' in recovery_spec.read_text(encoding="utf-8")
    calendar_spec = Path("frontend/e2e") / CALENDAR_SPEC
    assert hashlib.sha256(calendar_spec.read_bytes()).hexdigest() == CALENDAR_SOURCE_SHA
    assert f'test("{CALENDAR_TITLE}"' in calendar_spec.read_text(encoding="utf-8")
    assert hashlib.sha256((Path("frontend/e2e") / ACCOUNT_REVIEW_SPEC).read_bytes()).hexdigest() == ACCOUNT_REVIEW_SOURCE_SHA
    customer_history_spec = Path("frontend/e2e") / CUSTOMER_HISTORY_SPEC
    assert hashlib.sha256(customer_history_spec.read_bytes()).hexdigest() == CUSTOMER_HISTORY_SOURCE_SHA
    assert f'test("{CUSTOMER_HISTORY_TITLE}"' in customer_history_spec.read_text(encoding="utf-8")
    public_market_spec = Path("frontend/e2e") / PUBLIC_MARKET_SPEC
    assert hashlib.sha256(public_market_spec.read_bytes()).hexdigest() == PUBLIC_MARKET_SOURCE_SHA
    assert f'test("{PUBLIC_MARKET_TITLE}"' in public_market_spec.read_text(encoding="utf-8")
    spend_spec = Path("frontend/e2e") / SPEND_SPEC
    assert hashlib.sha256(spend_spec.read_bytes()).hexdigest() == SPEND_SOURCE_SHA
    assert f'test("{SPEND_TITLE}"' in spend_spec.read_text(encoding="utf-8")
    for spec, title, source_sha in ((EVENT_PROMOTION_SPEC, EVENT_PROMOTION_TITLE, EVENT_PROMOTION_SOURCE_SHA),
                                    (DRAFT_MESSENGER_SPEC, DRAFT_MESSENGER_TITLE, DRAFT_MESSENGER_SOURCE_SHA)):
        path = Path("frontend/e2e") / spec
        assert hashlib.sha256(path.read_bytes()).hexdigest() == source_sha
        assert f'test("{title}"' in path.read_text(encoding="utf-8")
    assert 'test("support console rejects owner credentials' in operator_spec.read_text(encoding="utf-8")
    assert 'await page.getByRole("button", { name: "Взять в работу" }).click()' in operator_spec.read_text(encoding="utf-8")
    assert 'test("event landing owner journey: draft stays private' in Path("frontend/e2e/event-landing-journey.spec.js").read_text(encoding="utf-8")
    assert 'readFileSync(new URL("./e2e/project-matrix.json", import.meta.url)' in config
    assert f'projectMatrix.schema !== "{browser_evidence.BROWSER_PROJECT_MATRIX_SCHEMA}"' in config
    assert 'actualSourceSha256 !== sourceSha256' in config
    assert 'proofMode === "step_fingerprint"' in config
    assert 'proofMode === "source_locked_execution"' in config
    assert 'canonicalHash.test(sourceSha256)' in config
    assert "browserName: entry.engine" in config and 'trace: "off"' in config
    assert "globalTimeout: 540_000" in config and "timeout: 90_000" in config
    assert "fullyParallel: false" in config and "retries: 0" in config
    assert 'screenshot: "only-on-failure"' in config
    assert 'video: process.env.CI === "1" ? "off" : "retain-on-failure"' in config
    assert all(f'["{reporter}"' in config for reporter in ("junit", "json", "html"))
    assert 'workers: process.env.CI === "1" && os.availableParallelism() >= 4 ? 3 : 2' in config
    assert "name: entry.name, workers: 1" in config
    assert 'const runtimeMode = process.env.BAIOS_E2E_RUNTIME_MODE || "development"' in config
    assert 'const production = runtimeMode === "production"' in config
    assert '"DATABASE_URL", "DECISION_SIGNING_SECRET", "API_CONTROL_PLANE_API_KEY_PEPPER"' in config
    assert '"BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_B64", "BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE"' in config
    assert 'APP_ENV: production ? "production" : "dev"' in config
    assert 'ENV: production ? "production" : "dev"' in config
    assert 'API_CONTROL_PLANE_ALLOW_DEV_FALLBACKS: production ? "0"' in config
    assert 'BUSINESAIOS_API_KEY_STORE_BACKEND: production ? "file"' in config
    assert 'BUSINESAIOS_KEY_PROVIDER_BACKEND: production ? "file"' in config
    assert 'find((item) => item?.id === "onboarding_owner_workspace")' in scenario
    assert "test(canonicalScenario.title" in scenario and "testInfo.project.name" in scenario
    assert f'test("{NO_PROVIDER_TITLE}"' in scenario
    assert "hasNoHorizontalOverflow" in scenario and "indexedDB.databases()" in scenario and "context().cookies()" in scenario
    assert "expect(ownerKey)" not in scenario and ".toContain(ownerKey)" not in scenario
    assert "browser" in allowed_gates() and callable(handler_for_step("browser-e2e"))
    assert tuple(step.name for step in plan_for_gate("browser").steps) == (
        "assert-project-shape", "dependency-lock", "doctor-check", "browser-e2e",
    )
    assert "browser-e2e" not in tuple(step.name for step in plan_for_gate("full").steps)
    for gate in ("release", "pre-release"):
        names = tuple(step.name for step in plan_for_gate(gate).steps)
        assert names[names.index("production-boot") + 1:names.index("verify-release")] == ("browser-e2e",)
        assert requires_release_runtime_environment(gate=gate, step_name="browser-e2e")
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    deep = Path(".github/workflows/deep-release-validation.yml").read_text(encoding="utf-8")
    for workflow in (ci, deep):
        assert "npm ci --ignore-scripts --no-audit --no-fund" in workflow
        assert "./node_modules/.bin/playwright install --with-deps chromium firefox webkit" in workflow
        assert "npx playwright" not in workflow
    assert "python -m scripts.ci.cli --gate browser" in ci
    assert ".venv/bin/python -m scripts.ci.cli --gate release" in deep and "DATABASE_URL=$DATABASE_URL" in deep
    browser, rebuild, verify, upload, evidence = (
        ci.index(name) for name in (
            "- name: Run canonical browser gate", "- name: Rebuild canonical production frontend bundle",
            "- name: Verify production bundle", "- name: Upload frontend bundle", "- name: Upload browser evidence",
        )
    )
    assert browser < rebuild < verify < upload < evidence
    assert "env -u VITE_API_BASE npm run build" in ci and 'grep -R -F -q "https://api.businessaios.ru" frontend/dist' in ci
    assert "if: success()" in ci[upload:evidence] and "if: always()" not in ci[upload:evidence]
    assert "if: always()" in ci[evidence:ci.index("\n  complete-tree:", evidence)]


def test_release_browser_runtime_is_fail_closed(monkeypatch, tmp_path) -> None:
    for key in ("BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE", "POSTGRES_EVENT_STORE_ENABLED"):
        monkeypatch.delenv(key, raising=False)
    with execution._step_environment(gate="release", step_name="browser-e2e"):
        assert os.environ["BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE"] == "1"
        assert "POSTGRES_EVENT_STORE_ENABLED" not in os.environ
    monkeypatch.setenv("BAIOS_CI_ACTIVE_GATE", "release")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        step_browser_e2e._runtime_env(sha="a" * 40, runtime_dir=str(tmp_path))
    database_url = "postgresql://proof@127.0.0.1:5432/businessaios"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "10")
    monkeypatch.setenv("PGOPTIONS", "-c statement_timeout=60000 -c lock_timeout=10000")
    env, mode, storage = step_browser_e2e._runtime_env(sha="a" * 40, runtime_dir=str(tmp_path))
    assert (mode, storage) == ("production", "postgres")
    assert env["DATABASE_URL"] == database_url
    assert env["ENV"] == env["APP_ENV"] == "production" and env["BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE"] == "1"
    assert env["API_CONTROL_PLANE_ALLOW_DEV_FALLBACKS"] == "0" and env["BUSINESAIOS_API_KEY_STORE_BACKEND"] == "file"
    assert env["BUSINESAIOS_KEY_PROVIDER_BACKEND"] == "file" and env["DECISION_SIGNING_SECRET"] != "dev-secret"
    assert env["PGCONNECT_TIMEOUT"] == "10" and "lock_timeout=10000" in env["PGOPTIONS"]
    assert len(base64.b64decode(env["BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_B64"])) == 32


@pytest.mark.parametrize("value, expected", [(0, 0), (31, 31), ("5", 5), (-0.5, -1), (1.25, -1), (True, -1), ("1.0", -1)])
def test_evidence_integer_types_are_strict(value, expected) -> None:
    assert browser_evidence._integer(value) == expected


@pytest.mark.parametrize("value, expected", [
    ("2026-08-11T10:48:09.726Z", True), ("2026-08-11T10:48:09+00:00", True),
    ({"not": "a timestamp"}, False), (123, False), ("not-a-timestamp", False),
    ("2026-08-11", False), ("2026-08-11T10:48:09", False),
])
def test_evidence_timestamp_types_are_strict(value, expected) -> None:
    assert browser_evidence._timestamp(value) is expected


def test_volatile_observation_datetime_does_not_change_canonical_step_fingerprint() -> None:
    def step(value: str) -> dict:
        return {
            "title": f'Fill "{value}" getByLabel(\'Когда произошло\')',
            "startTime": "2026-08-11T10:48:09.726Z", "duration": 1, "steps": [],
            "attachments": [], "count": 1, "skipped": False,
        }

    first = browser_evidence._step_fingerprint([step("2026-09-10T22:11")], SPEC, "chromium")
    second = browser_evidence._step_fingerprint([step("2026-09-11T00:07")], SPEC, "chromium")
    assert first == second
    assert browser_evidence._step_fingerprint([step("not-a-datetime")], SPEC, "chromium") != first



def test_shared_playwright_browser_launch_hook_is_order_independent_but_tamper_safe() -> None:
    # With two specs in one Playwright worker, only the first one launches a
    # browser. The locked owner journey must not depend on spec execution order.
    chromium = [_fixture_step(node, "chromium") for node in STEP_SHAPE]
    assert browser_evidence._step_fingerprint(chromium, SPEC, "chromium") == STEP_SHA

    reused_browser = json.loads(json.dumps(chromium))
    before = reused_browser[0]
    before["steps"] = [child for child in before["steps"] if child["title"] != 'Fixture "browser"']
    assert browser_evidence._step_fingerprint(reused_browser, SPEC, "chromium") == STEP_SHA

    changed_browser_launch = json.loads(json.dumps(chromium))
    changed_browser_launch[0]["steps"][0]["steps"][0]["title"] = "Unexpected launch operation"
    assert browser_evidence._step_fingerprint(changed_browser_launch, SPEC, "chromium") != STEP_SHA

    changed_user_action = json.loads(json.dumps(reused_browser))
    changed_user_action[9]["title"] = "Wrong action"
    assert browser_evidence._step_fingerprint(changed_user_action, SPEC, "chromium") != STEP_SHA


def _json_result() -> dict:
    return {
        "workerIndex": 0, "parallelIndex": 0, "status": "passed", "duration": 1, "errors": [],
        "stdout": [], "stderr": [], "retry": 0, "startTime": "2026-08-11T10:48:09.726Z",
        "annotations": [], "attachments": [],
    }


def _embedded(
    project: str,
    title: str = TITLE,
    file: str = SPEC,
    attempts: int = 1,
    extra: dict | None = None,
) -> dict:
    result = {"attachments": [], "workerIndex": 0, "startTime": "2026-08-11T10:48:09.726Z"}
    result.update(extra or {})
    return {
        "testId": f"browser-{project}", "title": title, "projectName": project,
        "location": {"file": file, "line": 21, "column": 1}, "duration": 1,
        "annotations": [], "tags": [], "outcome": "expected", "path": [], "ok": True,
        "results": [dict(result) for _ in range(attempts)],
    }


def _fixture_step(node: dict, project: str) -> dict:
    slug = "-".join(project.lower().split())
    title = str(node["title"])
    title = title.replace("browser-e2e+{project}@example.test", f"browser-e2e+{slug}@example.test")
    title = title.replace("{project}", project)
    step = {
        "title": title, "startTime": "2026-08-11T10:48:09.726Z", "duration": 1,
        "steps": [_fixture_step(child, project) for child in node["children"]],
        "attachments": [], "count": 1, "skipped": False,
    }
    if node["location"]:
        file, line, column = node["location"]
        step.update(location={"file": file, "line": line, "column": column}, snippet="locked Playwright fixture")
    return step


def _detail_test(test: dict, *, truncated_steps: bool = False) -> dict:
    detail = dict(test)
    project = str(test["projectName"])
    steps = [_fixture_step(node, project) for node in STEP_SHAPE]
    detail["results"] = [{
        "duration": 1, "startTime": "2026-08-11T10:48:09.726Z", "retry": 0,
        "steps": steps[:1] if truncated_steps else steps,
        "errors": [], "status": "passed", "attachments": [], "annotations": [], "workerIndex": 0,
    }]
    return detail


def _outputs(
    browser: Path,
    *,
    projects: tuple[str, ...] | None = None,
    title: str = TITLE,
    file: str = SPEC,
    duplicate: bool = False,
    skipped: int = 0,
    attempts: int = 1,
    html_extra: dict | None = None,
    html_data: bool = True,
    truncated_steps: bool = False,
    json_errors: bool = False,
    html_errors: bool = False,
) -> None:
    names = projects or browser_evidence.browser_project_names()
    # Every reviewed scenario must appear in every browser and in every
    # independent reporter. An extra, missing, retried or failed test must not
    # accidentally turn into a passing release proof.
    scenarios = [(title, file), *BROWSER_SCENARIOS[1:]]
    specs = [
        {"title": scenario_title, "file": scenario_file, "line": 21, "column": 1, "ok": True, "tests": [{
            "expectedStatus": "passed", "projectName": project, "status": "expected",
            "results": [dict(_json_result()) for _ in range(attempts)],
        }]}
        for scenario_title, scenario_file in scenarios for project in names
    ]
    browser.mkdir(parents=True, exist_ok=True)
    (browser / "playwright.json").write_text(json.dumps({
        "config": {"projects": [{"name": name} for name in names]}, "errors": [{"message": "reporter failure"}] if json_errors else [],
        "suites": [{"specs": specs, "suites": []}],
        "stats": {"expected": len(names) * len(scenarios), "unexpected": 0, "skipped": skipped, "flaky": 0},
    }), encoding="utf-8")
    suites = "".join(
        '<testsuite hostname="' + project + '" tests="' + str(len(scenarios)) + '" failures="0" skipped="0" errors="0">'
        + "".join(f'<testcase name="{scenario_title}" classname="{scenario_file}"/>' for scenario_title, scenario_file in scenarios)
        + '</testsuite>'
        for project in names
    )
    total = len(names) * len(scenarios)
    (browser / "junit.xml").write_text(f'<testsuites tests="{total}" failures="0" skipped="0" errors="0">{suites}</testsuites>', encoding="utf-8")
    report_files = []
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
        for index, (scenario_title, scenario_file) in enumerate(scenarios):
            tests = [_embedded(project, scenario_title, scenario_file, attempts, html_extra) for project in names]
            if duplicate:
                tests *= 2
            file_id = f"canonical-browser-spec-{index}"
            stats = {"total": len(tests), "expected": len(tests), "unexpected": 0, "flaky": 0, "skipped": 0, "ok": True}
            report_files.append({"fileId": file_id, "fileName": scenario_file, "tests": tests, "stats": stats})
            if html_data:
                handle.writestr(f"{file_id}.json", json.dumps({
                    "fileId": file_id, "fileName": scenario_file,
                    "tests": [_detail_test(test, truncated_steps=truncated_steps) for test in tests],
                }))
        aggregate = {
            "total": sum(len(item["tests"]) for item in report_files),
            "expected": sum(len(item["tests"]) for item in report_files),
            "unexpected": 0, "flaky": 0, "skipped": 0, "ok": True,
        }
        handle.writestr("report.json", json.dumps({
            "projectNames": list(names), "errors": [{"message": "reporter failure"}] if html_errors else [],
            "files": report_files, "stats": aggregate,
        }))
    html = base64.b64encode(archive.getvalue()).decode("ascii")
    (browser / "html").mkdir(exist_ok=True)
    (browser / "html" / "index.html").write_text(
        f'<!DOCTYPE html><html><head><title>Playwright Test Report</title></head><body><template id="playwrightReportBase64">data:application/zip;base64,{html}</template></body></html>', encoding="utf-8",
    )


def test_evidence_requires_exact_projects_canonical_identity_and_three_real_artifacts(tmp_path) -> None:
    browser, names = tmp_path / "browser", browser_evidence.browser_project_names()
    _outputs(browser)
    snapshot = browser_evidence.browser_artifact_snapshot(browser)
    assert snapshot and [item["name"] for item in snapshot["projects"]] == list(names)
    assert all(item["tests"] == len(BROWSER_SCENARIOS) for item in snapshot["projects"]) and snapshot["artifacts"]["junit"]["tests"] == len(names) * len(BROWSER_SCENARIOS)
    canonical = browser_evidence._matrix_snapshot()
    assert canonical and browser_evidence._scenario_matrix([(p, title, file) for p in names for title, file in BROWSER_SCENARIOS], names, canonical[1])
    # Fingerprints are pinned to the complete 128-step onboarding journey.
    # Dynamic browser identity and observation timestamp alone must not
    # invalidate an otherwise identical real user journey.
    for project in names:
        normalized = [_fixture_step(node, project) for node in STEP_SHAPE]
        assert browser_evidence._step_fingerprint(normalized, SPEC, project) == STEP_SHA

    assert browser_evidence._scenario_matrix([(p, "forged scenario", "forged.spec.js") for p in names], names, canonical[1]) is None
    for mutate in (
        lambda: _outputs(browser, projects=names[:-1]),
        lambda: _outputs(browser, title="forged scenario", file="forged.spec.js"),
        lambda: _outputs(browser, duplicate=True),
        lambda: _outputs(browser, attempts=2),
        lambda: _outputs(browser, html_extra={"status": "failed", "errors": [{"message": "forged"}]}),
        lambda: _outputs(browser, html_data=False),
        lambda: _outputs(browser, truncated_steps=True),
        lambda: _outputs(browser, json_errors=True),
        lambda: _outputs(browser, html_errors=True),
    ):
        mutate()
        assert browser_evidence.browser_artifact_snapshot(browser) is None
    _outputs(browser)
    payload = json.loads((browser / "playwright.json").read_text(encoding="utf-8"))
    result = payload["suites"][0]["specs"][0]["tests"][0]["results"][0]
    result["stdout"], result["attachments"] = [42], [False]
    (browser / "playwright.json").write_text(json.dumps(payload), encoding="utf-8")
    assert browser_evidence.browser_artifact_snapshot(browser) is None
    _outputs(browser)
    payload = json.loads((browser / "playwright.json").read_text(encoding="utf-8"))
    payload["suites"][0]["specs"][0]["tests"][0]["results"][0] = {"status": "passed", "errors": []}
    (browser / "playwright.json").write_text(json.dumps(payload), encoding="utf-8")
    assert browser_evidence.browser_artifact_snapshot(browser) is None
    _outputs(browser)
    payload = json.loads((browser / "playwright.json").read_text(encoding="utf-8"))
    payload["suites"] = []
    (browser / "playwright.json").write_text(json.dumps(payload), encoding="utf-8")
    assert browser_evidence.browser_artifact_snapshot(browser) is None
    _outputs(browser)
    (browser / "junit.xml").write_text("<root><testcase name='forged'/></root>", encoding="utf-8")
    assert browser_evidence.browser_artifact_snapshot(browser) is None


def test_browser_rejects_stderr_reporter_chunks_even_when_buffer_is_empty(tmp_path) -> None:
    browser = tmp_path / "browser"
    for chunk in ({"text": "unexpected"}, {"buffer": "eA=="}, {"buffer": ""}):
        _outputs(browser)
        payload = json.loads((browser / "playwright.json").read_text(encoding="utf-8"))
        result = payload["suites"][0]["specs"][0]["tests"][0]["results"][0]
        result["stderr"] = [chunk]
        (browser / "playwright.json").write_text(json.dumps(payload), encoding="utf-8")
        assert browser_evidence.browser_artifact_snapshot(browser) is None


def test_browser_rejection_reports_static_invariant_without_report_content(tmp_path) -> None:
    browser = tmp_path / "browser"
    _outputs(browser)
    diagnostic: dict = {}
    assert browser_evidence.browser_artifact_snapshot(browser, diagnostic)
    assert diagnostic == {}
    (browser / "playwright.json").write_text(json.dumps({"errors": ["synthetic-private-marker"], "config": {}}), encoding="utf-8")
    assert browser_evidence.browser_artifact_snapshot(browser, diagnostic) is None
    assert diagnostic["phase"] == "json" and diagnostic["kind"] == "ValueError"
    assert diagnostic["invariant"].startswith("_json_report:")
    assert diagnostic["invariant"].split(":")[1].isdigit()
    assert "synthetic-private-marker" not in repr(diagnostic)
    _outputs(browser)
    (browser / "junit.xml").unlink()
    diagnostic.clear()
    assert browser_evidence.browser_artifact_snapshot(browser, diagnostic) is None
    assert diagnostic["phase"] == "junit" and diagnostic["kind"] == "FileNotFoundError"
    assert set(diagnostic) == {"phase", "kind", "invariant"}
    assert str(browser) not in repr(diagnostic)


def _run_step(monkeypatch, tmp_path, *, skipped: int = 0, diagnostics: bool = True):
    root, runtime = tmp_path / "repo", tmp_path / "runtime"
    reports, browser = root / "artifacts" / "ci", root / "artifacts" / "ci" / "browser-e2e"
    (root / "frontend").mkdir(parents=True)
    runtime.mkdir()
    monkeypatch.setenv("BAIOS_CI_TARGET_SHA", "a" * 40)
    monkeypatch.setattr(step_browser_e2e, "repo_root", lambda: root)
    monkeypatch.setattr(step_browser_e2e, "reports_dir", lambda: reports)
    monkeypatch.setattr(step_browser_e2e.shutil, "which", lambda command: "/usr/bin/npm")
    monkeypatch.setattr(step_browser_e2e.tempfile, "mkdtemp", lambda **kwargs: str(runtime))
    captured = {}

    def run(*args, **kwargs):
        captured.update(kwargs)
        if diagnostics:
            _outputs(browser, skipped=skipped)
        return CommandOutcome(0, "", "")

    monkeypatch.setattr(step_browser_e2e, "run_command", run)
    result = step_browser_e2e.run()
    return result, json.loads((reports / "browser-e2e-evidence.json").read_text(encoding="utf-8")), captured


def test_browser_step_requires_complete_matrix_and_fails_closed(monkeypatch, tmp_path) -> None:
    result, evidence, captured = _run_step(monkeypatch, tmp_path)
    assert result[0] and evidence["status"] == "PASS" and evidence["schema"] == browser_evidence.BROWSER_EVIDENCE_SCHEMA
    assert [item["name"] for item in evidence["projects"]] == list(browser_evidence.browser_project_names())
    assert captured["env"]["BAIOS_E2E_PYTHON"] == sys.executable
    assert captured["stream_output"] is True and captured["timeout"] == 600
    assert evidence["exact_sha"] == "a" * 40 and evidence["runtime_mode"] == "development"
    assert evidence["storage_backend"] == "isolated-local" and all(item["tests"] == len(BROWSER_SCENARIOS) for item in evidence["projects"])
    assert evidence["project_matrix"]["sha256"] == browser_evidence._matrix_snapshot()[2]
    for skipped, diagnostics in ((1, True), (0, False)):
        child = tmp_path / f"case-{skipped}-{diagnostics}"
        child.mkdir()
        failed, proof, _ = _run_step(monkeypatch, child, skipped=skipped, diagnostics=diagnostics)
        assert not failed[0] and proof["status"] == "FAIL"

def test_live_browser_process_timeout_reaps_process_group(tmp_path) -> None:
    import time

    from scripts.ci.subprocess_io import run_command

    start = time.monotonic()
    outcome = run_command(
        [sys.executable, "-c", "import subprocess, sys, time; "
         "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
         "print('browser child started', flush=True); time.sleep(30)"],
        cwd=tmp_path, timeout=0.3, stream_output=True,
    )
    assert outcome.returncode == 124
    assert "TIMEOUT" in outcome.stderr
    assert time.monotonic() - start < 8


def test_live_browser_process_success_has_no_timeout(tmp_path) -> None:
    from scripts.ci.subprocess_io import run_command

    outcome = run_command(
        [sys.executable, "-c", "print('browser passed')"],
        cwd=tmp_path, timeout=5, stream_output=True,
    )
    assert outcome.returncode == 0 and not outcome.stderr

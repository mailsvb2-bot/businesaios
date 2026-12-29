from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import time
from http.cookies import SimpleCookie

from scripts.ci.paths import repo_root


_HTTP_REQUEST_TIMEOUT_SECONDS = 15


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _log_tail(path, limit: int = 12000) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"<api log unavailable: {exc}>"
    return text[-limit:]


def _request(port: int, path: str, *, method: str = "GET", headers: dict | None = None, payload: dict | None = None, cookies: dict[str, str] | None = None) -> tuple[int, dict]:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request_headers = dict(headers or {})
    if cookies:
        request_headers.setdefault("Cookie", "; ".join(f"{key}={value}" for key, value in cookies.items()))
    if body is not None:
        request_headers.setdefault("Content-Type", "application/json")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=_HTTP_REQUEST_TIMEOUT_SECONDS)
    try:
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        raw = response.read().decode("utf-8", errors="replace")
        if cookies is not None:
            for header, value in response.getheaders():
                if header.lower() != "set-cookie":
                    continue
                parsed = SimpleCookie()
                parsed.load(value)
                for key, morsel in parsed.items():
                    cookies[key] = morsel.value
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            data = {"raw": raw}
        return response.status, data
    finally:
        connection.close()


def _wait_until_healthy(port: int, process: subprocess.Popen, log_path) -> None:
    deadline, last_error = time.monotonic() + 40, ""
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"canonical API process exited early ({process.returncode})\n{_log_tail(log_path)}")
        try:
            status, payload = _request(port, "/health")
            if status == 200:
                return
            last_error = f"HTTP {status}: {payload!r}"[:1000]
        except (OSError, http.client.HTTPException) as exc:
            last_error = str(exc)
        time.sleep(0.25)
    raise AssertionError(f"canonical API did not become healthy: {last_error}\n{_log_tail(log_path)}")


def test_real_api_onboarding_issues_owner_session_and_opens_workspace(tmp_path) -> None:
    root, port = repo_root(), _free_port()
    log_path = tmp_path / "api-e2e.log"
    env = os.environ.copy()
    runtime_dir = tmp_path / "runtime"
    pythonpath = [str(root), env.get("PYTHONPATH", "")]
    env.update(
        {
            "APP_PROFILE": "api",
            "APP_ENV": "dev",
            "ENV": "dev",
            "API_HOST": "127.0.0.1",
            "API_PORT": str(port),
            "APP_RUNTIME_DATA_DIR": str(runtime_dir),
            "BUSINESAIOS_DATA_DIR": str(runtime_dir),
            "BUSINESAIOS_HEADLESS_ROOT": str(runtime_dir / "headless-fixture"),
            "DATA_DIR": str(tmp_path / "data"),
            "BUSINESAIOS_API_KEY_STORE_PATH": str(tmp_path / "api_keys.json"),
            "BUSINESAIOS_TENANT_REGISTRY_PATH": str(tmp_path / "tenant_registry.json"),
            "API_CONTROL_PLANE_API_KEY_PEPPER": "canonical-api-e2e-pepper",
            "FORWARDED_ALLOW_IPS": "203.0.113.254",
            "BUSINESAIOS_TRUST_PROXY_HEADERS": "1",
            "BUSINESAIOS_TRUSTED_PROXY_IPS": "127.0.0.1/32",
            "PYTHONPATH": os.pathsep.join(value for value in pythonpath if value),
        }
    )

    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-u", "-c", "import faulthandler, runpy, sys; faulthandler.dump_traceback_later(30); runpy.run_path(sys.argv[1], run_name='__main__')", str(root / "scripts" / "server" / "run_profile.py")],
            cwd=tmp_path,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            _wait_until_healthy(port, process, log_path)
            status, insecure_marketplace = _request(port, "/public-site/integrations")
            assert status == 403, insecure_marketplace
            assert insecure_marketplace["detail"] == "compliance_failed"

            secure_headers = {"X-Forwarded-Proto": "https"}
            status, marketplace = _request(port, "/public-site/integrations", headers=secure_headers)
            assert status == 200, marketplace
            assert marketplace["ok"] is True
            assert marketplace["policy"]["write_actions_enabled"] is False
            selectable = next((item for item in marketplace["items"] if item.get("selectable") is True), None)
            assert selectable is not None, "public marketplace has no customer-selectable read-only provider"
            provider_key = selectable["provider_key"]

            status, anonymous_workspace = _request(port, "/business-workspace/providers", headers=secure_headers)
            assert status == 401, anonymous_workspace
            assert anonymous_workspace["detail"] == "missing_authentication"
            status, anonymous_discovery = _request(port, "/business-workspace/discovery", headers=secure_headers)
            assert status == 401, anonymous_discovery
            assert anonymous_discovery["detail"] == "missing_authentication"
            status, anonymous_businesses = _request(port, "/public-site/owner/businesses", headers=secure_headers)
            assert status == 401, anonymous_businesses
            assert anonymous_businesses["detail"] == "owner_account_session_required"

            browser_cookies: dict[str, str] = {}
            status, cta = _request(
                port,
                "/public-site/cta/start",
                method="POST",
                headers=secure_headers,
                cookies=browser_cookies,
                payload={
                    "business_name": "Canonical API E2E Business",
                    "industry": "services",
                    "city": "Amsterdam",
                    "goal": "growth",
                    "selected_providers": [provider_key],
                    "autonomy_mode": "advisor",
                },
            )
            assert status == 200, cta
            owner = cta.get("owner_session") or {}
            assert cta["ok"] is True
            assert cta["write_actions_enabled"] is False
            assert cta["approval_required_before_execution"] is True
            assert owner.get("storage") == "session_only"
            assert owner.get("tenant_id") == cta["tenant_id"]
            assert owner.get("business_id") == cta["business_id"]
            assert isinstance(owner.get("api_key"), str) and "." in owner["api_key"]
            assert cta["selected_providers"] == [provider_key]
            assert set(browser_cookies) >= {"businessaios_owner_account", "businessaios_owner_resume"}
            assert [item["business_id"] for item in cta["owner_businesses"]] == [cta["business_id"]]
            status, account_token_workspace = _request(
                port,
                "/business-workspace/providers",
                headers={**secure_headers, "X-API-Key": browser_cookies["businessaios_owner_account"]},
            )
            assert status == 403, account_token_workspace
            assert account_token_workspace["detail"] in {"ttl_exceeds_policy", "owner_business_scope_required"}

            status, second_cta = _request(
                port,
                "/public-site/cta/start",
                method="POST",
                headers=secure_headers,
                cookies=browser_cookies,
                payload={
                    "business_name": "Canonical Second Business",
                    "industry": "commerce",
                    "city": "Tallinn",
                    "goal": "sales",
                    "selected_providers": [provider_key],
                    "autonomy_mode": "advisor",
                },
            )
            assert status == 200, second_cta
            assert second_cta["tenant_id"] != cta["tenant_id"]
            assert second_cta["business_id"] != cta["business_id"]
            assert second_cta["user_id"] == cta["user_id"]
            assert {item["business_id"] for item in second_cta["owner_businesses"]} == {cta["business_id"], second_cta["business_id"]}

            status, business_list = _request(port, "/public-site/owner/businesses", headers=secure_headers, cookies=browser_cookies)
            assert status == 200, business_list
            assert {item["business_id"] for item in business_list["businesses"]} == {cta["business_id"], second_cta["business_id"]}

            status, switched_back = _request(port, f"/public-site/cta/{cta['intake_id']}", headers=secure_headers, cookies=browser_cookies)
            assert status == 200, switched_back
            switched_owner = switched_back.get("owner_session") or {}
            assert switched_owner.get("tenant_id") == cta["tenant_id"]
            assert switched_owner.get("business_id") == cta["business_id"]
            assert isinstance(switched_owner.get("api_key"), str) and "." in switched_owner["api_key"]
            assert {item["business_id"] for item in switched_back["owner_businesses"]} == {cta["business_id"], second_cta["business_id"]}

            status, status_payload = _request(port, f"/public-site/cta/{cta['intake_id']}", headers=secure_headers)
            assert status == 200, status_payload
            assert status_payload["found"] is True
            assert status_payload["tenant_id"] == cta["tenant_id"]
            assert status_payload["business_id"] == cta["business_id"]
            assert status_payload["selected_providers"] == [provider_key]

            status, stale_workspace = _request(
                port,
                "/business-workspace/providers",
                headers={**secure_headers, "X-API-Key": owner["api_key"]},
            )
            assert status == 401, stale_workspace
            assert stale_workspace["detail"] == "inactive_api_key"

            status, workspace = _request(
                port,
                "/business-workspace/providers",
                headers={**secure_headers, "X-API-Key": switched_owner["api_key"]},
            )
            assert status == 200, workspace
            assert workspace["scope_source"] == "authenticated_owner_session"
            assert workspace["capabilities_schema_version"] == 4
            assert all(item["schema_version"] == 4 for item in workspace["capabilities"])
            assert workspace["write_actions_enabled"] is False
            chosen = next((item for item in workspace["providers"] if item["provider_key"] == provider_key), None)
            assert chosen is not None
            assert chosen["customer_selectable"] is True
            assert chosen["read_supported"] is True
            assert chosen["write_actions_enabled"] is False

            owner_headers = {**secure_headers, "X-API-Key": switched_owner["api_key"]}
            status, initial_settings = _request(
                port, "/business-workspace/settings", headers=owner_headers,
            )
            assert status == 200, initial_settings
            assert initial_settings["business_name"] == "Canonical API E2E Business"
            assert initial_settings["revision"] == 0
            settings_body = {
                "business_name": "Renamed canonical business",
                "activity_description": "Customer services",
                "timezone_name": "Europe/Moscow",
                "expected_revision": 0,
            }
            save_headers = {**owner_headers, "X-Idempotency-Key": "owner-settings-one"}
            status, saved_settings = _request(
                port, "/business-workspace/settings", method="POST",
                headers=save_headers, payload=settings_body,
            )
            assert status == 200, saved_settings
            assert saved_settings["revision"] == 1
            assert saved_settings["activity_description"] == "Customer services"
            status, replay_settings = _request(
                port, "/business-workspace/settings", method="POST",
                headers=save_headers, payload=settings_body,
            )
            assert status == 200 and replay_settings == saved_settings
            status, stale_settings = _request(
                port, "/business-workspace/settings", method="POST",
                headers={**owner_headers, "X-Idempotency-Key": "other-settings-write"},
                payload=settings_body,
            )
            assert status == 409 and stale_settings["detail"] == "business_settings_stale_revision"
            status, refreshed_settings = _request(port, "/business-workspace/settings", headers=owner_headers)
            assert status == 200 and refreshed_settings["business_name"] == "Renamed canonical business"
            status, owner_switch_visible = _request(
                port, "/public-site/owner/businesses", headers=secure_headers, cookies=browser_cookies,
            )
            assert status == 200
            assert next(x for x in owner_switch_visible["businesses"] if x["business_id"] == cta["business_id"])["name"] == "Renamed canonical business"

            status, discovery = _request(
                port,
                "/business-workspace/discovery",
                headers=owner_headers,
            )
            assert status == 200, discovery
            assert discovery["tenant_id"] == cta["tenant_id"]
            assert discovery["business_id"] == cta["business_id"]
            assert discovery["schema_version"] == "business_discovery_workspace@v1"
            assert discovery["progress"]["total_fields"] == len(discovery["fields"])

            discovery_assertion = {
                "field_key": "identity.display_name",
                "value": "Canonical API E2E Business",
                "observed_at_ms": int(time.time() * 1000),
                "correlation_id": "api-e2e-discovery-1",
            }
            discovery_headers = {
                **owner_headers,
                "X-Idempotency-Key": "api-e2e-discovery-display-name-1",
            }
            status, discovery_updated = _request(
                port,
                "/business-workspace/discovery/assertions",
                method="POST",
                headers=discovery_headers,
                payload=discovery_assertion,
            )
            assert status == 200, discovery_updated
            asserted = next(
                item
                for item in discovery_updated["fields"]
                if item["key"] == "identity.display_name"
            )
            assert asserted["value"] == "Canonical API E2E Business"
            assert asserted["owner_asserted"] is True
            assert asserted["covered"] is True
            assert discovery_updated["assertion"]["replayed"] is False
            first_discovery_fact_id = discovery_updated["assertion"]["fact_id"]

            status, discovery_replayed = _request(
                port,
                "/business-workspace/discovery/assertions",
                method="POST",
                headers=discovery_headers,
                payload=discovery_assertion,
            )
            assert status == 200, discovery_replayed
            assert discovery_replayed["assertion"]["replayed"] is True
            assert discovery_replayed["assertion"]["fact_id"] == first_discovery_fact_id

            status, discovery_conflict = _request(
                port,
                "/business-workspace/discovery/assertions",
                method="POST",
                headers=discovery_headers,
                payload={**discovery_assertion, "value": "Forged Replay Business"},
            )
            assert status == 422, discovery_conflict
            assert "different assertion" in discovery_conflict["detail"]

            status, approvals = _request(
                port,
                "/control-plane/approvals/open",
                headers={**secure_headers, "X-API-Key": switched_owner["api_key"]},
            )
            assert status == 200, approvals
            assert approvals["tenant_id"] == cta["tenant_id"]
            assert approvals["records"] == []

            status, customers = _request(
                port,
                "/business-workspace/customers",
                headers={**secure_headers, "X-API-Key": switched_owner["api_key"]},
            )
            assert status == 200, customers
            assert customers["tenant_id"] == cta["tenant_id"]
            assert customers["business_id"] == cta["business_id"]
            assert customers["customers"] == []
            assert customers["count"] == 0

            status, invalid_window = _request(port, f"/analytics/dashboard/{cta['tenant_id']}?window_days=0", headers=owner_headers)
            assert status == 422, invalid_window
            status, oversized_window = _request(port, f"/analytics/dashboard/{cta['tenant_id']}?window_days=3651", headers=owner_headers)
            assert status == 422, oversized_window
            status, analytics = _request(port, f"/analytics/dashboard/{cta['tenant_id']}?window_days=30", headers=owner_headers)
            assert status == 200, analytics
            assert analytics["payload"]["dashboard"]["tenant_id"] == cta["tenant_id"]
            memory_scope = {"tenant_id": cta["tenant_id"], "business_id": cta["business_id"]}
            status, memory = _request(port, "/business-memory/summary", method="POST", headers=owner_headers, payload=memory_scope)
            assert status == 200, memory
            assert memory["business_id"] == cta["business_id"]
            assert "recent_runs" not in memory
            status, bundled = _request(port, "/business-memory/summary", method="POST", headers=owner_headers, payload={**memory_scope, "recent_runs_limit": 5})
            assert status == 200 and bundled["tenant_id"] == cta["tenant_id"] and bundled["business_id"] == cta["business_id"], bundled
            assert bundled["recent_runs"] == [] and bundled["total_runs"] == memory["total_runs"]
            from application.memory.business_operating_memory import FileBusinessOperatingMemoryStore

            memory_store = FileBusinessOperatingMemoryStore(root_dir=runtime_dir / "headless-fixture" / "business_operating_memory")
            memory_store.remember_execution(
                tenant_id=cta["tenant_id"], business_id="foreign-business", run_id="foreign-private-memory",
                goal="Synthetic private foreign business record", completed=True, stop_reason="goal_reached",
                final_feedback={}, step_count=1, profile={}, constraints={}, signals=[], meta={},
                channel="headless", region="eu", product_name="BusinesAIOS",
            )
            for other_scope in ({**memory_scope, "tenant_id": "foreign-tenant"}, {**memory_scope, "business_id": "foreign-business"}):
                status, denied = _request(port, "/business-memory/summary", method="POST", headers=owner_headers, payload={**other_scope, "recent_runs_limit": 5})
                assert status == 403 and "recent_runs" not in denied, denied
            for route in ("/business-memory/get", "/business-memory/recent-runs", "/business-memory/failures",
                          "/business-memory/wins", "/governance/business-memory-summary"):
                status, denied = _request(port, route, method="POST", headers=owner_headers, payload={**memory_scope, "business_id": "foreign-business"})
                assert status == 403 and denied["detail"] == "api_business_memory_scope_violation", denied
            for invalid_limit in (0, 101):
                status, denied = _request(port, "/business-memory/summary", method="POST", headers=owner_headers, payload={**memory_scope, "recent_runs_limit": invalid_limit})
                assert status == 422 and "recent_runs" not in denied, denied
            status, recent = _request(port, "/business-memory/recent-runs", method="POST", headers=owner_headers, payload={**memory_scope, "limit": 5})
            assert status == 200, recent
            assert isinstance(recent["runs"], list)

            goal_payload = {"goal": "Increase repeat sales safely", "business_id": cta["business_id"], "tenant_id": cta["tenant_id"], "max_steps": 1, "profile": {"industry": "services"}, "meta": {"source": "owner_workspace"}}
            status, goal_without_key = _request(port, "/goals/execute", method="POST", headers=owner_headers, payload=goal_payload)
            assert status == 403, goal_without_key
            assert goal_without_key["detail"] == "api_replay_protection_required"
            status, goal_result = _request(port, "/goals/execute", method="POST", headers={**owner_headers, "X-Idempotency-Key": "owner-e2e-goal-1"}, payload=goal_payload)
            assert status == 200, goal_result
            assert goal_result["tenant_id"] == cta["tenant_id"]
            assert goal_result["business_id"] == cta["business_id"]
            assert goal_result["goal"] == goal_payload["goal"]
            assert len(goal_result["steps"]) <= 1
            status, memory_after_goal = _request(port, "/business-memory/summary", method="POST", headers=owner_headers, payload=memory_scope)
            assert status == 200, memory_after_goal
            assert memory_after_goal["total_runs"] >= memory["total_runs"] + 1
            status, after_with_runs = _request(port, "/business-memory/summary", method="POST", headers=owner_headers, payload={**memory_scope, "recent_runs_limit": 1})
            assert status == 200 and after_with_runs["total_runs"] == memory_after_goal["total_runs"], after_with_runs
            status, old_recent = _request(port, "/business-memory/recent-runs", method="POST", headers=owner_headers, payload={**memory_scope, "limit": 1})
            assert status == 200 and after_with_runs["recent_runs"] == old_recent["runs"], old_recent
            assert len(after_with_runs["recent_runs"]) == 1 and after_with_runs["recent_runs"][0]["goal"] == goal_payload["goal"]
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)

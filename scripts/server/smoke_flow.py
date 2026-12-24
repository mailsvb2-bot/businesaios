from __future__ import annotations

import json
import os
import re
import sys
import tarfile
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit

from scripts.ci.http_probe_io import fetch_json
from scripts.ci.subprocess_io import subprocess

CANON_SERVER_SMOKE_FLOW = True


def _required_env(name: str, forbidden: str) -> str:
    value = os.getenv(name, "").strip()
    if not value or value == forbidden:
        raise RuntimeError(f"unsafe or missing production setting: {name}")
    return value


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def build_smoke_identity() -> dict[str, str]:
    run_id = uuid.uuid4().hex
    return {"run_id": run_id, "idempotency_key": f"post-deploy-{run_id}", "action_id": f"post-deploy-action-{run_id}"}


def run_public_read_checks() -> str:
    key = _required_env("CONTROL_PLANE_API_KEY", "development-control-plane-key")
    tenant = _required_env("SMOKE_TENANT_ID", "default-business")
    base = os.environ["SMOKE_BASE_URL"].rstrip("/")
    parsed = urlsplit(base)
    _require(parsed.scheme == "https" and bool(parsed.hostname) and not any(
        (parsed.username, parsed.password, parsed.query, parsed.fragment, parsed.path)), "unsafe production smoke origin")

    def get(path: str) -> dict:
        status, body = fetch_json(f"{base}{path}", method="GET", headers={"x-api-key": key, "x-tenant-id": tenant},
                                  payload=None, timeout=10, follow_redirects=False)
        _require(status == 200 and isinstance(body, dict), f"public read check failed: {path} HTTP {status}")
        return body

    _require(get("/health").get("status") == "ok", "public health not ok")
    _require(get("/readyz").get("status") == "ready", "public readiness not ready")
    _require(get(f"/control-plane/admin/tenant-policy/{quote(tenant, safe='')}").get("tenant_id") == tenant,
             "public tenant policy scope mismatch")
    audit = get("/control-plane/audit/actions?limit=0")
    _require(audit.get("kind") == "action_audit" and audit.get("records") == [], "public audit read contract mismatch")
    return tenant


def _isolated_environment(root: Path, tree: Path) -> dict[str, str]:
    # No production tokens, DSN, config paths, HOME, PYTHONPATH or ambient .env.
    return {"PATH": os.defpath, "HOME": str(root), "TMPDIR": str(root),
            "PYTHONPATH": str(tree), "PYTHONDONTWRITEBYTECODE": "1", "PYTHON_DOTENV_DISABLED": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "DD_TRACE_ENABLED": "0", "DD_TRACE_STARTUP_LOGS": "0",
            "APP_ENV": "dev", "ENV": "dev", "APP_PROFILE": "api", "RUN_MODE": "demo", "STORAGE_BACKEND": "sqlite",
            "DATA_DIR": str(root), "BUSINESAIOS_DATA_DIR": str(root), "BUSINESAIOS_HOME": str(root / "home"), "RUNTIME_DIR": str(root / "runtime"),
            "TENANT_ID": "release-proof-parent", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(root / "master.key"),
            "API_CONTROL_PLANE_API_KEY_PEPPER": "isolated-release-proof",
            "BUSINESAIOS_API_KEY_STORE_PATH": str(root / "keys.json"),
            "BUSINESAIOS_TENANT_REGISTRY_PATH": str(root / "tenants.json"),
            "BUSINESAIOS_API_IDEMPOTENCY_PATH": str(root / "idempotency.db")}


def _isolated_journey(ids: dict[str, str]) -> None:
    """The actual default API boot surface, with one signed safe local effect."""
    root = Path.cwd().parent
    expected = _isolated_environment(root, root / "source")
    _require(root.parent == Path("/tmp") and root.name.startswith("bai-release-proof-")
             and root.stat().st_mode & 0o777 == 0o700 and Path.cwd() == root / "source"
             and all(os.environ.get(key) == value for key, value in expected.items())
             and not (set(os.environ) - set(expected) - {"LC_CTYPE"}),
             "isolated smoke must run only from the private sanitized archive")
    from fastapi.testclient import TestClient

    from bootstrap.system_boot_surface import build_system_boot_surface
    from core.users.read_model import user_settings
    from entrypoints.api.api_key_policy import PersistentApiKeyStore
    from governance.rbac_contract import RoleId
    from tenancy.tenant_contract import TenantPlan, TenantRecord, TenantStatus
    from tenancy.tenant_registry import PersistentTenantRegistry

    tenant = "isolated-release-proof"
    actor = ids["run_id"]
    PersistentTenantRegistry().register(TenantRecord(tenant_id=tenant, display_name="Isolated candidate",
        plan=TenantPlan.ENTERPRISE, status=TenantStatus.ACTIVE))
    _, token = PersistentApiKeyStore(pepper="isolated-release-proof").issue(
        tenant_id=tenant, subject=actor, actor_id=actor, roles=(RoleId.SYSTEM, RoleId.OWNER))
    surface = build_system_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    headers = {"x-api-key": token, "x-tenant-id": tenant, "x-action-id": ids["action_id"],
               "x-idempotency-key": ids["idempotency_key"]}
    body = {"action_type": "set_user_setting@v1", "payload": {"user_id": actor, "key": "timezone", "value": "Europe/Moscow"}}
    with TestClient(surface.http_app, base_url="https://testserver") as client:
        _require(client.get("/readyz").json().get("status") == "ready", "isolated candidate not ready")
        _require(user_settings(store, tenant_id=tenant, user_id=actor) == {}, "isolated candidate state not fresh")
        response = client.post("/actions/execute", json=body, headers=headers)
        result = response.json()
        _require(response.status_code == 200 and result.get("status") == "verified",
                 f"isolated candidate effect not verified: HTTP {response.status_code} {result.get('reason')}")
        verification = result.get("details", {}).get("verification", {})
        _require(verification.get("verified") is True, "isolated candidate receipt not verified")
        _require(client.post("/actions/execute", json=body, headers=headers).json() == result,
                 "isolated candidate replay mismatch")
        _require(user_settings(store, tenant_id=tenant, user_id=actor) == {"timezone": "Europe/Moscow"},
                 "isolated candidate readback mismatch")
        _require(len(list(store.iter_events(tenant_id=tenant, start_ms=0, event_type="user_setting_set"))) == 1,
                 "isolated candidate effect duplicated")
        audit = client.get("/control-plane/audit/actions", headers=headers)
        _require(audit.status_code == 200 and any(row.get("action_id") == ids["action_id"] for row in
                 audit.json().get("records", [])), "isolated candidate audit correlation failed")
    print(json.dumps({"isolated_candidate": "verified", **ids}, sort_keys=True))


def run_isolated_candidate(expected_sha: str, checkout: Path, ids: dict[str, str]) -> None:
    _require(bool(re.fullmatch(r"[0-9a-f]{40}", expected_sha)), "invalid candidate SHA")
    git = ["git", "-C", str(checkout)]
    git_env = {"PATH": os.defpath, "HOME": "/root"}
    head = subprocess.check_output(git + ["rev-parse", "HEAD"], env=git_env, text=True).strip()
    _require(head == expected_sha, "isolated candidate SHA mismatch")
    subprocess.run(git + ["diff", "--quiet", expected_sha, "--"], env=git_env, check=True, timeout=30)
    with tempfile.TemporaryDirectory(prefix="bai-release-proof-", dir="/tmp") as directory:
        root = Path(directory)
        tree = root / "source"
        tree.mkdir()
        # Git archive prevents ignored production .env, stores, configs and stale code from entering the probe.
        with tempfile.TemporaryFile() as archive:
            subprocess.run(git + ["archive", expected_sha], stdout=archive, env=git_env, check=True, timeout=60)
            archive.seek(0)
            with tarfile.open(fileobj=archive) as source:
                source.extractall(tree, filter="data")
        probe = subprocess.run([sys.executable, "-m", "scripts.server.smoke_flow", "--isolated", json.dumps(ids)],
                               cwd=tree, env=_isolated_environment(root, tree), capture_output=True, text=True, timeout=100)
        _require(probe.returncode == 0, "isolated candidate process failed: " + probe.stderr[-2000:] + probe.stdout[-2000:])
        _require(any(line == json.dumps({"isolated_candidate": "verified", **ids}, sort_keys=True)
                     for line in probe.stdout.splitlines()), "isolated candidate evidence missing")


def run_smoke_flow() -> dict[str, str]:
    tenant = run_public_read_checks()
    ids = build_smoke_identity()
    sha = os.environ["EXPECTED_SHA"]
    run_isolated_candidate(sha, Path(os.environ["BUSINESAIOS_DEPLOY_ROOT"]), ids)
    return {**ids, "tenant_id": tenant, "candidate_sha": sha, "candidate_mode": "isolated_sqlite", "public_mode": "read_only"}


def main() -> int:
    if sys.argv[1:2] == ["--isolated"]:
        _isolated_journey(json.loads(sys.argv[2]))
    else:
        print(json.dumps(run_smoke_flow(), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

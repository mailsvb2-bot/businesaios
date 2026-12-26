"""Synthetic role/organization seed for an isolated Playwright-generated CTA account.

Never invoked by application code. The browser first proves provisional CTA denial;
this fixture then models a separately verified owner in the disposable test store.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from application.organization.registry import OrganizationRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store
from tests.integration.api.test_phase18_webinar_participant_journey import owner_access


def main() -> None:
    runtime_path, intake, tenant, business, user = sys.argv[1:]
    root = Path(runtime_path).resolve()
    if not root.is_dir() or not root.name.startswith("businessaios-browser-e2e-"):
        raise RuntimeError("isolated_browser_runtime_required")
    if not re.fullmatch(r"cta-[0-9a-f]{16}", intake) or (tenant, business, user) != tuple(f"{kind}-{intake}" for kind in ("tenant", "business", "user")):
        raise RuntimeError("synthetic_cta_coordinates_required")
    os.environ["DATA_DIR"] = str(root / "data")
    os.environ["EVENTS_SQLITE_PATH"] = str(root / "data" / "runtime" / "events.db")
    if os.environ.get("BAIOS_E2E_STORAGE_BACKEND") == "postgres":
        dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("DATABASE_URL", "")
        # Deep release CI provisions its own pinned PostgreSQL service at the
        # Docker bridge gateway. Never accept arbitrary private or remote DSNs.
        address = urlparse(dsn)
        if os.environ.get("CI") != "1" or os.environ.get("GITHUB_ACTIONS") != "true" or (address.username, address.password, address.port, address.path) != ("postgres", "postgres", 5432, "/businesaios"):
            raise RuntimeError("isolated_ci_postgres_required")
        gateway = subprocess.check_output(["docker", "network", "inspect", "bridge", "--format", "{{(index .IPAM.Config 0).Gateway}}"], text=True, timeout=5).strip()
        if address.hostname not in {"localhost", "127.0.0.1", "postgres", gateway}:
            raise RuntimeError("isolated_ci_postgres_required")
    else:
        os.environ["STORAGE_BACKEND"] = "sqlite"
        if not (root / "data" / "runtime" / "events.db").is_file():
            raise RuntimeError("browser_event_store_missing")
    store, stack = build_canonical_ontology_event_store(None)
    with stack:
        OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore()).create(
            tenant_id=tenant, business_id=business, organization_id=business,
            name="Verified synthetic commercial owner", idempotency_key="browser-verified-" + intake,
        )
        owner_access(store, tenant, business, True, actor=user)


if __name__ == "__main__":
    main()

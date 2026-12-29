"""Opt-in local browser fixture: seed only an isolated SQLite E2E runtime.

No provider network requests; the actual canonical provider adapter receives
two synthetic public-search HTTP responses through the existing test fixture.
"""
import json
import os
import sys
from pathlib import Path


def main():
    root = Path(sys.argv[1]).resolve()
    assert root.name.startswith("businessaios-browser-e2e-") and root.is_dir()
    tenant, business, owner = sys.argv[2:5]
    provider_kind = sys.argv[5] if len(sys.argv) == 6 else "github"
    assert provider_kind in {"github", "ted"}
    assert all((tenant, business, owner))
    # Do not let a user-specific explicit database path, paid provider token
    # or live mode leak into the synthetic fixture.
    safe = {key: value for key, value in os.environ.items() if key in {"PATH", "LANG", "LC_ALL", "PYTHONPATH", "LD_LIBRARY_PATH"}}
    os.environ.clear()
    os.environ.update(safe, APP_ENV="dev", ENV="dev", STORAGE_BACKEND="sqlite", DATA_DIR=str(root/"data"),
                      BUSINESAIOS_DATA_DIR=str(root/"runtime"), TENANT_ID=tenant, RUN_MODE="demo")
    from test_market_funnel_strategy_proof import seed_market_journey

    from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store

    store, stack = build_canonical_ontology_event_store(None)
    try:
        _, selection, _, provider = seed_market_journey(root/"data", store, tenant, business, owner, provider_kind)
        assert len(provider.calls) == 2
        print(json.dumps(selection))
    finally:
        stack.close()


if __name__ == "__main__":
    main()

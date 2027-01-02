"""Isolated actual owner API learning advisory with synthetic experiments, TLS loopback only."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from core.experiments.builders.experiment_plan_builder import ExperimentPlanBuilder
from core.experiments.enums import MetricDirection, VariantRole
from runtime.experiments.wiring import build_experiments_service
from tests.api.test_owner_cost_statement_journey import build_cost_proof_fixture


def main():
    runtime = Path(sys.argv[1]).resolve()
    bundle = runtime / "bundle.js"
    backend = os.environ.get("STORAGE_BACKEND")
    if backend == "postgres":
        dsn = urlparse(os.environ.get("POSTGRES_DSN", ""))
        if (dsn.hostname, dsn.username, dsn.path) != ("127.0.0.1", "bai_stage37", "/bai_stage37_proof"):
            raise RuntimeError("isolated_loopback_postgres_required")
    if (not runtime.name.startswith("businessaios-owner-cost-proof-") or not bundle.is_file()
            or Path(os.environ.get("DATA_DIR", "")).resolve() != runtime / "data"
            or backend not in {"sqlite", "postgres"}):
        raise RuntimeError("isolated_loopback_learning_fixture_required")
    fixture = build_cost_proof_fixture()
    app = fixture.surface.http_app
    store = fixture.surface.dependency_container.canonical_business_event_store()
    service = build_experiments_service(event_store=store, **fixture.scope)
    for name, conversions in (("positive",600),("hold",200),("zero",300),("draft",None)):
        plan = ExperimentPlanBuilder().build(
            name="Synthetic " + name, hypothesis="Synthetic conversion experiment", subject_key="lead",
            audience_key=name, owner="owner", experiment_id="exp-fixture-" + name,
            variant_definitions=[("control",VariantRole.CONTROL,.5),("treatment",VariantRole.TREATMENT,.5)],
            metric_definitions=[("conversion_rate",MetricDirection.INCREASE,.01,False)],
            minimum_sample_size=100, overlap_keys=[name], metadata={"policy_id":"growth@v1"},
        )
        service.register_experiment(plan, activate=conversions is not None)
        if conversions is not None:
            service.evaluate_from_snapshots(experiment_id=plan.experiment_id, primary_metric_key="conversion_rate",
                                            control_exposures=2000, control_conversions=0 if name=="zero" else 200,
                                            treatment_exposures=2000, treatment_conversions=conversions)

    @app.get("/")
    def page():
        return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')

    @app.get("/bundle.js")
    def javascript(): return FileResponse(bundle,media_type="application/javascript")

    @app.get("/styles.css")
    def stylesheet(): return FileResponse(runtime/"styles.css",media_type="text/css")

    @app.get("/__fixture__/scope")
    def scope():
        return {"owner": {**fixture.scope,"key":fixture.headers["x-api-key"]},
                "other":{"tenant_id":fixture.scope["tenant_id"],"business_id":"foreign","key":fixture.foreign["x-api-key"]}}

    @app.get("/__fixture__/counts")
    def counts():
        return {"calls":fixture.calls,"expenses":len(fixture.registry.list_for_business(**fixture.scope)),
                "event_count":len(tuple(store.iter_events(tenant_id=fixture.scope["tenant_id"])))}

    uvicorn.run(app,host="127.0.0.1",port=int(sys.argv[2]),log_level="warning",ssl_certfile=str(runtime/"cert.pem"),ssl_keyfile=str(runtime/"key.pem"))


if __name__ == "__main__":
    main()

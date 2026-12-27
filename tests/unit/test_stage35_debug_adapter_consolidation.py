"""Both live HTTP adapter stacks preserve the existing paths, defaults and status."""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Flask

from interfaces.web.debug.messaging_policy_alerts.fastapi_adapter import register_fastapi_routes as alert_fast
from interfaces.web.debug.messaging_policy_alerts.flask_adapter import register_flask_routes as alert_flask
from interfaces.web.debug.messaging_policy_dashboard.fastapi_adapter import register_fastapi_routes as dash_fast
from interfaces.web.debug.messaging_policy_dashboard.flask_adapter import register_flask_routes as dash_flask
from interfaces.web.debug.messaging_policy_observability_nav.fastapi_adapter import register_fastapi_routes as nav_fast
from interfaces.web.debug.messaging_policy_observability_nav.flask_adapter import register_flask_routes as nav_flask
from interfaces.web.debug.messaging_policy_snapshot.flask_adapter import register_flask_routes as snap_flask
from interfaces.web.debug.messaging_policy_trace_search.fastapi_adapter import register_fastapi_routes as trace_fast
from interfaces.web.debug.messaging_policy_trace_search.flask_adapter import register_flask_routes as trace_flask


def test_consolidated_window_adapters_preserve_actual_http_contract():
    bundle=SimpleNamespace(json=lambda **kw:SimpleNamespace(body=kw,status_code=202),html=lambda **kw:SimpleNamespace(body=str(kw),status_code=203,content_type="text/html"))
    flask,fast=Flask(__name__),FastAPI()
    for register in (alert_flask,dash_flask,nav_flask,snap_flask,trace_flask):register(app=flask,bundle=bundle)
    for register in (alert_fast,dash_fast,trace_fast,nav_fast):register(app=fast,bundle=bundle)
    with flask.test_client() as fc, TestClient(fast) as ac:
        for slug,limit in (("alerts",500),("dashboard",500),("traces",50)):
            path="/api/debug/messaging-policy-"+slug
            assert fc.get(path).status_code==202 and fc.get(path).json==dict(tenant_id="default",user_id="",date_from="",date_to="",limit=str(limit))
            assert ac.get(path).json()==dict(tenant_id="default",user_id="",date_from="",date_to="",limit=limit)
            query="?tenant_id=t&user_id=u&date_from=2025-01-01&date_to=2025-02-01&limit=18"
            assert fc.get(path+query).json==dict(tenant_id="t",user_id="u",date_from="2025-01-01",date_to="2025-02-01",limit="18")
            assert ac.get(path+query).json()==dict(tenant_id="t",user_id="u",date_from="2025-01-01",date_to="2025-02-01",limit=18)
            assert fc.get(path[4:]).status_code==ac.get(path[4:]).status_code==203
            assert "text/html" in fc.get(path[4:]).content_type and "text/html" in ac.get(path[4:]).headers["content-type"]
            assert "debug_messaging_policy_"+slug+"_json" in flask.view_functions
        assert fc.get("/api/debug/messaging-policy-snapshot?correlation_id=c").json==dict(tenant_id="default",user_id="",correlation_id="c")
        assert fc.get("/api/debug/messaging-policy-observability?tenant_id=t").json=={"tenant_id":"t"}
        path="/api/debug/messaging-policy-observability"
        assert fc.get(path).status_code==202 and fc.get(path).json==ac.get(path).json()=={"tenant_id":"default"}
        assert ac.get(path+"?tenant_id=t").status_code==200 and ac.get(path+"?tenant_id=t").json()=={"tenant_id":"t"}
        for path in ("/debug/messaging-policy-observability", "/debug/messaging-policy-snapshot"):
            assert fc.get(path).status_code==203 and "text/html" in fc.get(path).headers["content-type"]
        assert ac.get("/debug/messaging-policy-observability").status_code==203
        assert "text/html" in ac.get("/debug/messaging-policy-observability").headers["content-type"]
        for slug in ("snapshot","observability"):
            for kind in ("json","html"):
                assert "debug_messaging_policy_"+slug+"_"+kind in flask.view_functions

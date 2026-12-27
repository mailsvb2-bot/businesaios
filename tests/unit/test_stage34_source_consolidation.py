"""Consolidated compatibility owners preserve exact externally visible bytes and precedence."""
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from interfaces.web.common.http_response import HttpResponse
from observability import observability_store_paths as obs


@pytest.mark.parametrize("domain,title,app,key,filename", [
    ("alert_subscriptions","Alert Subscriptions","alert-subscriptions-app","__ALERT_SUBSCRIPTIONS__","alert_subscriptions"),
    ("messaging_preferences","Messaging Preferences","messaging-preferences-app","__MESSAGING_PREFS__","channel_preferences"),
])
def test_settings_markup_and_asset_responses_preserve_prior_exact_bytes(domain,title,app,key,filename):
    page=importlib.import_module(f"interfaces.web.settings.{domain}.html_page")
    controller=importlib.import_module(f"interfaces.web.settings.{domain}_integration.static_controller")
    expected=('<!doctype html><html lang="en"><head><meta charset="utf-8">'
              '<meta name="viewport" content="width=device-width, initial-scale=1">'
              f'<title>{title}</title><link rel="stylesheet" href="/style.css"></head><body>'
              f'<div id="{app}"></div><script>window.{key}={{"modelEndpoint":"/model","saveEndpoint":"/save"}};</script>'
              '<script src="/bundle.js"></script></body></html>')
    assert page.build_page(css_href="/style.css",js_src="/bundle.js",model_endpoint="/model",save_endpoint="/save")==expected
    root=Path(__file__).resolve().parents[2]
    static=controller.StaticController(root=root)
    for suffix,mime,method in (("css","text/css; charset=utf-8",static.get_css),("js","application/javascript; charset=utf-8",static.get_js)):
        body=(root/f"interfaces/web/settings/{domain}/static/{filename}.{suffix}").read_text(encoding="utf-8")
        assert method()==HttpResponse(status_code=200,content_type=mime,body=body)


PATHS=[("action_audit_path","action_audit_log_path","BUSINESAIOS_ACTION_AUDIT_LOG_PATH","action_audit_log.json"),
       ("decision_audit_path","decision_audit_log_path","BUSINESAIOS_DECISION_AUDIT_LOG_PATH","decision_audit_log.json"),
       ("execution_trace_path","execution_trace_store_path","BUSINESAIOS_EXECUTION_TRACE_STORE_PATH","execution_trace.jsonl"),
       ("decision_trace_path","decision_trace_store_path","BUSINESAIOS_DECISION_TRACE_STORE_PATH","decision_trace.jsonl"),
       ("runtime_effect_trace_path","runtime_effect_trace_store_path","BUSINESAIOS_RUNTIME_EFFECT_TRACE_STORE_PATH","runtime_effect_trace.jsonl"),
       ("incident_signal_path","incident_signal_store_path","BUSINESAIOS_INCIDENT_SIGNAL_STORE_PATH","incident_signals.json"),
       ("telemetry_event_store_path","telemetry_event_store_path","BUSINESAIOS_TELEMETRY_EVENT_STORE_PATH","telemetry_events.sqlite3"),
       ("observability_export_dir","observability_export_dir","BUSINESAIOS_OBSERVABILITY_EXPORT_DIR","exports")]


@pytest.mark.parametrize("name,attribute,env,filename",PATHS)
def test_observability_path_precedence_unchanged(monkeypatch,tmp_path,name,attribute,env,filename):
    monkeypatch.setenv("DATA_DIR",str(tmp_path/"data"));monkeypatch.delenv("BUSINESAIOS_OBSERVABILITY_DATA_DIR",raising=False)
    monkeypatch.delenv(env,raising=False)
    path=getattr(obs,name)
    assert path()==tmp_path/"data"/"observability"/filename
    monkeypatch.setenv("BUSINESAIOS_OBSERVABILITY_DATA_DIR","  "+str(tmp_path/"common")+"  ")
    assert path()==tmp_path/"common"/filename
    monkeypatch.setenv(env,"  "+str(tmp_path/"override")+"  ")
    assert path()==tmp_path/"override"
    assert path(config_surface=SimpleNamespace(**{attribute:tmp_path/"configured"}))==tmp_path/"configured"


def test_export_catalog_inherits_export_override_only_without_own_override(monkeypatch,tmp_path):
    monkeypatch.setenv("BUSINESAIOS_OBSERVABILITY_EXPORT_DIR",str(tmp_path/"exports"))
    monkeypatch.delenv("BUSINESAIOS_OBSERVABILITY_EXPORT_CATALOG_PATH",raising=False)
    assert obs.observability_export_catalog_path()==tmp_path/"exports"/"bundle_catalog.json"
    monkeypatch.setenv("BUSINESAIOS_OBSERVABILITY_EXPORT_CATALOG_PATH",str(tmp_path/"direct"))
    assert obs.observability_export_catalog_path()==tmp_path/"direct"
    assert obs.observability_export_catalog_path(config_surface=SimpleNamespace(observability_export_catalog_path=tmp_path/"configured"))==tmp_path/"configured"

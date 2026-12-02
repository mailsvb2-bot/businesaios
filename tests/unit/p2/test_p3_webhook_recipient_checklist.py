"""P3: owner checklist for webhook recipient IDs (fail-closed binding from bai-prs #565)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from application.business_autonomy.provider_catalog import provider_map
from runtime.business_autonomy.provider_webhook_runtime import WEBHOOK_RECIPIENT_SECRET_NAMES, webhook_recipient_checklist

ROOT = Path(__file__).resolve().parents[3]


def test_checklist_names_exactly_what_the_runtime_reads():
    source = (ROOT / "runtime/business_autonomy/provider_webhook_runtime.py").read_text(encoding="utf-8")
    read = set(re.findall(r"connector_id\}\.(\w+)['\"]", source)) | {"ig_user_id", "page_id"}  # instagram/messenger use a variable
    listed = {name for names in WEBHOOK_RECIPIENT_SECRET_NAMES.values() for name in names}
    assert listed <= read | {"ig_user_id", "page_id"}
    catalog = provider_map()
    for key, names in WEBHOOK_RECIPIENT_SECRET_NAMES.items():
        fields = {f.secret_name for f in catalog[key].secret_fields}
        assert set(names) <= fields, key  # every value has an input field in the provider form


def test_checklist_reports_missing_ids_without_echoing_values():
    rows = [{"provider_key": "vk_messaging", "connected": True, "bound_secret_fields": [],
             "secret_fields": [{"secret_name": "group_id", "field_key": "group_id", "label": "Group ID"}]},
            {"provider_key": "max_messaging", "connected": True, "bound_secret_fields": ["bot_id"],
             "secret_fields": [{"secret_name": "bot_id", "field_key": "bot_id", "label": "MAX Bot ID"}]},
            {"provider_key": "whatsapp_cloud", "connected": False}]
    out = {r["provider_key"]: r for r in webhook_recipient_checklist(rows)}
    assert set(out) == {"vk_messaging", "max_messaging"}
    assert out["vk_messaging"]["webhooks_accepted"] is False and out["max_messaging"]["webhooks_accepted"] is True
    assert "value" not in json.dumps(out)


def test_ui_mirror_matches_runtime():
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    block = app[app.index("const WEBHOOK_RECIPIENT_FIELDS = {"):]
    block = block[block.index("{"):block.index("};") + 1]
    as_json = re.sub(r"(\w+):", r'"\1":', block)
    assert {k: tuple(v) for k, v in json.loads(as_json).items()} == WEBHOOK_RECIPIENT_SECRET_NAMES
    assert "payload.webhook_recipient_checklist" in app and "Нужно для приёма входящих сообщений" in app

"""The bot process itself: chat by long polling or webhook, and web pages, on one port, one thread and one set of stores."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

SECRET = "s" * 40


@pytest.mark.parametrize("mode", ["longpoll", "webhook"])
def test_chat_and_pages_work_in_one_process(tmp_path, mode):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    keep = {k: v for k, v in os.environ.items() if k in {"PATH", "LANG", "LC_ALL", "TMPDIR", "LD_LIBRARY_PATH"}}
    env = {**keep, "APP_ENV": "dev", "ENV": "dev", "RUN_MODE": "telegram", "STORAGE_BACKEND": "sqlite", "DATA_DIR": str(tmp_path),
           "BUSINESAIOS_DATA_DIR": str(tmp_path), "BUSINESAIOS_HOME": str(tmp_path / "home"), "RUNTIME_DIR": str(tmp_path / "runtime"),
           "TENANT_ID": "tenant-a", "TELEGRAM_BOT_TOKEN": "100:test", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(tmp_path / "master.key"),
           "TELEGRAM_WEBHOOK_SECRET": SECRET, "PYTHONPATH": str(Path(__file__).resolve().parents[2]), "ADMIN_USER_IDS": "100", "HEALTH_HOST": "127.0.0.1",
           "TELEGRAM_HEALTH_PORT": str(port), "TELEGRAM_USE_WEBHOOK": "1" if mode == "webhook" else "0", "TELEGRAM_WEBHOOK_PATH": "/telegram/webhook",
           "PUBLIC_BASE_URL": "https://app.example.test", "BAI_PUBLIC_WEB_ENABLED": "1", "BAI_TELEGRAM_MINI_APP_ENABLED": "1"}
    code = f"from tests.integration.test_bot_process_web_entrance import _process; _process({mode!r}, {port})"
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=100)
    assert "BOT_PROCESS_SERVED_BOTH" in result.stdout, result.stdout[-3000:] + result.stderr[-3000:]


def _process(mode, port):
    import json
    import re
    import signal
    import threading
    import time
    import urllib.error
    import urllib.request
    from types import SimpleNamespace

    from runtime._internal.effects_clients.telegram_client import TelegramClient
    from runtime.entrypoints import telegram_longpoll as entry

    sent, waiting = [], []
    TelegramClient._http_post = lambda self, **kw: sent.append(str(kw)) or {"ok": True, "result": {"message_id": 7, "chat": {"id": 555}}}

    def telegram(method, url, payload=None, **_):
        if url.endswith("getUpdates"):
            time.sleep(0.05)
            return SimpleNamespace(json={"ok": True, "result": [waiting.pop(0)] if waiting else []})
        return SimpleNamespace(json={"ok": True, "result": {"id": 100, "is_bot": True, "username": "bot", "url": ""}})

    entry._http_json = telegram

    def http(method, path, body=None, headers=None):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, data=body, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=20) as answer:
                return answer.status, answer.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def visitor():
        try:
            deadline = time.time() + 40
            while time.time() < deadline:
                try:
                    if http("GET", "/health")[0] == 200:
                        break
                except OSError:
                    time.sleep(0.1)
            update = {"update_id": 5, "message": {"message_id": 1, "date": 1, "chat": {"id": 555, "type": "private"}, "from": {"id": 555}, "text": "/export_data"}}
            secret = {"Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": SECRET}
            if mode == "webhook":
                assert http("POST", "/telegram/webhook", json.dumps(update).encode(), {**secret, "X-Telegram-Bot-Api-Secret-Token": "x"})[0] == 401
                assert http("POST", "/telegram/webhook", json.dumps(update).encode(), secret)[0] == 200
            else:
                assert http("POST", "/telegram-webhook/", json.dumps(update).encode(), secret)[0] == 401  # not a second way in
                waiting.append(update)
            while time.time() < deadline and not sent:
                time.sleep(0.05)
            page = re.search(r"https://app\.example\.test(/clientplatform/my-data/[\w-]+)", "".join(sent))[1]
            assert http("GET", page)[0] == 200
            status, archive = http("POST", page)
            assert status == 200 and archive[:2] == b"PK" and http("GET", page)[0] == 410
            assert http("GET", "/clientplatform/cockpit")[0] == 200
            print("BOT_PROCESS_SERVED_BOTH", flush=True)
        finally:
            os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=visitor, daemon=True).start()
    from main import main

    main()

"""The application's real client through both servers as separate processes; only the image model is a stand-in."""

from __future__ import annotations

import base64
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

from core.growth.ads.creative.prompting import render_pack_idempotency_key
from runtime._internal.effects_clients.visual_gateway_client import read_stored_visual_image, visual_gateway_json
from runtime._internal.http_transport import build_http_transport

ROOT = Path(__file__).resolve().parents[2]
TOKEN, UPSTREAM = "application-token-0123456789", "provider-token-0123456789abc"


def _port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class _Model(BaseHTTPRequestHandler):
    seen: list[dict] = []

    def do_POST(self) -> None:
        self.seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        buffer = io.BytesIO()
        Image.effect_noise((640, 800), 60).convert("RGB").save(buffer, "PNG")
        body = json.dumps({"id": f"m{len(self.seen)}", "status": "succeeded", "model": "stand-in", "mime_type": "image/png",
                           "media_base64": base64.b64encode(buffer.getvalue()).decode()}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        return


def _wait(url: str, token: str, process: subprocess.Popen) -> None:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    for _ in range(150):
        assert process.poll() is None, "server stopped"
        try:
            with urllib.request.urlopen(request, timeout=2):
                return
        except OSError:
            time.sleep(0.2)
    raise AssertionError(f"not ready: {url}")


@pytest.fixture
def chain(tmp_path, monkeypatch):
    model = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    _Model.seen = []
    threading.Thread(target=model.serve_forever, daemon=True).start()
    provider_port, render_port = _port(), _port()
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT), "NO_PROXY": "127.0.0.1", "VISUAL_GATEWAY_UPSTREAM_TOKEN": UPSTREAM}
    provider_env = {**env, "VISUAL_GATEWAY_PORT": str(provider_port), "VISUAL_GATEWAY_DB": str(tmp_path / "jobs.sqlite3"),
                    "VISUAL_CREATIVE_OUTPUT_DIR": str(tmp_path / "out"), "VISUAL_CREATIVE_ENABLED": "1", "VISUAL_DEPLOYMENT_COUNTRY": "RU",
                    "VISUAL_SELFHOST_BASE_URL": f"http://127.0.0.1:{model.server_port}"}
    render_env = {**env, "PORT": str(render_port), "VISUAL_GATEWAY_TOKEN": TOKEN, "VISUAL_GATEWAY_STATE_DIR": str(tmp_path / "state"),
                  "VISUAL_GATEWAY_ASSET_DIR": str(tmp_path / "assets"), "VISUAL_GATEWAY_UPSTREAM_URL": f"http://127.0.0.1:{provider_port}"}
    with (tmp_path / "servers.log").open("wb") as log:
        servers = [subprocess.Popen([sys.executable, "-m", module], cwd=tmp_path, env=server_env, stdout=log, stderr=log)
                   for module, server_env in (("gateways.visual_provider.run", provider_env), ("gateways.visual_render.server", render_env))]
        try:
            _wait(f"http://127.0.0.1:{provider_port}/v1/providers", UPSTREAM, servers[0])
            _wait(f"http://127.0.0.1:{render_port}/v1/capabilities", TOKEN, servers[1])
            monkeypatch.setenv("VISUAL_GATEWAY_URL", f"http://127.0.0.1:{render_port}")
            monkeypatch.setenv("VISUAL_GATEWAY_TOKEN", TOKEN)
            yield _Model.seen
        finally:
            for server in servers:
                server.terminate()
            for server in servers:
                server.wait(timeout=15)
            model.shutdown()


NETWORK = build_http_transport(allow_network=True)  # loopback only


def test_application_generates_reads_and_renders_through_both_servers(chain):
    request = {"kind": "image", "prompt": "Мастер меняет смеситель на кухне", "country_code": "RU", "preferred_provider": "", "aspect_ratio": "4:5",
               "duration_seconds": 5, "negative_prompt": "буквы", "reference_url": "", "brand_context": "", "wait_seconds": 5,
               "scope_id": "tenant-a", "idempotency_key": "baios:live-1"}
    job = visual_gateway_json("POST", "/v1/creative/generations", request, transport=NETWORK)
    assert job["status"] == "succeeded" and job["asset_ready"] is True and job["provider"] == "selfhosted"
    assert chain[0]["prompt"].startswith("Мастер меняет смеситель") and chain[0]["negative_prompt"] == "буквы"
    again = visual_gateway_json("POST", "/v1/creative/generations", request, transport=NETWORK)
    assert again["id"] == job["id"] and len(chain) == 1, "a repeated request must not start a second paid generation"
    data, mime = read_stored_visual_image(job["id"], "tenant-a", NETWORK)
    assert mime == "image/png" and len(data) > 1000
    with pytest.raises(RuntimeError, match="visual_gateway_http_4"):
        visual_gateway_json("GET", f"/v1/creative/generations/{job['id']}", {"scope_id": "tenant-b"}, transport=NETWORK)

    composition = {"headline": "Замена смесителя", "body": "Мастер приедет сегодня", "cta": "Записаться"}
    pack = visual_gateway_json("POST", "/v1/creative/render-packs", {
        "scope_id": "tenant-a", "source_job_id": job["id"], "formats": ["square", "story"], "composition": composition,
        "idempotency_key": render_pack_idempotency_key("baios:live-1", composition, ["square", "story"])}, timeout_s=60, transport=NETWORK)
    assert pack["status"] == "succeeded" and {(a["format_id"], a["width"], a["height"]) for a in pack["assets"]} == {
        ("square", 1080, 1080), ("story", 1080, 1920)}

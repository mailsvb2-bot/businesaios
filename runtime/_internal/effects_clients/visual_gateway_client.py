from __future__ import annotations

from typing import Any

from runtime._internal.effects_clients.http_client import _run_coroutine_sync
from runtime._internal.http_transport import HttpTransport, build_http_transport, url_with_params
from runtime.platform.config.env_flags import env_bool, env_str


def _gateway_config() -> tuple[str, dict[str, str]]:
    base_url = env_str("VISUAL_GATEWAY_URL", "").strip().rstrip("/")
    if not base_url:
        raise RuntimeError("visual_gateway_not_configured")
    token = env_str("VISUAL_GATEWAY_TOKEN", "").strip()
    if not token and not env_bool("VISUAL_GATEWAY_ALLOW_ANONYMOUS", False):
        raise RuntimeError("visual_gateway_token_not_configured")
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return base_url, headers


def visual_gateway_json(method: str, path: str, payload: dict[str, Any] | None, *, timeout_s: int = 30, transport: HttpTransport | None = None) -> dict[str, Any]:
    method = str(method or "GET").strip().upper()
    if method not in {"GET", "POST"}:
        raise ValueError(f"unsupported_visual_gateway_method:{method}")
    base_url, headers = _gateway_config()
    target = base_url + "/" + str(path or "").lstrip("/")
    active = transport or build_http_transport()
    timeout = max(3, min(int(timeout_s or 30), 300))

    async def _call():
        if method == "GET":
            return await active.get_json(url=target, headers=headers, params=dict(payload or {}), timeout_s=timeout)
        return await active.post_json(url=target, headers=headers, data=dict(payload or {}), timeout_s=timeout)

    response = _run_coroutine_sync(_call())
    status, body = int(getattr(response, "status", 0) or 0), getattr(response, "json", None)
    if not 200 <= status < 300 or not isinstance(body, dict):
        raise RuntimeError(f"visual_gateway_http_{status}")
    return dict(body)


def visual_image_bytes(job_id: str, tenant: str, transport: HttpTransport | None, render_preview=None, *, kind: str = "image") -> bytes:
    import hashlib
    import re

    if not tenant or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", job_id):
        raise ValueError("invalid_visual_job")
    base, headers = _gateway_config()
    path, digest = f"generations/{job_id}/content", None
    if render_preview is not None:
        from application.business_flows.ad_media import render_key
        project, fmt = render_preview
        sizes = {"square": (1080, 1080), "feed": (1080, 1350), "story": (1080, 1920), "landscape": (1200, 628)}
        if fmt not in sizes or project.kind != "image" or project.source_job_id != job_id:
            raise ValueError("invalid_ad_preview")
        pack = visual_gateway_json("POST", "/v1/creative/render-packs", {"scope_id": tenant, "source_job_id": job_id,
            "idempotency_key": render_key(project, (fmt,)), "formats": [fmt], "composition": project.composition()}, transport=transport)
        pid, assets = str(pack.get("id") or ""), pack.get("assets")
        if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", pid) or pack.get("scope_id") != tenant or pack.get("source_job_id") != job_id
                or pack.get("status") != "succeeded" or not isinstance(assets, list) or len(assets) != 1):
            raise ValueError("ad_preview_unconfirmed")
        a = assets[0]
        if (not isinstance(a, dict) or a.get("format_id") != fmt or a.get("kind") != "image" or a.get("asset_ready") is not True
                or (a.get("width"), a.get("height")) != sizes[fmt] or a.get("mime_type") not in {"image/png", "image/jpeg", "image/webp"}
                or not re.fullmatch("[0-9a-f]{64}", str(a.get("sha256") or ""))):
            raise ValueError("ad_preview_invalid_asset")
        path, digest = f"render-packs/{pid}/content/{fmt}", a["sha256"]
    url = url_with_params(url=f"{base}/v1/creative/{path}", params={"scope_id": tenant})
    headers["Accept"] = f"{kind}/*"
    data = (transport or build_http_transport()).get_bytes(url=url, headers=headers, limit=20_000_000 if kind == "video" else 10_000_000)
    if digest:
        from io import BytesIO

        from PIL import Image
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("ad_preview_checksum_mismatch")
        with Image.open(BytesIO(data)) as image:
            if image.size != sizes[fmt] or Image.MIME.get(image.format) != a["mime_type"]:
                raise ValueError("ad_preview_invalid_image")
    return data


def read_stored_visual_image(job_id: str, tenant: str, transport=None) -> tuple[bytes, str]:
    """Read an existing immutable image, not a generation/poll mutation."""
    import re

    from runtime._internal.effects_domains.visual_creative_gateway import (
        assert_visual_creative_binding,
        visual_creative_job_payload,
    )

    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", job_id):
        raise ValueError("invalid_visual_job")
    job = visual_creative_job_payload(visual_gateway_json(
        "GET", f"/v1/creative/generations/{job_id}", {"scope_id": tenant}, transport=transport))
    assert_visual_creative_binding(tenant_id=tenant, job=job, expected_kind="image", expected_job_id=job_id)
    mime = job["mime_type"]
    if job["status"] != "succeeded" or not job["asset_ready"] or mime not in {"image/png", "image/jpeg", "image/webp"}:
        raise ValueError("visual_asset_unavailable")
    data = visual_image_bytes(job_id, tenant, transport)
    matches = {"image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
               "image/jpeg": data.startswith(b"\xff\xd8\xff"),
               "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP"}
    if not matches[mime] or len(data) > 10_000_000:
        raise ValueError("visual_asset_invalid")
    return data, mime


__all__ = ["visual_gateway_json", "visual_image_bytes", "read_stored_visual_image"]

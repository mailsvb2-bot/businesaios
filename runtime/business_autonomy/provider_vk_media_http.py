from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from runtime.business_autonomy.provider_media import (
    ProviderMediaPreparationCoordinator,
    native_media_descriptor,
    provider_media_file_digest,
)
from runtime.business_autonomy.provider_response_parsers import json_mapping as _json_mapping
from runtime.handler_loader import import_internal_attr

CANON_PROVIDER_VK_MEDIA_HTTP = True


def _sync_request(**kwargs: Any):
    return import_internal_attr("runtime._internal.http_transport", "sync_request")(**kwargs)


def _sync_multipart_file(**kwargs: Any):
    return import_internal_attr("runtime._internal.http_transport", "sync_multipart_file")(**kwargs)


def _form(data: Mapping[str, Any]) -> bytes:
    return import_internal_attr("runtime._internal.http_transport", "form_urlencode")(dict(data))




def _vk_call(*, method: str, params: Mapping[str, Any], access_token: str, timeout_seconds: float, provider_base_url: str) -> dict[str, Any]:
    result = _sync_request(
        method="POST",
        url=f"{provider_base_url.rstrip('/')}/{method}",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=_form({**dict(params), "access_token": access_token, "v": "5.199"}),
        timeout_s=timeout_seconds,
    )
    payload = _json_mapping(result)
    if int(getattr(result, "status", 0) or 0) != 200 or payload.get("error"):
        raise ConnectionError(f"VK media preparation failed: {method}")
    return payload


def _attachment_from_save(payload: Mapping[str, Any], *, photo: bool) -> str:
    response = payload.get("response")
    candidates = response if isinstance(response, list) else [response]
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        doc = candidate if photo else candidate.get("doc") or candidate.get("audio_message") or candidate
        if not isinstance(doc, Mapping):
            continue
        owner_id, doc_id = doc.get("owner_id"), doc.get("id")
        if owner_id is None or doc_id is None:
            continue
        attachment = ("photo" if photo else "doc") + f"{int(owner_id)}_{int(doc_id)}"
        access_key = str(doc.get("access_key") or "").strip()
        return attachment + (f"_{access_key}" if access_key else "")
    raise ValueError("VK media save returned no attachment identity")


def prepare_vk_attachment(
    *, tenant_id: str, business_id: str, queue_job_id: str,
    peer_id: str,
    payload: Mapping[str, Any], access_token: str,
    media_preparation: ProviderMediaPreparationCoordinator,
    timeout_seconds: float, provider_base_url: str,
) -> str | None:
    descriptor = native_media_descriptor(payload, provider_key="vk_messaging")
    if descriptor is None:
        return None
    source, kind, source_digest = descriptor
    photo = kind == "image"
    upload_type = "audio_message" if Path(source).suffix.lower() in {".ogg", ".opus"} else "doc"
    base_url = str(provider_base_url or "").strip().rstrip("/")
    if not base_url.startswith("https://"):
        raise ValueError("VK provider base URL must use HTTPS")
    job_id = str(queue_job_id or "").strip()
    if not job_id:
        raise ValueError("VK media send requires durable queue job identity")
    source_digest = source_digest or provider_media_file_digest(source)
    media_type = "image:photo" if photo else f"audio:{upload_type}"
    scope = dict(tenant_id=tenant_id, business_id=business_id, provider_key="vk_messaging",
                 job_id=job_id, media_type=media_type, source_digest=source_digest)
    prepared = media_preparation.read(**scope)
    if prepared is not None:
        return prepared.remote_token

    actual_digest = provider_media_file_digest(source)
    if actual_digest != source_digest:
        raise ValueError("VK media source changed after approval/enqueue")
    upload_meta = _vk_call(
        method="photos.getMessagesUploadServer" if photo else "docs.getMessagesUploadServer",
        params={"peer_id": str(peer_id)} if photo else {"peer_id": str(peer_id), "type": upload_type},
        access_token=access_token,
        timeout_seconds=timeout_seconds,
        provider_base_url=base_url,
    )
    response = upload_meta.get("response")
    upload_url = str(response.get("upload_url") or "").strip() if isinstance(response, Mapping) else ""
    if not upload_url:
        raise ValueError("VK media upload URL missing")
    uploaded_result = _sync_multipart_file(
        url=upload_url,
        path=source,
        field_name="photo" if photo else "file",
        timeout_s=max(30.0, timeout_seconds),
    )
    uploaded = _json_mapping(uploaded_result)
    if int(getattr(uploaded_result, "status", 0) or 0) != 200:
        raise ConnectionError("VK media multipart upload failed")
    if photo:
        fields = {k: str(uploaded.get(k) or "").strip() for k in ("server", "hash", "photo")}
        if not all(fields.values()) or fields["photo"] == "[]":
            raise ValueError("VK photo upload incomplete")
    else:
        fields = {"file": str(uploaded.get("file") or "").strip(), "title": Path(source).stem[:128], "tags": "businessaios,audio"}
        if not fields["file"]:
            raise ValueError("VK media upload returned no file token")
    saved = _vk_call(
        method="photos.saveMessagesPhoto" if photo else "docs.save", params=fields,
        access_token=access_token,
        timeout_seconds=timeout_seconds,
        provider_base_url=base_url,
    )
    attachment = _attachment_from_save(saved, photo=photo)
    return media_preparation.store_prepared(**scope, remote_token=attachment).remote_token


prepare_vk_audio_attachment = prepare_vk_attachment
__all__ = ["CANON_PROVIDER_VK_MEDIA_HTTP", "prepare_vk_attachment", "prepare_vk_audio_attachment"]

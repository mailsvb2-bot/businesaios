"""Advertising media rules: one square picture for Direct, editable composition projects and the paid-generation budget.

Files are staged by ``runtime.ads.connector_wiring`` and uploaded only by the executor; nothing here calls a provider.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

IMAGE_INPUT_LIMIT = 20_000_000


class AssetError(ValueError):
    pass


IMAGE_OUTPUT_LIMIT = 10_000_000


def normalize_image(payload: bytes) -> bytes:
    """1080x1080 white-padded JPEG (q90), EXIF-oriented. Pillow is optional: not a repo dependency."""
    if not payload or len(payload) > IMAGE_INPUT_LIMIT:
        raise AssetError("image is too large")
    try:
        from io import BytesIO

        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:  # pragma: no cover - depends on optional install
        raise AssetError("image normalization unavailable (Pillow not installed)") from exc
    try:
        with Image.open(BytesIO(payload)) as src:
            src.verify()
        with Image.open(BytesIO(payload)) as again:
            img = ImageOps.contain(ImageOps.exif_transpose(again).convert("RGB"), (1080, 1080),
                                   method=Image.Resampling.LANCZOS)
            canvas = Image.new("RGB", (1080, 1080), "white")
            canvas.paste(img, ((1080 - img.width) // 2, (1080 - img.height) // 2))
            out = BytesIO()
            canvas.save(out, format="JPEG", quality=90, optimize=True)
            data = out.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise AssetError("image format is unsupported or damaged") from exc
    if not data or len(data) > IMAGE_OUTPUT_LIMIT:
        raise AssetError("image could not be normalized for advertising")
    return data


GOAL_FORMATS = ("square", "feed", "story", "landscape")


# --- editable advertising project (donor editable_advertising + EditableAdProjectRepository) ---
# Composition metadata only (never media bytes). Event-sourced from ``eap_*`` facts; the provider
# poll/render is an executor effect, the pure rules below decide what its result means.

_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
FONT_PRESETS = ("auto", "modern", "strict", "friendly", "premium", "editorial", "elegant", "bold_ad")
LAYOUTS = ("lower_card", "top_card")
EDITABLE_PUBLICATION_STATES = frozenset({"draft", "failed", "submitted"})
DEFAULT_BRAND = {"primary_color": "#172033", "accent_color": "#E9C46A", "text_color": "#FFFFFF"}
DEFAULT_FORMATS = ("square",)


class EditableAdError(RuntimeError):
    """Sanitized editable-ad orchestration failure."""


class EditableAdSourceExpired(EditableAdError):
    """The exact AI source completed earlier but its transient bytes are gone."""


@dataclass(frozen=True, slots=True)
class EditableAdProject:
    id: str
    member_id: str
    publication_job_id: str
    kind: str
    headline: str
    body: str
    cta: str
    layout: str
    font_preset: str
    brand_json: str
    source_job_id: str = ""
    status: str = "draft"  # draft | source_ready | source_expired | finished
    revision: int = 1
    created_at: str = ""
    updated_at: str = ""

    def brand(self) -> dict[str, str]:
        try:
            value = json.loads(self.brand_json)
        except json.JSONDecodeError as exc:
            raise ValueError("editable_ad_brand_invalid") from exc
        if not isinstance(value, dict) or set(value) != set(DEFAULT_BRAND):
            raise ValueError("editable_ad_brand_invalid")
        out = {k: str(value.get(k) or "").strip().upper() for k in DEFAULT_BRAND}
        if any(_COLOR.fullmatch(v) is None for v in out.values()):
            raise ValueError("editable_ad_brand_invalid")
        return out

    def composition(self) -> dict[str, object]:
        if self.kind not in {"image", "video"}:
            raise ValueError("editable_ad_kind_invalid")
        if self.layout not in LAYOUTS:
            raise ValueError("editable_ad_layout_invalid")
        if self.revision < 1:
            raise ValueError("editable_ad_revision_invalid")
        return {
            "headline": self.headline,
            "body": self.body,
            "cta": self.cta,
            "layout": self.layout,
            "typography": {"preset": font_preset(self.font_preset)},
            "brand": self.brand(),
        }


def font_preset(value: object) -> str:
    token = str(value or "auto").strip().lower()
    if token not in FONT_PRESETS:
        raise ValueError("editable_ad_font_preset_invalid")
    return token


def _text(value: object, limit: int, *, required: bool = False) -> str:
    token = " ".join(str(value or "").replace("\x00", " ").split()).strip()
    if required and not token:
        raise ValueError("editable_ad_value_required")
    if len(token) > limit or any(ord(c) < 32 for c in token):
        raise ValueError("editable_ad_value_invalid")
    return token


def _brand_json(brand: dict[str, str]) -> str:
    out = {k: str(brand.get(k) or d).strip().upper() for k, d in DEFAULT_BRAND.items()}
    if any(_COLOR.fullmatch(v) is None for v in out.values()):
        raise ValueError("editable_ad_brand_invalid")
    return json.dumps(out, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def eap_replay(facts: list[dict[str, Any]]) -> dict[str, EditableAdProject]:
    out: dict[str, EditableAdProject] = {}
    for f in facts:
        pid = str(f.get("id") or "")
        if f.get("step") == "eap_created":
            out.setdefault(
                pid, EditableAdProject(**{k: f[k] for k in EditableAdProject.__dataclass_fields__ if k in f})
            )
        elif f.get("step") == "eap_set" and pid in out:
            out[pid] = replace(out[pid], **dict(f["set"]), updated_at=f["at"])
    return out


def _iso(now_ms: int) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(int(now_ms) / 1000, UTC).isoformat(timespec="seconds")


def _set(pid: str, now_ms: int, **changes: Any) -> dict[str, Any]:
    return {"step": "eap_set", "id": pid, "at": _iso(now_ms), "set": changes}


def _editable(publication_status: str | None) -> None:
    if publication_status is None:
        raise ValueError("advertising publication draft was not found")
    if publication_status not in EDITABLE_PUBLICATION_STATES:
        raise ValueError("advertising publication can no longer be edited")


def get_project(projects: dict[str, EditableAdProject], member: str, project_id: str) -> EditableAdProject:
    """Donor get_editable_ad_project: another member's project is indistinguishable from a missing one."""
    value = projects.get(str(project_id or "").strip().lower())
    if value is None or value.member_id != member:
        raise LookupError("editable advertising project was not found")
    return value


def create_project(
    projects: dict[str, EditableAdProject], member: str, *,
    publication_job_id: str, publication_status: str | None, kind: str,
    headline: str, body: str, brand: dict[str, str], cta: str = "Записаться",
    layout: str = "lower_card", preset: str = "auto", now_ms: int,
) -> tuple[EditableAdProject, list[dict[str, Any]]]:
    _editable(publication_status)
    visual_kind = str(kind or "").strip().lower()
    if visual_kind not in {"image", "video"}:
        raise ValueError("editable_ad_kind_invalid")
    for p in projects.values():
        if (p.member_id, p.publication_job_id, p.kind) == (member, publication_job_id, visual_kind):
            return p, []
    lay = str(layout or "lower_card").strip().lower()
    if lay not in LAYOUTS:
        raise ValueError("editable_ad_layout_invalid")
    at = _iso(now_ms)
    seed = f"eap|{member}|{publication_job_id}|{visual_kind}"
    fact = {
        "step": "eap_created",
        "id": str(uuid.UUID(hashlib.sha256(seed.encode()).hexdigest()[:32])),
        "member_id": member,
        "publication_job_id": publication_job_id,
        "kind": visual_kind,
        "headline": _text(headline, 160, required=True),
        "body": _text(body, 500, required=True),
        "cta": _text(cta, 80),
        "layout": lay,
        "font_preset": font_preset(preset),
        "brand_json": _brand_json(brand),
        "created_at": at,
        "updated_at": at,
    }
    return eap_replay([fact])[fact["id"]], [fact]


def prepare_source(
    projects: dict[str, EditableAdProject], member: str, project_id: str, *, publication_status: str | None, now_ms: int
) -> tuple[EditableAdProject, list[dict[str, Any]]]:
    value = get_project(projects, member, project_id)
    _editable(publication_status)
    if value.status == "draft" and not value.source_job_id:
        return value, []
    if value.status != "source_expired":
        raise ValueError("editable_ad_source_rotation_not_allowed")
    ch = {"source_job_id": "", "status": "draft", "revision": value.revision + 1}
    return replace(value, **ch), [_set(value.id, now_ms, **ch)]


def advance_failed_source(
    projects: dict[str, EditableAdProject], member: str, project_id: str, *, now_ms: int
) -> tuple[EditableAdProject, list[dict[str, Any]]]:
    """Rotate only after a definitive failed provider job; ambiguous failures keep the same revision."""
    value = get_project(projects, member, project_id)
    if value.status != "draft" or value.source_job_id:
        return value, []
    ch = {"revision": value.revision + 1}
    return replace(value, **ch), [_set(value.id, now_ms, **ch)]


def bind_source(
    projects: dict[str, EditableAdProject], member: str, project_id: str,
    source_job_id: str,
    *, publication_status: str | None, now_ms: int,
) -> tuple[EditableAdProject, list[dict[str, Any]]]:
    value = get_project(projects, member, project_id)
    _editable(publication_status)
    job = _text(source_job_id, 128, required=True)
    if value.source_job_id:
        if value.source_job_id == job and value.status in {"source_ready", "finished"}:
            return value, []
        raise ValueError("editable_ad_source_rebind_forbidden")
    if value.status != "draft":
        raise ValueError("editable_ad_source_state_invalid")
    ch = {"source_job_id": job, "status": "source_ready"}
    return replace(value, **ch), [_set(value.id, now_ms, **ch)]


def update_composition(
    projects: dict[str, EditableAdProject], member: str, project_id: str,
    *, publication_status: str | None, now_ms: int,
    headline: str | None = None,
    body: str | None = None,
    cta: str | None = None,
    layout: str | None = None,
    preset: str | None = None,
) -> tuple[EditableAdProject, list[dict[str, Any]]]:
    value = get_project(projects, member, project_id)
    _editable(publication_status)
    lay = value.layout if layout is None else str(layout).strip().lower()
    if lay not in LAYOUTS:
        raise ValueError("editable_ad_layout_invalid")
    ch = {
        "headline": value.headline if headline is None else _text(headline, 160, required=True),
        "body": value.body if body is None else _text(body, 500, required=True),
        "cta": value.cta if cta is None else _text(cta, 80),
        "layout": lay,
        "font_preset": value.font_preset if preset is None else font_preset(preset),
        "status": "source_ready"
        if value.status in {"source_ready", "finished"} and value.source_job_id
        else value.status,
        "revision": value.revision + 1,
    }
    return replace(value, **ch), [_set(value.id, now_ms, **ch)]


def mark_expired(
    projects: dict[str, EditableAdProject], member: str, project_id: str, *, expected_source_job_id: str, now_ms: int
) -> tuple[EditableAdProject, list[dict[str, Any]]]:
    value = get_project(projects, member, project_id)
    expected = _text(expected_source_job_id, 128, required=True)
    if (
        value.source_job_id != expected
        or value.status == "source_expired"
        or value.status not in {"source_ready", "finished"}
    ):
        return value, []
    return replace(value, status="source_expired"), [_set(value.id, now_ms, status="source_expired")]


def finish_project(
    projects: dict[str, EditableAdProject], member: str, project_id: str, *, publication_status: str | None, now_ms: int
) -> tuple[EditableAdProject, list[dict[str, Any]]]:
    value = get_project(projects, member, project_id)
    _editable(publication_status)
    if value.status == "finished" and value.source_job_id:
        return value, []
    if value.status != "source_ready" or not value.source_job_id:
        raise ValueError("editable_ad_project_not_ready")
    return replace(value, status="finished"), [_set(value.id, now_ms, status="finished")]


def render_key(project: EditableAdProject, formats: tuple[str, ...]) -> str:
    payload = json.dumps(
        {
            "project_id": project.id,
            "revision": project.revision,
            "source_job_id": project.source_job_id,
            "composition": project.composition(),
            "formats": list(formats),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "clientplatform:editable:" + hashlib.sha256(payload.encode()).hexdigest()[:32]


def render_formats(formats: tuple[str, ...] = DEFAULT_FORMATS) -> tuple[str, ...]:
    chosen = tuple(dict.fromkeys(str(item or "").strip().lower() for item in formats))
    if not chosen or len(chosen) > 4:
        raise ValueError("editable_ad_formats_invalid")
    return chosen


def render_check(project: EditableAdProject, *, job_status: str, asset_ready: bool, job_kind: str) -> str:
    """Donor render_editable_ad_project decision on the gateway poll result: "ok" or raises."""
    if not project.source_job_id:
        raise EditableAdSourceExpired("editable_ad_source_missing")
    if job_status == "succeeded" and not asset_ready:
        raise EditableAdSourceExpired("editable_ad_source_expired")
    if job_status != "succeeded" or not asset_ready:
        raise EditableAdError("editable_ad_source_not_ready")
    if job_kind != project.kind:
        raise EditableAdError("editable_ad_source_kind_mismatch")
    return "ok"

# Media generation extends the existing event-sourced publication owner.
MEDIA_GEN_FLAG_ENV = "BAI_AD_MEDIA_GENERATION_ENABLED"
MEDIA_GEN_DAILY_LIMIT_ENV = "BAI_AD_MEDIA_DAILY_LIMIT"
MEDIA_GEN_PROVIDER_ENV = "BAI_AD_MEDIA_PROVIDER"
RUSSIAN_MEDIA_PROVIDERS = frozenset({"yandexart", "kandinsky"})
_MEDIA_ADAPTERS: dict[str, Callable] = {}


def register_media_provider(name: str, adapter: Callable) -> None:
    if name not in RUSSIAN_MEDIA_PROVIDERS or not callable(adapter):
        raise ValueError("MEDIA_PROVIDER_NOT_ALLOWED")
    _MEDIA_ADAPTERS[name] = adapter


def media_gen_operator_env(read: Callable[[str, str], str]) -> dict[str, str]:
    return {k: str(read(k, "") or "") for k in
            (MEDIA_GEN_FLAG_ENV, MEDIA_GEN_DAILY_LIMIT_ENV, MEDIA_GEN_PROVIDER_ENV)}


def media_gen_enabled(env: Mapping[str, str]) -> bool:
    return str(env.get(MEDIA_GEN_FLAG_ENV) or "").casefold() in {"1", "true", "yes", "on"}


def media_daily_limit(env: Mapping[str, str]) -> int:
    raw = str(env.get(MEDIA_GEN_DAILY_LIMIT_ENV) or "")
    return int(raw) if raw.isdecimal() else 0


def select_media_provider(env: Mapping[str, str]) -> tuple[str, Callable | None]:
    name = str(env.get(MEDIA_GEN_PROVIDER_ENV) or "yandexart").strip().casefold()
    if name not in RUSSIAN_MEDIA_PROVIDERS:
        raise PermissionError("MEDIA_PROVIDER_NOT_ALLOWED")
    return name, _MEDIA_ADAPTERS.get(name)


def media_day_key(now_ms: int) -> str:
    return datetime.fromtimestamp(now_ms / 1000, tz=UTC).date().isoformat()


def media_units_used(facts: list[dict], day: str) -> int:
    total = 0
    for fact in facts:
        charge = fact.get("charge") if fact.get("step") == "visual_generated" else (
            fact if fact.get("step") == "media_charged" else None
        )
        if isinstance(charge, Mapping) and charge.get("day") == day and type(charge.get("units")) is int:
            total += max(0, charge["units"])
    return total


def media_charge(*, provider: str, day: str, payload_key: str, ok: bool) -> dict[str, Any]:
    return {"step": "media_charged", "provider": provider, "day": day, "units": 1,
            "payload_key": payload_key, "ok": bool(ok)}


def generate_budgeted(*, facts: list[dict], brief: Any, env: Mapping[str, str],
                      now_ms: int, event_store: Any, tenant_id: str,
                      call: Callable[[Callable], Mapping[str, Any]]) -> tuple[str, dict[str, Any] | None]:
    """Charge one durable unit *before* a provider call, atomically across workers.

    An unknown result is permanently claimed against the daily cap, including
    on restart. A repeated brief is blocked without calling the provider.
    """
    from application.business_flows import visual_creatives as vc

    if not media_gen_enabled(env):
        return "Генерация медиа выключена оператором.", None
    prior = vc.replay(facts).generated.get(brief.payload_key)
    if prior is not None:
        return f"🖼 Изображение уже создано: {prior['path']}.", None
    name, adapter = select_media_provider(env)
    if adapter is None:
        return f"🔒 Провайдер {name} не подключён.", None
    get = getattr(event_store, "get_setting", None)
    cas = getattr(event_store, "compare_and_set_setting", None)
    if not callable(get) or not callable(cas) or not str(tenant_id or "").strip():
        return "🔒 Нет атомарного хранилища медиабюджета; генерация не запускалась.", None
    day = media_day_key(now_ms)
    limit = media_daily_limit(env)
    key = f"ad_media:reserved:v1:{day}"
    for _ in range(16):
        current = get(tenant_id=str(tenant_id), key=key)
        if not isinstance(current, dict | type(None)):
            return "🔒 Некорректное состояние медиабюджета.", None
        claims = (current or {}).get("claims", {})
        if not isinstance(claims, dict):
            return "🔒 Некорректное состояние медиабюджета.", None
        if brief.payload_key in claims:
            return "♻️ Попытка генерации уже учтена; повтор без проверки провайдера запрещён.", None
        # Before migration previous facts still count toward the budget.
        legacy = media_units_used(facts, day)
        if limit <= 0 or len(claims) + legacy >= limit:
            return f"⛔ Лимит генераций исчерпан ({len(claims) + legacy}/{limit}).", None
        updated = {"claims": {**claims, brief.payload_key: {"provider": name, "unit": 1}}}
        if cas(tenant_id=str(tenant_id), key=key, expected=current, value=updated):
            break
    else:
        return "⏳ Медиабюджет занят; попробуйте позже.", None
    # Never unreserve: a transient provider/network exception may already
    # incur a charge. No media bytes are written into the event ledger.
    try:
        output = dict(call(adapter) or {})
    except Exception:
        output = {"ok": False}
    if output.get("ok") is not True:
        return "⚠️ Генерация не удалась; попытка учтена в лимите.", media_charge(
            provider=name, day=day, payload_key=brief.payload_key, ok=False,
        )
    ref, size = str(output.get("path") or "").strip(), output.get("size")
    if not ref or len(ref) > 1024 or type(size) is not int or size <= 0:
        return "⚠️ Провайдер не вернул подтверждённый медиа-референс.", media_charge(
            provider=name, day=day, payload_key=brief.payload_key, ok=False,
        )
    fact = vc.generated_fact(brief, path=ref, size=size)
    fact.update(provider=name, published=False,
                charge={"provider": name, "day": day, "units": 1,
                        "payload_key": brief.payload_key, "ok": True})
    return (f"🖼 Изображение подготовлено: {ref}. Не опубликовано.\n"
            f"Для отдельного подтверждения: /visual_publish {brief.payload_key} | событие | этап | слот | да"), fact


def parse_media_publish(arg: str) -> tuple[str, str, str, str, bool]:
    parts = [piece.strip() for piece in str(arg or "").split("|")]
    if len(parts) not in (4, 5) or not all(parts[:4]):
        raise ValueError("Используйте: /visual_publish ключ | событие | этап | слот [| да]")
    return parts[0], parts[1], parts[2], parts[3], (
        len(parts) == 5 and parts[4].casefold() in {"да", "yes", "подтверждаю"}
    )

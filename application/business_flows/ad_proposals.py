"""Replay ad draft facts and authorize publication through the existing reviewed gateway."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from application.business_flows import admin as ad
from application.business_flows.projection import stable_id

TITLE_MAX, TEXT_MAX = 56, 81  # Yandex Direct text-ad limits


@dataclass
class AdDraft:
    draft_id: str
    title: str
    text: str
    url: str
    status: str = "draft"
    approval_id: str = ""
    weekly_cap_minor: int = 0
    currency: str = "RUB"
    target: dict[str, str] | None = None  # P4-1: verified account/campaign/ad group of this business
    creative: dict[str, Any] | None = None  # P4-1: image uploaded to the cabinet and read back
    video: dict[str, Any] | None = None  # clip uploaded to the cabinet: video_id, creative_id once attached
    publication: dict[str, Any] | None = None  # P4-1: actual cabinet status after the executor publish


def business_facts(payloads, business_id):
    return [p for p in payloads if str(p.get("business_id") or "").strip() == business_id]


def replay(payloads: list[dict[str, Any]], *, business_id: str = "") -> dict[str, AdDraft]:
    out: dict[str, AdDraft] = {}
    for p in business_facts(payloads, business_id):
        step, did = p.get("step"), p.get("draft_id")
        if step == "ad_drafted" and did not in out:
            out[did] = AdDraft(did, p["title"], p["text"], p["url"])
        elif step == "approval_requested" and did in out:
            d = out[did]
            d.status, d.approval_id = "awaiting_approval", p["approval_id"]
            d.weekly_cap_minor, d.currency = int(p["weekly_cap_minor"]), p["currency"]
        elif step == "ad_publish_blocked" and did in out:
            out[did].status = "blocked"
        elif step == "ad_publish_authorized" and did in out:
            out[did].status = "publish_authorized"
            out[did].publication = p.get("publication") or out[did].publication
        elif step == "ad_target_selected" and did in out:
            out[did].target = {k: str(p[k]) for k in ("account_id", "campaign_id", "ad_group_id")}
        elif step == "ad_creative_verified" and did in out:
            out[did].creative = {k: p[k] for k in ("asset_id", "sha256", "size_bytes", "content_type", "image_hash", "account_id")}
        elif step == "ad_video_checked" and did in out:
            out[did].video = {k: str(p.get(k) or "") for k in ("sha256", "video_id", "creative_id", "account_id")} | {"attached": p.get("attached") is True}
        elif step == "ad_publication_checked" and did in out:
            out[did].publication = p["publication"]
        elif step == "ad_copy_edited" and did in out:
            out[did].title, out[did].text = p["title"], p["text"]
    return out


def published_ad_ids(payloads: list[dict[str, Any]], *, business_id: str, campaign_id: str) -> list[str]:
    """Exact ads this business created in the campaign; moderation and suspension never touch any other ad."""
    ids = {str((d.publication or {}).get("provider_object_id") or "") for d in replay(payloads, business_id=business_id).values()
           if (d.target or {}).get("campaign_id") == str(campaign_id)}
    return sorted(ids - {""})


def campaign_request(arg: str, *, business_id: str, start_date: str) -> dict[str, Any]:
    """``login | name | region ids`` -> a disabled draft campaign named so that a repeat finds the same one."""
    parts = [x.strip() for x in str(arg or "").split("|")]
    regions = parts[2].split(",") if len(parts) == 3 else []
    if len(parts) != 3 or not all(parts) or len(parts[1]) > 120 or not all(x.strip().isdecimal() for x in regions):
        raise ValueError("формат: /ad_campaign логин | Название | ID регионов через запятую (Москва — 213)")
    return {"account_id": parts[0], "name": f"{parts[1]} · BAI {stable_id('adcamp', business_id, parts[0], parts[1])[-10:]}",
            "region_ids": sorted({int(x) for x in regions}), "start_date": start_date}


def draft(arg: str, *, business_id: str = "") -> dict[str, Any]:
    parts = [x.strip() for x in str(arg or "").split("|")]
    if len(parts) != 3 or not all(parts):
        raise ValueError("формат: /ad_draft Заголовок | Текст | https://ссылка")
    title, text, url = parts
    if len(title) > TITLE_MAX or len(text) > TEXT_MAX:
        raise ValueError(f"заголовок до {TITLE_MAX}, текст до {TEXT_MAX} символов")
    if not url.startswith("https://") or " " in url:
        raise ValueError("ссылка должна начинаться с https://")
    return {
        "step": "ad_drafted",
        "draft_id": stable_id("addraft", *((business_id,) if business_id else ()), title, text, url),
        "title": title,
        "text": text,
        "url": url,
    }


def _norm(value: object, *, limit: int, word: int, what: str) -> str:
    """Donor ad_publication_customization._normalize_title/_normalize_text (Yandex Direct limits)."""
    v = " ".join(str(value or "").split()).strip()
    if not v or len(v) > limit:
        raise ValueError(f"{what}: от 1 до {limit} символов")
    if any(len(w) > word for w in v.split()):
        raise ValueError(f"{what}: слово длиннее {word} символов")
    return v


def normalize_title(value: object) -> str:
    return _norm(value, limit=TITLE_MAX, word=22, what="заголовок")


def normalize_text(value: object) -> str:
    return _norm(value, limit=TEXT_MAX, word=23, what="текст")


EDITABLE = {"draft", "blocked"}  # donor: draft/failed/submitted (provider DRAFT, before spend consent)


def edit_copy(drafts: dict[str, AdDraft], arg: str) -> dict[str, Any] | None:
    """``N | Заголовок | Текст`` -> ``ad_copy_edited`` fact; only before consent; None if unchanged."""
    parts = [x.strip() for x in str(arg or "").split("|")]
    if len(parts) != 3:
        raise ValueError("формат: /ad_edit N | Заголовок | Текст")
    d = by_ref(drafts, parts[0])
    if d.status not in EDITABLE:
        raise ValueError("черновик уже нельзя редактировать")
    title, text = normalize_title(parts[1]), normalize_text(parts[2])
    if (title, text) == (d.title, d.text):
        return None
    return {"step": "ad_copy_edited", "draft_id": d.draft_id, "title": title, "text": text}


def by_ref(drafts: dict[str, AdDraft], ref: str) -> AdDraft:
    items = list(drafts.values())
    ref = str(ref or "").strip()
    if ref.isdigit() and 0 < int(ref) <= len(items):
        return items[int(ref) - 1]
    if ref in drafts:
        return drafts[ref]
    raise ValueError("черновик не найден, см. /ads")


def approval_title(title: str, amount_minor: int, currency: str) -> str:
    return f"Реклама «{title}», кап {ad.money(amount_minor, currency)}/нед"[:200]


def consent(drafts: dict[str, AdDraft], arg: str, *, min_weekly_minor: int) -> dict[str, Any]:
    """``N | 5000 RUB`` -> one existing ``approval_requested`` fact bound to the draft and exact cap."""
    ref, _, cap = (x.strip() for x in str(arg or "").partition("|"))
    d = by_ref(drafts, ref)
    if d.status != "draft":
        raise ValueError("согласие уже запрошено")
    amount, cur = ad.parse_money(cap)
    if amount < min_weekly_minor:
        raise ValueError(f"недельный кап ниже минимума {ad.money(min_weekly_minor, cur)}")
    appr = ad.request_approval(approval_title(d.title, amount, cur), amount, cur, source_ref=d.draft_id)
    return {**appr, "draft_id": d.draft_id, "weekly_cap_minor": amount}


def publish_decision(
    d: AdDraft, approvals: dict[str, ad.Approval], *, production_ready: bool
) -> tuple[str, dict[str, Any] | None]:
    """Never returns a 'go' while production_ready is False; returns (message, fact)."""
    ap = approvals.get(d.approval_id)
    if ap is None:
        return "Сначала запросите согласие: /ad_consent N | кап", None
    if ap.status != "approved":
        return f"Согласие не одобрено (статус: {ap.status}). /approvals", None
    from application.business_flows.automation_policy import authorize

    try:  # executor-side binding: the approval must name exactly this draft title and cap
        authorize(
            approvals,
            d.approval_id,
            title=approval_title(d.title, d.weekly_cap_minor, d.currency),
            amount_minor=d.weekly_cap_minor,
        )
    except PermissionError as exc:
        return f"🔒 Публикация отклонена: {exc}", None
    if not production_ready:
        return (
            "🔒 Одобрено, но публикация заблокирована: коннектор Яндекс Директа не готов к продакшену "
            "(production_ready=False). Деньги не тратятся.",
            {"step": "ad_publish_blocked", "draft_id": d.draft_id, "reason": "connector_not_production_ready"}
            if d.status != "blocked"
            else None,
        )
    from shared.env_access import env_bool

    if not env_bool("BAI_PROMOTION_APPLY_ENABLED", False):  # P3-47, default OFF
        raise PermissionError("live_ad_publication_not_wired")  # deliberate: live path needs a reviewed gateway binding
    if d.status == "publish_authorized":
        return "Публикация уже передана исполнителю.", None
    return (
        "✅ Одобренный лимит подтверждён. Публикация передана исполнителю; объявление считается "
        "опубликованным только после подтверждения рекламным кабинетом.",
        {"step": "ad_publish_authorized", "draft_id": d.draft_id, "approval_id": d.approval_id,
         "weekly_cap_minor": d.weekly_cap_minor, "currency": d.currency, "provider": "yandex_direct",
         "gateway": "bootstrap.ads_write_gateway.submit_reviewed_ad_publication"},
    )


def approval_verifier(approvals: dict[str, ad.Approval], d: AdDraft):
    """Authorize only the approved limit and unchanged draft copy."""
    from application.business_flows.automation_policy import authorize

    def verify(*, approval_reference: str, payload: dict[str, Any], **_: Any) -> bool:
        if approval_reference != d.approval_id or not isinstance(payload, dict):
            return False
        if (payload.get("name"), payload.get("text"), payload.get("href")) != (d.title, d.text, d.url):
            return False
        try:
            authorize(approvals, d.approval_id, title=approval_title(d.title, d.weekly_cap_minor, d.currency),
                      amount_minor=d.weekly_cap_minor)
        except PermissionError:
            return False
        return True

    return verify


def target_fact(drafts: dict[str, AdDraft], arg: str, groups: list[dict[str, Any]]) -> dict[str, Any]:
    """Bind the draft to a campaign and group verified by cabinet readback."""
    parts = [x.strip() for x in str(arg or "").split("|")]
    if len(parts) != 4 or not all(parts) or not parts[2].isdecimal() or not parts[3].isdecimal():
        raise ValueError("формат: /ad_target N | логин кабинета | ID кампании | ID группы")
    d = by_ref(drafts, parts[0])
    if not any(str(g.get("ad_group_id")) == parts[3] and str(g.get("campaign_id")) == parts[2] for g in groups):
        raise ValueError("группа не найдена в этой кампании кабинета")
    return {"step": "ad_target_selected", "draft_id": d.draft_id, "account_id": parts[1], "campaign_id": parts[2], "ad_group_id": parts[3]}


def creative_fact(d: AdDraft, readback: dict[str, Any], content_type: str) -> dict[str, Any]:
    if d.target is None:
        raise ValueError("сначала выберите кампанию и группу: /ad_target")
    return {"step": "ad_creative_verified", "draft_id": d.draft_id, "account_id": d.target["account_id"],
            "asset_id": stable_id("adasset", d.draft_id, str(readback["sha256"])), "sha256": str(readback["sha256"]),
            "size_bytes": int(readback["size_bytes"]), "content_type": content_type, "image_hash": str(readback["image_hash"])}


def publication_params(d: AdDraft, approvals: dict[str, ad.Approval], *, business_id: str) -> dict[str, Any]:
    """Executor params for the governed Direct publish; the approval snapshot comes from the canonical projection."""
    if d.target is None or d.creative is None or d.creative.get("account_id") != d.target["account_id"]:
        raise ValueError("сначала выберите кампанию и группу (/ad_target) и загрузите изображение (/ad_creative)")
    ap_ = approvals[d.approval_id]
    return {"business_id": business_id, **d.target, "publication_job_id": d.draft_id, "approval_reference": d.approval_id,
            "title": d.title, "text": d.text, "url": d.url, "image_hash": d.creative["image_hash"],
            "asset": {k: d.creative[k] for k in ("asset_id", "sha256", "size_bytes", "content_type")},
            "approval": {"status": ap_.status, "title": ap_.title, "amount_minor": int(ap_.amount_minor)},
            "draft": {"weekly_cap_minor": d.weekly_cap_minor, "currency": d.currency}}


def publication_outcome(out: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Executor effect result -> (owner text, publication record). Published only on cabinet read-back."""
    res = dict(out.get("result") or {})
    if out.get("status") == "dry_run":
        return "🔒 Провайдер рекламы в режиме без сети: публикация не выполнялась.", {"status": "dry_run"}
    if res.get("status") == "verified":
        oid = str(res.get("provider_object_id"))
        return f"✅ Кабинет подтвердил: объявление принято и включено (ID {oid}). Показы не проверены.", {"status": "verified", "provider_object_id": oid}
    reason = str(res.get("reason") or res.get("error") or out.get("error") or "provider_error")[:60]
    oid = str(res.get("provider_object_id") or "")
    if oid:
        return (f"⏳ Кабинет вернул ID {oid}, но публикация не подтверждена. Проверить: /ad_status КОД",
                {"status": "pending", "provider_object_id": oid, "reason": reason})
    return f"⚠️ Публикация не подтверждена: {reason}. Сверьте результат и расходы в кабинете.", {"status": "blocked", "reason": reason}


STATUS = {"draft": "черновик", "awaiting_approval": "ждёт согласия", "blocked": "одобрено, публикация заблокирована",
          "publish_authorized": "передано исполнителю, ждёт подтверждения кабинета"}


def list_text(drafts: dict[str, AdDraft], approvals: dict[str, ad.Approval], *, scoped: bool = False) -> str:
    rows = []
    for n, d in enumerate(drafts.values(), 1):
        st = STATUS[d.status]
        if d.approval_id in approvals and d.status == "awaiting_approval":
            st = {"approved": "одобрено", "rejected": "отклонено", "revoked": "отозвано"}.get(
                approvals[d.approval_id].status, st
            )
        cap = f" · кап {ad.money(d.weekly_cap_minor, d.currency)}/нед" if d.weekly_cap_minor else ""
        rows.append(f"{d.draft_id if scoped else n}. {d.title} — {st}{cap}")
    return "📣 Реклама (только предложения, без расходов)\n" + ("\n".join(rows) or "Черновиков нет. /ad_draft")

"""Replay ad draft facts and authorize publication through the existing reviewed gateway."""

from __future__ import annotations

from dataclasses import asdict, dataclass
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
        elif step == "ad_publication_checked" and did in out:
            out[did].publication = p["publication"]
        elif step == "ad_copy_edited" and did in out:
            out[did].title, out[did].text = p["title"], p["text"]
    return out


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

def direct_balance_view(event_store, *, tenant_id, business_id, accounts):
    from contracts.event_store import iter_events_strict

    rows = {account: [] for account in accounts}
    for event in iter_events_strict(event_store, tenant_id=tenant_id, start_ms=0, event_type="business_admin@v1"):
        p = event.get("payload") or {}
        if p.get("business_id") == business_id and p.get("account_id") in rows and event.get("source") == "ads.direct_balance" and event.get("decision_id"):
            rows[p["account_id"]].append((int(event["timestamp_ms"]), event["event_id"], p))
    result = {}
    for account, entries in rows.items():
        if entries and len({p["provider_account_id"] for _, _, p in entries}) == 1:
            _, eid, last = max(entries, key=lambda row: row[:2])
            result[account] = {**{k:v for k,v in last.items() if k != "credential_version"}, "state": "historical_observation", "evidence_id": eid}
        else:
            result[account] = {"state": "account_identity_conflict" if entries else "not_observed", "balance_minor": None}
    return result


def record_direct_balance(event_store, *, tenant_id, business_id, actor, account, report, decision_id, correlation_id):
    from datetime import UTC, datetime

    from contracts.event_store import append_event_strict
    from core.utils.canonical import payload_hash
    from interfaces.ads.registry import funding_capabilities

    now = datetime.now(UTC)
    observed = datetime.fromisoformat(report["observed_at"])
    if (report.get("status"), report.get("provider"), report.get("tenant_id"), report.get("business_id"), report.get("account_id")) != ("verified", "yandex_direct", tenant_id, business_id, account):
        raise ValueError("direct_balance_scope_invalid")
    if (observed.utcoffset() is None or not 0 <= (now-observed).total_seconds() <= 300 or type(report["provider_account_id"]) is not int
            or not 0 < report["provider_account_id"] < 2**63 or type(report["balance_minor"]) is not int
            or not -2**63 < report["balance_minor"] < 2**63 or report["currency"] not in funding_capabilities("yandex_direct")["supported_account_currencies"]):
        raise ValueError("direct_balance_unverified")
    fact = {"business_id": business_id, "step": "ad_cabinet_balance", **{k: report[k] for k in ("account_id","provider_account_id","balance_minor","currency","observed_at","provider","credential_version")}}
    event_id = "direct-balance:" + payload_hash([tenant_id,business_id,account,decision_id])
    append_event_strict(event_store, tenant_id=tenant_id, event={"event_id": event_id, "tenant_id": tenant_id, "user_id": actor,
        "source": "ads.direct_balance", "event_type": "business_admin@v1", "timestamp_ms": int(now.timestamp()*1000),
        "decision_id": decision_id, "correlation_id": correlation_id, "payload": fact})
    saved = direct_balance_view(event_store,tenant_id=tenant_id,business_id=business_id,accounts=[account])[account]
    if saved.get("evidence_id") != event_id or any(saved.get(k) != v for k,v in fact.items() if k != "credential_version"):
        raise RuntimeError("direct_balance_evidence_unconfirmed")
    evidence = {"source":"ledger","verified":True,"status":"verified","code":"direct_balance_observed","confidence":1.0,"external_refs":[event_id]}
    return {"ok":True,"status":"verified","router_evidence":evidence,"balance":saved,"financial_write_authorized":False}


def _funding_receipts(event_store, scope):
    from contracts.event_store import iter_events_strict
    return {e["event_id"]: e for e in iter_events_strict(event_store, tenant_id=scope.tenant_id, start_ms=0, event_type="business_admin@v1")
            if e.get("source") == "ads.funding_local" and (e.get("payload") or {}).get("business_id") == scope.business_id}


def _valid_funding_receipt(receipts, proof):
    row = receipts.get(proof["receipt_id"], {})
    return row.get("payload") == {k:v for k,v in proof.items() if k != "credential_version"} and row.get("user_id") == proof["actor"] and row.get("decision_id") == proof["decision_id"] and row.get("correlation_id") == proof["correlation_id"]


def _funding_receipt(event_store, scope, actor, fact, decision_id, correlation_id):
    from contextlib import nullcontext

    from application.business_flows.automation_policy import ts
    from contracts.event_store import append_event_strict

    eid = fact["receipt_id"]
    with event_store.atomic_write() if hasattr(event_store, "atomic_write") else nullcontext():
        if eid not in _funding_receipts(event_store, scope):
            append_event_strict(event_store, tenant_id=scope.tenant_id, event={"event_id":eid,"tenant_id":scope.tenant_id,
                "user_id":actor,"source":"ads.funding_local","event_type":"business_admin@v1","timestamp_ms":int(ts().timestamp()*1000),
                "decision_id":decision_id,"correlation_id":correlation_id,"payload":fact})
    row = _funding_receipts(event_store, scope).get(eid)
    if not row or not _valid_funding_receipt({eid:row},fact):
        raise RuntimeError("funding_receipt_conflict")
    return {"ok":True,"status":"verified","router_evidence":{"source":"ledger","verified":True,"status":"verified",
        "code":"local_funding_receipt","confidence":1.0,"external_refs":[eid]},"provider_payment_initiated":False,"credited":False}


def _current_funding_proof(proof, version, actor, now):
    from application.business_flows.automation_policy import ts
    return bool(proof and version and proof["credential_version"] == version and proof["actor"] == actor
                and 0 <= (now-ts(proof["observed_at"])).total_seconds() <= 300)


def funding_view(event_store, scope, actor, versions):
    from application.business_flows import automation_policy as policy
    from application.business_flows import catalog, projection

    _, _, state = policy.budget_state(event_store, scope.tenant_id, scope.business_id)
    now, receipts = policy.ts(), _funding_receipts(event_store, scope)
    proofs, accounts, history = state.get("funding_proofs", {}), {}, []
    for account, version in versions.items():
        p = proofs.get(account)
        if _current_funding_proof(p, version, actor, now) and _valid_funding_receipt(receipts,p):
            accounts[account] = {k:p[k] for k in ("currency","provider_account_id","observed_at","receipt_id")}
    assessments = {}
    for account, version in versions.items():
        p = state.get("funding_assessments",{}).get(account)
        if _current_funding_proof(p,version,actor,now) and _valid_funding_receipt(receipts,p) and p["period_end"] == _readiness_period_end(now) and (account not in accounts or (p["client_id"],p["currency"]) == (accounts[account]["provider_account_id"],accounts[account]["currency"])):
            assessments[account] = {k:(str(v) if type(v) is int else v) for k,v in p.items() if k != "credential_version"}
    for intent in state.get("funding_intents", {}).values():
        if intent["actor"] != actor or not _valid_funding_receipt(receipts,intent):
            continue
        row = {k:v for k,v in intent.items() if k != "credential_version"}
        try:
            active = asdict(policy.budget_scope(event_store,scope.tenant_id,scope.business_id,intent["selection"])) == {**intent["commercial_scope"], "offering_ids":tuple(intent["commercial_scope"]["offering_ids"])}
        except (ValueError,RuntimeError):
            active = False
        current = accounts.get(intent["account_id"], {})
        row["manual_cabinet_url"] = "https://direct.yandex.ru/" if active and now < policy.ts(intent["expires_at"]) and current.get("provider_account_id") == intent["provider_account_id"] and current.get("currency") == intent["currency"] and versions.get(intent["account_id"]) == intent["credential_version"] else None
        row["status"] = "expired" if now >= policy.ts(intent["expires_at"]) else ("manual_provider_payment_required" if row["manual_cabinet_url"] else "authorization_required")
        row["provider_account_id"] = str(row["provider_account_id"])
        history.append(row)
    c = catalog.replay([p for _,p in projection.flow_rows(event_store,tenant_id=scope.tenant_id,business_id=scope.business_id,event_type="business_admin@v1",strict=True)])
    directions = {d.direction_id:d.title for d in catalog.active_directions(c)}
    offerings = [o for o in catalog.active_offerings(c) if not o.direction_id or o.direction_id in directions]
    return {"funding_accounts":{k:{**v,"provider_account_id":str(v["provider_account_id"])} for k,v in accounts.items()},"funding_history":history,"funding_assessments":assessments,"funding_scopes":[["BUSINESS:","Весь бизнес"],
        *[["DIRECTION:"+key,title] for key,title in directions.items() if 0 < sum(o.direction_id==key for o in offerings) <= 12],
        *[["OFFERING:"+o.offering_id,o.title] for o in offerings]]}


def record_funding_currency(event_store, scope, actor, report, version, decision_id, correlation_id):
    from application.business_flows import automation_policy as policy
    from core.utils.canonical import payload_hash
    from interfaces.ads.registry import funding_capabilities

    if (report.get("status"),report.get("provider"),report.get("tenant_id"),report.get("business_id"),report.get("credential_version")) != ("verified","yandex_direct",scope.tenant_id,scope.business_id,version) or not version:
        raise ValueError("funding_currency_scope_invalid")
    if report["currency"] not in funding_capabilities("yandex_direct")["supported_account_currencies"] or type(report["provider_account_id"]) is not int or not 0 < report["provider_account_id"] < 2**63 or not 0 <= (policy.ts()-policy.ts(report["observed_at"])).total_seconds() <= 300:
        raise ValueError("funding_currency_invalid")
    fact = {"business_id":scope.business_id,"actor":actor,"decision_id":decision_id,"correlation_id":correlation_id,"step":"ad_funding_currency",
            "receipt_id":"adfund-proof:"+payload_hash([scope.tenant_id,scope.business_id,actor,decision_id]),
            **{k:report[k] for k in ("account_id","provider_account_id","currency","observed_at")}}
    def change(state):
        proofs = state.setdefault("funding_proofs", {})
        previous = proofs.get(report["account_id"])
        if previous and previous["provider_account_id"] != report["provider_account_id"]:
            raise ValueError("funding_account_identity_conflict")
        proofs[report["account_id"]] = {**fact,"credential_version":version}
        return {}
    policy.update_budget(event_store,scope,policy.budget_state(event_store,scope.tenant_id,scope.business_id)[2]["revision"],change)
    return _funding_receipt(event_store,scope,actor,fact,decision_id,correlation_id)


def record_funding_intent(event_store, scope, actor, selection, args, version, decision_id, correlation_id):
    from application.business_flows import automation_policy as policy
    from core.utils.canonical import payload_hash

    if set(args) != {"account_id","amount_minor","currency","request_key"} or type(args["amount_minor"]) is not int or not 0 < args["amount_minor"] <= 10**12 or not isinstance(args["request_key"],str) or not 1 <= len(args["request_key"]) <= 64:
        raise ValueError("funding_request_invalid")
    now = policy.ts()
    _, _, state = policy.budget_state(event_store,scope.tenant_id,scope.business_id)
    p = state.get("funding_proofs",{}).get(args["account_id"])
    if not _current_funding_proof(p,version,actor,now) or p["currency"] != args["currency"] or not _valid_funding_receipt(_funding_receipts(event_store,scope),p):
        raise ValueError("funding_currency_unverified")
    eid = "adfund:"+payload_hash([scope.tenant_id,scope.business_id,actor,args["request_key"]])
    immutable = {"business_id":scope.business_id,"actor":actor,"selection":selection,"commercial_scope":{**asdict(scope),"offering_ids":list(scope.offering_ids)},
                 "provider_id":"yandex_direct","provider_account_id":p["provider_account_id"],"credential_version":version,**args}
    def change(s):
        intents = s.setdefault("funding_intents",{})
        if eid in intents:
            raise policy.SpendInvariantViolation("funding_request_exists")
        if len(intents) >= 5000:
            raise policy.SpendInvariantViolation("funding_request_limit")
        from datetime import timedelta
        intents[eid] = {**immutable,"receipt_id":eid,"step":"ad_funding_handoff","decision_id":decision_id,"correlation_id":correlation_id,"currency_evidence_id":p["receipt_id"],
                        "created_at":now.isoformat(),"expires_at":(now+timedelta(minutes=15)).isoformat(),"credited_amount_minor":None}
        return {}
    try:
        if eid not in state.get("funding_intents",{}):
            policy.update_budget(event_store,scope,state["revision"],change)
    except policy.SpendInvariantViolation:
        if eid not in policy.budget_state(event_store,scope.tenant_id,scope.business_id)[2].get("funding_intents",{}):
            raise
    saved = policy.budget_state(event_store,scope.tenant_id,scope.business_id)[2]["funding_intents"][eid]
    if any(saved.get(k) != v for k,v in immutable.items()) or now >= policy.ts(saved["expires_at"]):
        raise ValueError("funding_request_conflict_or_expired")
    fact = {k:v for k,v in saved.items() if k != "credential_version"}
    return _funding_receipt(event_store,scope,actor,fact,saved["decision_id"],saved["correlation_id"])



def _readiness_period_end(now):
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    return (now.astimezone(ZoneInfo("Europe/Moscow")).date()-timedelta(days=1)).isoformat()


def validate_funding_target(params):
    from interfaces.ads.registry import funding_capabilities
    if not isinstance(params,dict) or set(params)!={"account_id","currency","target_minor"} or not isinstance(params["account_id"],str) or not 0<len(params["account_id"])<=160 or params["account_id"].strip()!=params["account_id"] or params["currency"] not in funding_capabilities("yandex_direct")["supported_account_currencies"] or params["target_minor"] is not None and (type(params["target_minor"]) is not int or not 0<params["target_minor"]<=10**12):
        raise ValueError("funding_target_invalid")


def record_funding_assessment(event_store, scope, actor, args, report, version, decision_id, correlation_id):
    """Current same-cabinet observations, plus optional owner-target arithmetic, never a forecast or payment."""
    from datetime import date, timedelta

    from application.business_flows import automation_policy as policy
    from contracts.ad_signal import DIRECT_ACCOUNT_READINESS_CONTRACT
    from core.utils.canonical import payload_hash

    validate_funding_target(args)
    if (report.get("status"),report.get("provider"),report.get("tenant_id"),report.get("business_id"),report.get("account_id"),report.get("currency"),report.get("credential_version"),report.get("verification_contract")) != ("verified","yandex_direct",scope.tenant_id,scope.business_id,args["account_id"],args["currency"],version,DIRECT_ACCOUNT_READINESS_CONTRACT) or not version or scope.scope_type != "BUSINESS":
        raise ValueError("funding_assessment_scope_invalid")
    now, observed, report_at = policy.ts(),policy.ts(report["observed_at"]),policy.ts(report["report_observed_at"])
    balance, cost = report["balance_minor"],report["spend_micros"]
    if not 0 <= (now-observed).total_seconds() <= 300 or not observed <= report_at <= now or (report_at-observed).total_seconds()>60 or report["period_end"] != _readiness_period_end(now) or report["period_start"] != (date.fromisoformat(report["period_end"])-timedelta(days=6)).isoformat() or type(balance) is not int or not -2**63<balance<2**63 or type(cost) is not int or not 0<=cost<7*10**18 or any(type(report[k]) is not int or not 0<report[k]<2**63 for k in ("provider_account_id","client_id")):
        raise ValueError("funding_assessment_evidence_invalid")
    target = args["target_minor"]
    shortfall = max(0,target-balance) if target is not None else None
    fact = {"business_id":scope.business_id,"actor":actor,"decision_id":decision_id,"correlation_id":correlation_id,"step":"ad_funding_assessment",
            "receipt_id":"adfund-assess:"+payload_hash([scope.tenant_id,scope.business_id,actor,decision_id]),**args,
            **{k:report[k] for k in ("provider_account_id","client_id","balance_minor","spend_micros","period_start","period_end","observed_at","report_observed_at","verification_contract")},
            "recommended_minor":shortfall if shortfall is not None and shortfall<=10**12 else None,
            "readiness":("below_owner_target" if balance<target else "target_covered") if target is not None else ("nonpositive_observed" if balance<=0 else "target_unspecified"),
            "depletion_days":None,"depletion_reason":"balance_and_spend_basis_not_verified_and_future_spend_unknown"}
    def change(state):
        observations = state.setdefault("funding_assessments",{})
        previous = observations.get(args["account_id"])
        currency_proof = state.get("funding_proofs",{}).get(args["account_id"])
        if (not previous and len(observations)>=5000) or (currency_proof and (currency_proof["provider_account_id"],currency_proof["currency"]) != (fact["client_id"],fact["currency"])):
            raise ValueError("funding_assessment_account_conflict_or_limit")
        if previous and ((previous["provider_account_id"],previous["client_id"],previous["currency"]) != (fact["provider_account_id"],fact["client_id"],fact["currency"]) or policy.ts(previous["report_observed_at"]) > report_at):
            raise ValueError("funding_assessment_identity_conflict")
        observations[args["account_id"]] = {**fact,"credential_version":version}
        return {}
    policy.update_budget(event_store,scope,policy.budget_state(event_store,scope.tenant_id,scope.business_id)[2]["revision"],change)
    return _funding_receipt(event_store,scope,actor,fact,decision_id,correlation_id)


def inventory_versions(direct, tenant, business):
    from runtime.ads.connector_wiring import _run
    return {account:_run(direct.credential_version(tenant,business,account)) for account in _run(direct.business_accounts(tenant_id=tenant,business_id=business))}


def live_direct_inventory(store, tenant, business, versions):
    from application.business_flows.automation_policy import ts
    from contracts.event_store import iter_events_strict
    latest={}
    for e in iter_events_strict(store,tenant_id=tenant,start_ms=0,event_type="business_admin@v1"):
        p=e.get("payload") or {}
        if e.get("source")=="ads.direct_inventory" and p.get("business_id")==business and p.get("step") in {"ad_cabinet_campaigns","ad_cabinet_groups"}:
            key=() if p["step"]=="ad_cabinet_campaigns" else (p.get("account_id"),p.get("campaign_id"))
            if key not in latest or (e["timestamp_ms"],e["event_id"])>(latest[key]["timestamp_ms"],latest[key]["event_id"]):
                latest[key]=e
    def current(e, expected):
        p=e["payload"]
        try: return bool(expected and p.get("credential_versions")==expected and 0<=(ts()-ts(p["observed_at"])).total_seconds()<=300)
        except (ValueError,TypeError,KeyError): return False
    campaigns=latest.get(())
    if campaigns is None or not current(campaigns,versions):
        return {}
    result={():campaigns}
    allowed={(r["account_id"],r["campaign_id"]) for r in campaigns["payload"]["campaigns"]}
    for key in allowed & latest.keys():
        if key[0] in versions and current(latest[key],{key[0]:versions[key[0]]}):
            result[key]=latest[key]
    return result


def record_direct_inventory(store, tenant, business, actor, decision, correlation, fact, versions):
    from application.business_flows.automation_policy import ts
    from contracts.event_store import append_event_strict
    from core.utils.canonical import payload_hash
    key=() if fact["step"]=="ad_cabinet_campaigns" else (fact["account_id"],fact["campaign_id"])
    if fact["credential_versions"]!=(versions if not key else {key[0]:versions[key[0]]}):
        raise PermissionError("direct_connection_changed")
    eid="direct-inventory:"+payload_hash([tenant,business,decision])
    append_event_strict(store,tenant_id=tenant,event={"event_id":eid,"tenant_id":tenant,"user_id":actor,
        "source":"ads.direct_inventory","event_type":"business_admin@v1","timestamp_ms":int(ts().timestamp()*1000),
        "decision_id":decision,"correlation_id":correlation,"payload":fact})
    saved=live_direct_inventory(store,tenant,business,versions).get(key,{})
    if saved.get("event_id")!=eid or saved.get("payload")!=fact:
        raise RuntimeError("direct_inventory_unverified")
    return {"ok":True,"status":"verified","financial_write_authorized":False,"router_evidence":{"source":"ledger","verified":True,
        "status":"verified","code":"direct_inventory_observed","confidence":1.0,"external_refs":[eid]}}


def verify_ad_funding_readback(store, tenant, business, actor, body, details, *, direct_resolver=None):
    """Check current owner, completed decision and exact durable advertising receipt, not a payment."""
    import json

    from application.business_flows import automation_policy as policy
    from application.decisioning.authenticated_command import durable_experiment_owner
    from contracts.action_budget import AD_BUDGET_WRITE_OPS
    from core.events.log import EventLog
    from core.utils.canonical import payload_hash
    from runtime.ads.connector_wiring import _run, registered_ad_provider_transport

    def owner():
        return durable_experiment_owner(store, tenant, business, actor)

    try:
        log, op, arg = EventLog(store, tenant=tenant), body["op"], body["arg"]
        decision, correlation = details["decision_id"], details["correlation_id"]
        if not owner() or details["verification"]["verified"] is not True or not any(e.get("user_id") == actor and e.get("source") == "runtime_executor" and e.get("correlation_id") == correlation
                and e["payload"].get("action") == "business_admin@v1" for e in log.get_events(decision, "decision_executed")):
            return False
        if op in AD_BUDGET_WRITE_OPS:
            return bool(details["financial_write_authorized"] is False and policy.verify_budget_change(store, tenant, business, op, arg, details["budget_result"]) and owner())
        if op=="ad_targets":
            from contracts.action_budget import direct_target_coordinates
            direct=(direct_resolver or registered_ad_provider_transport)(tenant)
            versions=inventory_versions(direct,tenant,business)
            row=live_direct_inventory(store,tenant,business,versions).get(direct_target_coordinates(arg),{})
            return bool(details["financial_write_authorized"] is False and details["verification"]["external_refs"]==[row["event_id"]]
                and row["decision_id"]==decision and row["correlation_id"]==correlation and row["user_id"]==actor
                and versions==inventory_versions(direct,tenant,business) and owner())
        params = json.loads(arg) if op in {"ad_funding_assess", "ad_funding_handoff"} else {"account_id": arg}
        account, refs = params["account_id"], details["verification"]["external_refs"]
        direct = (direct_resolver or registered_ad_provider_transport)(tenant)
        version = _run(direct.credential_version(tenant, business, account)) if direct else None
        if not version or not isinstance(refs, list) or len(refs) != 1:
            return False
        eid = refs[0]
        def current():
            return version == _run(direct.credential_version(tenant, business, account)) and owner()
        if op == "ad_balance":
            latest = direct_balance_view(store, tenant_id=tenant, business_id=business, accounts=[account])[account]
            return (details["financial_write_authorized"] is False and latest.get("evidence_id") == eid and payload_hash(details["balance"]) == payload_hash(latest) and any(
                e.get("event_id") == eid and e.get("source") == "ads.direct_balance" and e.get("user_id") == actor
                and e.get("correlation_id") == correlation and e["payload"].get("business_id") == business
                and e["payload"].get("account_id") == account and e["payload"].get("credential_version") == version for e in log.get_events(decision, "business_admin@v1")) and current())
        if details["provider_payment_initiated"] is not False or details["credited"] is not False:
            return False
        scope = policy.budget_scope(store, tenant, business, "BUSINESS:")
        fact = _funding_receipts(store, scope).get(eid, {}).get("payload", {})
        view = funding_view(store, scope, actor, {account: version})
        if op == "ad_funding_handoff":
            return any(row["receipt_id"] == eid and row["step"] == "ad_funding_handoff" and row["manual_cabinet_url"] == "https://direct.yandex.ru/" and row["credited_amount_minor"] is None
                       and all(row[k] == params[k] for k in ("account_id","amount_minor","currency","request_key")) and row["selection"] == params["scope"]
                       for row in view["funding_history"]) and current()
        if (fact.get("decision_id"), fact.get("correlation_id"), fact.get("actor")) != (decision, correlation, actor):
            return False
        row = view["funding_accounts" if op == "ad_funding_check" else "funding_assessments"].get(account, {})
        return (row.get("receipt_id") == eid and (op == "ad_funding_check" and fact.get("step") == "ad_funding_currency" or op == "ad_funding_assess" and fact.get("step") == "ad_funding_assessment" and fact.get("currency") == params["currency"]
                and fact.get("target_minor") == params["target_minor"]) and current())
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, PermissionError, OSError):
        return False

"""Public business page: token, HTML and one validated website lead (port of donor public_business_entry).

Pure. The form travels ``runtime.integration.public_web_ingress`` -> DecisionCore -> executor; customer cards are
written only by the executor through the canonical CRM. Contacts never enter the lead fact: only their hash does.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable, Iterable, Mapping
from html import escape
from typing import Any
from uuid import UUID

from application.business_flows.projection import stable_id
from contracts.customer import normalize_customer_subject

CANON_PUBLIC_BUSINESS_ENTRY = True
PATH = "/clientplatform/b"
CONSENT_VERSION = "website_form_v1"
CONSENT_TEXT = "Согласен на обработку указанных данных для ответа на эту заявку."
DAILY_LEAD_LIMIT = 500  # a public form must not be able to flood the business ledger
FIELDS = {"name": 200, "email": 320, "phone": 40, "source": 120, "campaign_ref": 200}


def business_token(business_id: str) -> str:
    """Donor compact token for UUID businesses (old links keep working), a stable hash for any other id."""
    try:
        raw = UUID(str(business_id)).bytes
    except ValueError:
        raw = hashlib.sha256(f"public-business:{business_id}".encode()).digest()[:18]
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def resolve_entry(token: str, active: Iterable[str]) -> str:
    found = [b for b in active if business_token(b) == str(token or "").strip()]
    if len(found) != 1:
        raise LookupError("public business entry is unavailable")
    return found[0]


def entry_url(*, public_base_url: str, business_id: str) -> str:
    base = str(public_base_url or "").strip().rstrip("/")
    if not base.startswith("https://") or " " in base:
        raise ValueError("public_base_url must be HTTPS")
    return f"{base}{PATH}/{business_token(business_id)}"


def clean_form(form: Mapping[str, object]) -> dict[str, str]:
    """Bounded, normalized fields; a missing name, contact or consent is refused before any decision."""
    out = {k: " ".join(str(form.get(k) or "").replace("\x00", " ").split()) for k in FIELDS}
    if any(len(out[k]) > limit for k, limit in FIELDS.items()) or not out["name"]:
        raise ValueError("Проверьте имя, e-mail или телефон.")
    if str(form.get("consent") or "").strip().lower() not in {"yes", "1", "true", "on"}:
        raise ValueError("Нужно подтвердить согласие на обработку данных.")
    contacts(out)
    return out


def contacts(form: Mapping[str, str]) -> list[tuple[str, str]]:
    try:
        found = [normalize_customer_subject(k, form[k]) for k in ("email", "phone") if form.get(k)]
    except ValueError as exc:
        raise ValueError("Проверьте имя, e-mail или телефон.") from exc
    if not found or any(ch == "email" and not all(s.partition("@")[::2]) for ch, s in found):
        raise ValueError("Проверьте имя, e-mail или телефон.")
    return found


def submission_key(business_id: str, form: Mapping[str, str]) -> str:
    channel, subject = contacts(form)[0]
    return "website-form:" + hashlib.sha256(f"{business_id}:{channel}:{subject}".encode()).hexdigest()


def capture_lead(sales_payloads: list[dict[str, Any]], *, business_id: str, form: Mapping[str, str],
                 find_customer: Callable[[str, str], str | None], ensure_customer: Callable[..., str]) -> dict[str, Any] | None:
    """Canonical customer + one replay-safe inbound lead; contacts of two different customers are never merged."""
    key = submission_key(business_id, form)
    if any(p.get("dedupe_key") == key for p in sales_payloads):
        return None
    idents = contacts(form)
    matched = {cid for ch, s in idents if (cid := find_customer(ch, s))}
    if len(matched) > 1:
        raise PermissionError("submitted contacts belong to different customers")
    customer_id = next(iter(matched), None)
    for ch, s in idents:
        customer_id = ensure_customer(channel=ch, external_subject=s, display_name=form["name"], customer_id=customer_id)
    return {"step": "lead_inbound", "lead_id": stable_id("lead", key), "name": form["name"][:80], "source": "website",
            "surface": "public_business_entry", "customer_id": customer_id, "dedupe_key": key, "consent_version": CONSENT_VERSION,
            "origin": form.get("source") or "business_page", "campaign_ref": form.get("campaign_ref") or ""}


def public_web_base() -> str:
    """Address of the web entrance served by the bot process; "" when it is switched off, so no link leads nowhere."""
    from config.env_flags import env_bool, env_str

    base = env_str("PUBLIC_BASE_URL", "").strip().rstrip("/")
    return base if env_bool("BAI_PUBLIC_WEB_ENABLED", False) and base.startswith("https://") else ""


def page(title: str, body: str) -> str:
    return ("<!doctype html><html lang=ru><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{escape(title)}</title><style>*{{box-sizing:border-box}}body{{font-family:system-ui,sans-serif;max-width:720px;margin:40px auto;"
            "padding:0 18px;line-height:1.5;color:#172033}.card{border:1px solid #ddd;border-radius:18px;padding:28px}label{display:block;margin-top:12px}"
            "input,button,.go{display:block;width:100%;padding:13px;margin:7px 0;font-size:16px}button,.go{font-weight:700;cursor:pointer;text-align:center;"
            "background:#1f55e5;color:#fff;border:0;border-radius:12px;text-decoration:none}.check input{display:inline;width:auto;margin-right:8px}"
            f".hp{{position:absolute;left:-10000px}}</style></head><body><main class=card>{body}</main></body></html>")


def form_page(name: str, *, activity: str = "", source: str = "", campaign_ref: str = "", error: str = "") -> str:
    hidden = "".join(f"<input type=hidden name={k} value='{escape(v[:FIELDS[k]], quote=True)}'>" for k, v in (("source", source), ("campaign_ref", campaign_ref)))
    return page(name, f"<h1>{escape(name)}</h1>" + (f"<p>{escape(activity)}</p>" if activity else "")
                + "<p>Оставьте контакты — заявка попадёт прямо к этому бизнесу.</p>" + (f"<p role=alert><b>{escape(error)}</b></p>" if error else "")
                + "<form method=post><label for=n>Имя</label><input id=n name=name maxlength=200 required autocomplete=name>"
                "<label for=e>E-mail</label><input id=e name=email maxlength=320 type=email autocomplete=email>"
                "<label for=p>Телефон</label><input id=p name=phone maxlength=40 autocomplete=tel placeholder='Можно вместо e-mail'>"
                "<div class=hp aria-hidden=true><input name=company tabindex=-1 autocomplete=off></div>"
                f"<label class=check><input type=checkbox name=consent value=yes required>{CONSENT_TEXT}</label>{hidden}"
                "<button type=submit>Отправить заявку</button></form>")


__all__ = ["CANON_PUBLIC_BUSINESS_ENTRY", "DAILY_LEAD_LIMIT", "PATH", "business_token", "capture_lead", "clean_form", "entry_url", "form_page", "page",
           "resolve_entry", "submission_key"]

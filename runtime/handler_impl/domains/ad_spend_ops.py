"""Owner advertising spend, business retirement and paid video ops of event_series@v1 (split from public_event_ops).

DecisionCore decides, the owner consents to exact terms, and only the executor effect reaches a provider.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

from application.business_flows import ad_spend_guard as sg
from application.business_flows import visual_creatives as vc
from runtime.handler_impl.domains.public_event_ops import _ids, _parts


class _ExecutorAdProvider:
    """AdProviderPort-shaped adapter over the executor effect. Credentials live in the executor transport (env:/vault:
    refs resolved there); nothing here ever sees a token. A dry run maps to ProviderReadError/{"dry_run": True}."""

    def __init__(self, effects: Any, body: dict[str, Any], env: Any, ad_ids: Any = None) -> None:
        self._fx, self._body, self._env, self._ad_ids = effects, body, env, ad_ids or (lambda campaign_id: [])

    def _act(self, action: str, params: dict[str, Any], key: str = "") -> dict[str, Any]:
        return self._fx.ad_provider_action(**_ids(self._body, self._env), user_id=str(self._body["user_id"]), action=action,
                                           params={"business_id": str(self._body.get("business_id") or ""), **params}, idempotency_key=key)

    def _checked(self, out: dict[str, Any]) -> dict[str, Any]:

        if not isinstance(out, dict):
            out = {}
        if out.get("status") == "dry_run":
            raise sg.ProviderReadError("provider_dry_run")
        if not out.get("ok"):
            reason = out.get("error") or (out.get("result") or {}).get("error")
            if out.get("status") in {"unconfigured", "refused"}:  # never retried: nothing was sent
                raise sg.SpendInvariantViolation(str(reason or out.get("status")))
            raise sg.ProviderReadError(str(reason or "provider_error")[:60])
        return dict(out.get("result") or {})

    def refresh(self, bundle: Any) -> dict[str, str]:
        return dict(bundle)

    def read_budget(self, access_token: str, *, campaign_id: str, report_date: str, now: Any) -> Any:

        r = self._checked(self._act("read_budget", {"campaign_id": campaign_id, "report_date": report_date}))
        names = ("external_account_id", "external_campaign_id", "currency", "strategy", "report_date")
        try:
            amounts = {k: r[k] for k in ("available_budget_minor", "spent_today_minor")} | {"minimum_weekly_micros": r.get("minimum_weekly_micros", 0)}
            if any(type(v) is not int or v < 0 for v in amounts.values()):
                raise ValueError("provider_amount_invalid")
            return sg.BudgetReadout(**{k: str(r[k]) for k in names}, **amounts, launch_eligible=r.get("launch_eligible", True) is True)
        except (KeyError, TypeError, ValueError) as exc:
            raise sg.ProviderReadError("provider_readout_invalid") from exc

    def list_campaigns(self) -> list[dict[str, str]]:

        return sg.cabinet_rows(self._checked(self._act("list_campaigns", {})))

    def _mutate(self, action: str, params: dict[str, Any], key: str) -> dict[str, Any]:
        out = self._act(action, params, key)
        return {"dry_run": True, "action": action} if out.get("status") == "dry_run" else self._checked(out)

    def configure_budget(self, access_token: str, *, campaign_id: str, hard_cap_minor: int, daily_cap_minor: int,
                         idempotency_key: str) -> dict[str, Any]:
        return self._mutate("configure_budget", {"campaign_id": campaign_id, "hard_cap_minor": hard_cap_minor,
                                                 "daily_cap_minor": daily_cap_minor}, idempotency_key)

    def moderate_ad(self, access_token: str, *, campaign_id: str, idempotency_key: str) -> dict[str, Any]:
        return self._mutate("moderate_ad", {"campaign_id": campaign_id, "ad_ids": self._ad_ids(campaign_id)}, idempotency_key)

    def suspend_ad(self, access_token: str, *, campaign_id: str, idempotency_key: str) -> dict[str, Any]:
        return self._mutate("suspend_ad", {"campaign_id": campaign_id, "ad_ids": self._ad_ids(campaign_id)}, idempotency_key)


def _spend_process(payloads, provider, tz, now, put, text, pre=(), save=None):
    """Run due queue operations (at most 4 per call); every provider mutation is gated by executor flags.

    ``pre`` (consent, revocation, queued work) is durable before the provider is touched: a failed or interrupted
    call leaves the operation in the queue, so the next ``spend_process``/``spend_guard`` run retries it."""

    if pre and save is not None:
        save(list(pre))
        payloads, pre = [*payloads, *pre], ()
    recorded: list[dict[str, Any]] = list(pre)
    for _ in range(4):
        fs = sg.process_one_operation([*payloads, *recorded], provider, {"access_token": "executor"}, tz=tz, now=now)
        if not fs:
            break
        recorded += fs
    done_ops = [f for f in recorded if f["step"] == "ad_spend_op_completed"]
    failed = [f for f in recorded if f["step"] == "ad_spend_op_failed"]
    note = ("⏳ Очередь пуста." if not (recorded[len(pre):]) else
            ("🔒 Провайдер в пробном режиме (флаги выключены): ничего не отправлено и не потрачено."
             if any((f.get("evidence") or {}).get("dry_run") for f in done_ops) else
             f"✅ Выполнено операций: {len(done_ops)}." if done_ops and not failed else
             "⚠️ Операция не выполнена: " + ", ".join(sorted({str(f.get("code")) for f in failed})) + ". Ничего не потрачено сверх проверенных лимитов."))
    return put((text + "\n" if text else "") + note, recorded)


def spend_op(op: str, arg: str, *, body: dict[str, Any], effects: Any, env: Any, payloads: list[dict[str, Any]], put: Any,
             now_ms: int, facts: Any = None) -> Any:
    """Owner-only spend / retire / video ops. All OFF by default; DecisionCore decides, only the executor acts."""
    import uuid

    from application.business_flows import ad_proposals as ap
    from application.business_flows import admin as ad
    from application.business_flows import event_consent as ecn
    from application.business_flows import public_events as pe

    now = datetime.fromtimestamp(now_ms / 1000, tz=UTC)
    business_id = str(body.get("business_id") or body["tenant_id"])
    provider = _ExecutorAdProvider(effects, body, env, facts and (lambda campaign_id: ap.published_ad_ids(
        facts("business_admin@v1"), business_id=str(body.get("business_id") or ""), campaign_id=campaign_id)))
    archived = ad.is_archived(payloads)
    auths = sg.authorizations_replay([p for p in payloads if p.get("business_id") == business_id])

    def auth_of(token: str) -> Any:
        base = auths.get(token.strip())
        if base is None:
            raise ValueError("разрешение не найдено: /ad_spend_status")
        return sg.with_status(payloads, base)

    def save(fs: list[dict[str, Any]]) -> None:
        scope = str(body.get("business_id") or "")
        receipt = effects.track_event(**{k: v for k, v in _ids(body, env).items() if k != "tenant_id"}, user_id=str(body["user_id"]),
                                      event_type="event_series@v1", payload={"step": "batch", "facts": fs, "tenant_id": body["tenant_id"],
                                                                             "user_id": body["user_id"], "business_id": scope})
        if not (receipt or {}).get("ok"):
            raise sg.SpendInvariantViolation("решение не записано, провайдер не вызывался")

    def refuse_if_archived() -> None:
        if archived:
            raise ValueError("бизнес в архиве: расходы на рекламу запрещены (вернуть: /business_restore)")

    def stops(reason: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for a in auths.values():
            out += sg.revoke_consent(payloads, a, actor_member_id=str(body["user_id"]), now=now) if \
                sg.consent_status(payloads, a) in {"launching", "active", "stopping"} else []
        return [{**f, "reason": reason} if f["step"] == "ad_spend_stop_queued" else f for f in out]

    if op == "spend_sync":
        # One read-only executor op: main's P4-2 cabinet refresh (campaigns + statuses + sync time or access
        # error) and P3-38 confirmed spend readouts per active authorization. Both default OFF.
        from config.env_flags import env_bool

        confirmed = env_bool("BAI_CONFIRMED_AD_SPEND_ENABLED", False)
        if not sg.cabinet_refresh_enabled() and not confirmed:
            return put("Чтение рекламного кабинета выключено.", [])
        if not str(body.get("business_id") or "").strip():
            return put("Выберите бизнес для чтения рекламного кабинета.", [])
        out, lines = [], []
        if sg.cabinet_refresh_enabled():
            try:
                rows = provider.list_campaigns()
                out.append(sg.cabinet_fact(business_id=business_id, at=now, rows=rows))
                lines.append(f"🔄 Кабинет обновлён: кампаний {len(rows)}.")
            except (sg.ProviderReadError, sg.SpendInvariantViolation) as exc:
                code = str(getattr(exc, "code", "") or exc)[:60]
                out.append(sg.cabinet_fact(business_id=business_id, at=now, reason=code))
                lines.append("⛔ Не удалось обновить рекламный кабинет.")
        if confirmed:  # P3-38: confirmed ad spend = cabinet readout via the executor provider
            tz, seen, failed = sg.report_timezone(), [], set()
            day = sg.provider_report_date(now, tz)
            for base in auths.values():
                auth = sg.with_status(payloads, base)
                if auth.status not in sg.OBSERVABLE:
                    continue
                try:
                    readout = provider.read_budget("executor", campaign_id=auth.external_campaign_id, report_date=day, now=now)
                    seen.append(sg.observe_spend(auth, readout, decision_id=str(env.decision.decision_id), report_date=day, now=now))
                except (sg.ProviderReadError, sg.SpendInvariantViolation) as exc:
                    failed.add(str(getattr(exc, "code", "") or exc)[:60])
                    out.append(sg.observe_spend(auth, None, decision_id=str(env.decision.decision_id), report_date=day, now=now))
            lines.append((f"📊 Расход из кабинета записан по кампаниям: {len(seen)}." if seen else "ℹ️ Подтверждённых данных из кабинета нет.")
                         + (" Не прочитано: " + ", ".join(sorted(failed)) if failed else ""))
            out += seen
        return put("\n".join(lines), out)
    if op == "spend_status":
        rows = sg.consent_view(payloads, auths.values())
        return put("💳 Разрешения на рекламу:\n" + ("\n".join(
            f"• {r['authorization_id']}: {r['status']}, лимит {r['hard_cap_minor']}/день {r['daily_cap_minor']} {r['currency']}"
            for r in rows) or "Пока нет. Подготовить: /ad_spend_prepare") + ("\n📦 Бизнес в архиве." if archived else ""), [])
    if op == "goal_preview":  # connection | campaign
        conn, camp = _parts(arg, 2)[:2]
        pv = sg.preview_goal_spend(provider, {"access_token": "executor"}, connection_id=conn, campaign_id=camp, now=now,
                                   tz=sg.report_timezone())
        return put(f"🎯 Предпросмотр (ничего не запущено): жёсткий лимит {pv.recommended_hard_cap_minor}, в день "
                   f"{pv.recommended_daily_cap_minor} {pv.currency} (доступно {pv.available_budget_minor}).", [])
    if op == "spend_prepare":  # connection | account | campaign | hard | daily | minutes
        refuse_if_archived()
        conn, acct, camp, hard, daily, mins = _parts(arg, 6)[:6]
        tz = sg.report_timezone()
        auth, fact = sg.prepare_authorization(
            provider, {"access_token": "executor"}, business_id=business_id, connection_id=conn, external_account_id=acct,
            external_campaign_id=camp, hard_cap_minor=int(hard), daily_cap_minor=int(daily),
            expires_at=now + timedelta(minutes=max(1, min(int(mins), 5))), report_date=sg.provider_report_date(now, tz),
            tz=tz, now=now)
        ask = sg.request_consent(payloads, auth, now=now)
        return put(f"💳 Разрешение {auth.authorization_id} подготовлено: до {auth.hard_cap_minor} (в день {auth.daily_cap_minor}) "
                   f"{auth.currency}, действует до {auth.expires_at:%H:%M} UTC. Деньги НЕ потрачены.\n"
                   f"Подтвердить именно эти условия: /ad_spend_consent {auth.authorization_id} | {ask['terms_hash'][:16]}", [fact, ask])
    if op == "spend_consent":  # authorization | terms_hash_prefix
        refuse_if_archived()
        token, prefix = _parts(arg, 2)[:2]
        auth, shown = auth_of(token), next((f for f in payloads if f.get("step") == "ad_spend_consent_requested"
                                            and f.get("authorization_id") == token.strip()), None)
        if shown is None or len(prefix) < 12 or not str(shown["terms_hash"]).startswith(prefix):
            raise ValueError("хэш условий не совпал: подтверждайте ровно показанные условия")
        fact = sg.grant_consent(payloads, auth, expected_terms_hash=shown["terms_hash"],
                                expected_snapshot_hash=shown["snapshot_hash"], receipt_id=str(env.decision.decision_id), now=now)
        return put(f"✅ Согласие записано. Запуск — отдельным шагом: /ad_spend_launch {auth.authorization_id}", [fact])
    if op == "spend_launch":
        refuse_if_archived()
        auth = auth_of(arg)
        fact = sg.launch_or_dry_run(payloads, auth, now=now)
        if fact["step"] == "ad_spend_launch_dry_run":
            return put(sg.launch_message("dry_run"), [fact])
        return _spend_process(payloads, provider, sg.report_timezone(), now, put,
                              sg.launch_message("queued", sg.op_id(auth.authorization_id, "launch")), pre=[fact], save=save)
    if op == "spend_stop":  # always allowed, also when archived
        auth = auth_of(arg)
        fs = [] if auth.status in {"stopped", "failed"} else sg.revoke_consent(
            payloads, auth, actor_member_id=str(body["user_id"]), now=now)
        if not fs:
            return put("ℹ️ Разрешение уже отозвано.", [])
        return _spend_process(payloads, provider, sg.report_timezone(), now, put, "🛑 Разрешение отозвано.", pre=fs, save=save) \
            if any(f["step"] == "ad_spend_stop_queued" for f in fs) else put("🛑 Разрешение отозвано.", fs)
    if op in {"spend_process", "spend_guard"}:
        tz, stopped = sg.report_timezone(), []
        if op == "spend_guard":  # every live authorization is re-read; any doubt queues a stop
            def snapshot(a: Any) -> Any:
                day = sg.provider_report_date(now, tz)
                return sg.snapshot_of(provider.read_budget("executor", campaign_id=a.external_campaign_id, report_date=day, now=now),
                                      connection_id=a.connection_id, captured_at=now)
            stopped = sg.sweep([sg.with_status(payloads, a) for a in auths.values()], snapshot, tz=tz, now=now).facts
        return _spend_process(payloads, provider, tz, now, put, f"🛡 Остановлено проверкой лимитов: {len(stopped)}." if stopped else "",
                              pre=stopped, save=save)
    if op in {"retire", "retire_confirm", "retire_cancel", "restore"}:
        if op == "retire":
            name = arg.strip() or ad.replay(payloads).settings.get("business_name", "") or business_id
            fact, code = ad.retire_request(payloads, name=name, nonce=uuid.uuid4().hex[:8], now=now)
            return put(ad.retire_confirm_text(name, code), [fact])
        if op == "retire_confirm":
            fact = ad.retire_confirm(payloads, code=arg.strip(), now=now)
            if fact is None:
                return put("ℹ️ Бизнес уже в архиве.", [])
            if fact["step"] == "business_retire_dry_run":
                return put(ad.retire_result_text(ad.retire_status(payloads, now)["name"], dry_run=True), [fact])
            text = ad.retire_result_text(ad.retire_status(payloads, now)["name"], dry_run=False)
            stp = stops("business_archived")
            if not stp:
                return put(text, [fact])
            return _spend_process(payloads, provider, sg.report_timezone(), now, put,
                                  text + "\n🛑 Рекламные разрешения отозваны.", pre=[fact, *stp], save=save)
        fact = (ad.retire_cancel if op == "retire_cancel" else ad.business_restore)(payloads, now)
        if fact is None:
            return put("ℹ️ Нечего менять.", [])
        return put("↩️ Закрытие отменено." if op == "retire_cancel" else "📦➡️ Бизнес возвращён из архива, данные целы.", [fact])
    if op == "event_ads":  # slug
        b = pe.replay(payloads)
        ev = pe.by_slug(b, arg.strip())
        url = ecn.registration_url(public_base_url=os.environ.get("PUBLIC_BASE_URL", ""), public_slug=ev.slug, source="ads",
                                   campaign_ref=ev.slug[:40])
        return put(sg.event_promotion_message(ev.title, url), [])
    if op == "video":  # event | description
        refuse_if_archived()
        ev, prompt = _parts(arg, 2)[:2]
        frozen = vc.freeze_video_payload(request=prompt, brand_context=f"событие {ev}", preferred_provider="yandexart_motion")
        key = vc.video_idempotency_key(business_id, frozen)
        if (prior := vc.video_already_requested(payloads, key)) is not None:
            return put(f"ℹ️ Ролик уже заказан (задание {prior['job_id'] or '—'}): повторно не отправляю.", [])

        class _Video(vc.VideoProviderPort):
            def submit(self, *, prompt, aspect_ratio, duration_seconds, preferred_provider, idempotency_key):  # noqa: ANN001
                out = effects.generate_visual_creative(**_ids(body, env), user_id=str(body["user_id"]), kind="video",
                                                       prompt=prompt, aspect_ratio=aspect_ratio, duration_seconds=duration_seconds,
                                                       preferred_provider=preferred_provider, wait_seconds=0)
                job = out.get("job") or {}
                return {"ok": bool(out.get("ok")), "status": str(out.get("status") or job.get("status") or ""),
                        "job_id": str(job.get("id") or ""), "reason": str(out.get("reason") or "")}

        out = vc.create_video_from_frozen_payload(provider_payload_json=frozen, scope_id=business_id, idempotency_key=key,
                                                  provider=_Video())
        fact = vc.video_requested_fact(business_id, frozen, out, now_ms=now_ms)
        return put(f"🔒 Видео выключено ({vc.VIDEO_ENV}): записано как пробный запуск, провайдер не вызывался." if fact["dry_run"]
                   else f"🎬 Ролик заказан (российский провайдер), задание {out.get('job_id') or '—'}.", [fact])
    raise ValueError("unknown op")


__all__ = ["spend_op"]

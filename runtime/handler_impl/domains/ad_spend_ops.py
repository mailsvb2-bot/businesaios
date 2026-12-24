"""Owner advertising spend, business retirement and paid video ops of event_series@v1 (split from public_event_ops).

DecisionCore decides, the owner consents to exact terms, and only the executor effect reaches a provider.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from functools import partial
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


def _spend_process(provider, tz, now, put, text, *, pre, save, reread, lease):
    """Run due queue operations (at most 4 per call); every provider mutation is gated by executor flags.

    ``pre`` (consent, revocation, queued work) is durable before the provider is touched: a failed or interrupted
    call leaves the operation in the queue, so the next ``spend_process``/``spend_guard`` run retries it. The bot and
    the web API may act at once, so the queue is read and the outcome recorded under one lease per business."""

    if pre:
        save(list(pre))

    def step(recorded):
        return sg.process_one_operation([*reread(), *recorded], provider, {"access_token": "executor"}, tz=tz, now=now)

    with lease() as held:
        if not held:
            return put((text + "\n" if text else "") + "⏳ Предыдущая операция с рекламой ещё выполняется. Запрос в очереди.", [])
        recorded: list[dict[str, Any]] = []
        for _ in range(4):
            fs = step(recorded)
            if not fs:
                break
            recorded += fs
        done_ops = [f for f in recorded if f["step"] == "ad_spend_op_completed"]
        failed = [f for f in recorded if f["step"] == "ad_spend_op_failed"]
        note = ("⏳ Очередь пуста." if not recorded else
                ("🔒 Провайдер в пробном режиме (флаги выключены): ничего не отправлено и не потрачено."
                 if any((f.get("evidence") or {}).get("dry_run") for f in done_ops) else
                 f"✅ Выполнено операций: {len(done_ops)}." if done_ops and not failed else
                 "⚠️ Операция не выполнена: " + ", ".join(sorted({str(f.get("code")) for f in failed})) + ". Ничего не потрачено сверх проверенных лимитов."))
        out = put((text + "\n" if text else "") + note, recorded)
        for _ in range(4):  # a stop queued while the launch was running is carried out before anyone else may act
            if not recorded or not (late := step(())):
                break
            save(late)
        return out


def spend_op(op: str, arg: str, *, body: dict[str, Any], effects: Any, env: Any, payloads: list[dict[str, Any]], put: Any,
             now_ms: int, facts: Any = None, event_store: Any = None, reread: Any = None) -> Any:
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

    def queue() -> list[dict[str, Any]]:
        """The queue of this business only: its provider account must never touch another business's campaign."""
        rows = reread()
        own = sg.authorizations_replay([p for p in rows if p.get("business_id") == business_id])
        return [p for p in rows if not p.get("authorization_id") or str(p["authorization_id"]) in own]

    process = partial(_spend_process, provider, save=save, reread=queue, lease=lambda: sg.provider_lease(
        event_store, tenant_id=str(body["tenant_id"]), business_id=business_id, holder=str(env.decision.decision_id),
        wait_seconds=3 if op == "spend_stop" else 0))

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
        return process(sg.report_timezone(), now, put,
                              sg.launch_message("queued", sg.op_id(auth.authorization_id, "launch")), pre=[fact])
    if op == "spend_stop":  # always allowed, also when archived
        auth = auth_of(arg)
        fs = [] if auth.status in {"stopped", "failed"} else sg.revoke_consent(
            payloads, auth, actor_member_id=str(body["user_id"]), now=now)
        if not fs:
            return put("ℹ️ Разрешение уже отозвано.", [])
        return process(sg.report_timezone(), now, put, "🛑 Разрешение отозвано.", pre=fs) \
            if any(f["step"] == "ad_spend_stop_queued" for f in fs) else put("🛑 Разрешение отозвано.", fs)
    if op in {"spend_process", "spend_guard"}:
        tz, stopped = sg.report_timezone(), []
        if op == "spend_guard":  # every live authorization is re-read; any doubt queues a stop
            def snapshot(a: Any) -> Any:
                day = sg.provider_report_date(now, tz)
                return sg.snapshot_of(provider.read_budget("executor", campaign_id=a.external_campaign_id, report_date=day, now=now),
                                      connection_id=a.connection_id, captured_at=now)
            stopped = sg.sweep([sg.with_status(payloads, a) for a in auths.values()], snapshot, tz=tz, now=now).facts
        return process(tz, now, put, f"🛡 Остановлено проверкой лимитов: {len(stopped)}." if stopped else "",
                              pre=stopped)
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
            return process(sg.report_timezone(), now, put,
                                  text + "\n🛑 Рекламные разрешения отозваны.", pre=[fact, *stp])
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


def _ad_file(body, effects, env, source, own_facts):
    """Stage the picture or clip for the cabinet: the attached file, a finished studio image, a layout or an ordered clip."""
    from runtime.handler_impl.domains.public_event_ops import _poll_job
    from runtime.handler_impl.domains.user_ops import store_owner_media

    business, member = str(body["business_id"]), str(body["user_id"])
    if body.get("attachment"):
        return store_owner_media(body, effects, env, business_id=business, attachment=body["attachment"], target="ads")
    word, _, ref = source.partition(":")
    if word not in {"gen", "layout", "video"} or not ref:
        return None
    from application.business_flows import ad_media as am
    from application.business_flows import event_series as es

    facts = es.expand(own_facts())
    extra: dict[str, Any] = {}
    if word == "gen":
        job_id = vc.gen_get(vc.gen_replay(facts), member, ref).source_job_id
    elif word == "layout":
        project = am.get_project(am.eap_replay(facts), member, ref)
        job_id, extra = project.source_job_id, {"render_preview": (project, "square")}
    else:
        job_id = next((str(p.get("job_id")) for p in facts if p.get("job_id") == ref and p.get("step") == "video_generation_requested" and not p.get("dry_run")), "")
    kind = "video" if word == "video" else "image"
    job = _poll_job(effects, body, env, job_id, kind)
    if job["status"] != "succeeded" or not job["asset_ready"]:
        raise ValueError("файл ещё не готов: повторите позже")
    return store_owner_media(body, effects, env, business_id=business, visual_job_id=job_id, visual_kind=kind, target="ads", **extra)


def _direct_ad_op(body, effects, env, drafts, approvals, op, arg, context=lambda: ([], []), visuals=list):
    """Route cabinet reads and writes through the existing guarded ads runtime."""
    from application.business_flows import ad_proposals as ap
    from application.business_flows.projection import stable_id

    business = str(body.get("business_id") or "").strip()
    if not business:
        return "Выберите бизнес: кабинет Директа привязан к конкретному бизнесу.", None

    def act(action, params, key=""):
        return dict(effects.ad_provider_action(
            decision_id=str(env.decision.decision_id), correlation_id=str(env.decision.correlation_id),
            tenant_id=str(body["tenant_id"]), user_id=str(body["user_id"]), action=action,
            params={"business_id": business, **params}, idempotency_key=key) or {})

    def read(action, params, key=""):
        out = act(action, params, key)
        if out.get("status") == "dry_run":
            raise LookupError("провайдер рекламы в режиме без сети (BAI_AD_SPEND_PROVIDER_ENABLED выключен)")
        if not out.get("ok") or not (out.get("result") or {}).get("ok"):
            raise LookupError(f"нет доступа к кабинету: {(out.get('result') or {}).get('error') or out.get('error') or out.get('status')}")
        return dict(out["result"])

    try:
        if op == "ad_targets":  # "" -> campaigns ; "account | campaign_id" -> its ad groups
            parts = [x.strip() for x in arg.split("|")] if arg.strip() else []
            if not parts:
                rows = read("list_campaigns", {})["campaigns"]
                return ("🗂 Кампании кабинета:\n" + "\n".join(f"• {r['account_id']} | {r['campaign_id']} — {r['name']} ({r['state']}/{r['status']})"
                                                         for r in rows) + "\nГруппы: /ad_targets логин | ID кампании",
                        {"step": "ad_cabinet_campaigns", "business_id": business, "campaigns": rows})
            if len(parts) != 2 or not parts[1].isdecimal():
                raise ValueError("формат: /ad_targets логин | ID кампании")
            groups = read("list_ad_groups", {"account_id": parts[0], "campaign_id": parts[1]})["ad_groups"]
            return ("🗂 Группы кампании:\n" + "\n".join(f"• {g['ad_group_id']} — {g['name']} ({g['status']})" for g in groups)
                    + "\nВыбрать: /ad_target N | логин | ID кампании | ID группы",
                    {"step": "ad_cabinet_groups", "business_id": business, "account_id": parts[0], "campaign_id": parts[1], "ad_groups": groups})
        if op == "ad_campaign":
            from datetime import UTC, datetime, timedelta
            request = ap.campaign_request(arg, business_id=business, start_date=(datetime.now(UTC) + timedelta(hours=3)).date().isoformat())
            made = read("create_campaign", request, key=stable_id("adcamp", business, request["account_id"], request["name"]))
            where = f"{made['account_id']} | {made['campaign_id']} | {made['ad_group_id']}"
            return (f"🗂 Кампания «{made['name']}» готова. Показы выключены, деньги не тратятся.\nВыбрать: /ad_target N | {where}",
                    {"step": "ad_managed_campaign", "business_id": business, **{k: made[k] for k in ("account_id", "campaign_id", "ad_group_id", "name")}})
        if op == "ad_target":
            parts = [x.strip() for x in arg.split("|")]
            groups = read("list_ad_groups", {"account_id": parts[1], "campaign_id": parts[2]})["ad_groups"] if len(parts) == 4 and parts[2].isdecimal() else []
            return "🎯 Кампания и группа выбраны и подтверждены кабинетом.", ap.target_fact(drafts, arg, groups)
        if op == "ad_report":  # [7|30] days of real cabinet numbers
            from datetime import UTC, datetime, timedelta

            from application.business_flows import ad_analytics as aa

            managed, leads = context()
            plan = aa.report_plan(drafts, managed)

            def cabinet(account, by, ids, start, end, currency_campaign):
                return read("performance_report", {"account_id": account, "by": by, "ids": ids, "date_from": start, "date_to": end,
                                                   "currency_campaign_id": currency_campaign})
            days = int(arg) if arg in {"7", "30"} else 30
            return aa.cabinet_report(plan, leads, cabinet, days=days, today=(datetime.now(UTC) + timedelta(hours=3)).date()), None
        if op == "ad_video":  # КОД | sha256 (staged clip) -> upload; repeat /ad_video КОД -> attach once converted
            ref, sha = ([x.strip() for x in arg.split("|")] + [""])[:2]
            d, video = ap.by_ref(drafts, ref), None
            if d.target is None:
                raise ValueError("сначала выберите кампанию и группу: /ad_target")
            if staged := _ad_file(body, effects, env, sha, visuals):
                sha = staged["sha256"]
            video = d.video if d.video and d.video["sha256"] and sha in {"", d.video["sha256"]} else None
            if video is None:
                if not sha:
                    raise ValueError("пришлите ролик с подписью /ad_video КОД или укажите готовый: /ad_video КОД | video:номер задания")
                video = {"sha256": sha, "account_id": d.target["account_id"],
                         **read("upload_video", {"account_id": d.target["account_id"], "sha256": sha}, key=f"advid:{sha}")}
            fact = {"step": "ad_video_checked", "draft_id": d.draft_id, **{k: str(video.get(k) or "") for k in ("sha256", "account_id", "video_id", "creative_id")}}
            ad_id = str((d.publication or {}).get("provider_object_id") or "")
            if not ad_id:
                return "🎬 Ролик загружен в кабинет. После публикации объявления повторите /ad_video " + d.draft_id, fact
            res = read("attach_video", {**{k: d.target[k] for k in ("account_id", "campaign_id")}, "ad_id": ad_id, "video_id": fact["video_id"],
                                        "creative_id": fact["creative_id"]}, key=stable_id("advideo", d.draft_id, fact["video_id"]))
            fact |= {"creative_id": str(res.get("creative_id") or ""), "attached": res["attached"] is True}
            return ("🎬 Ролик прикреплён к объявлению, кабинет подтвердил." if fact["attached"] else
                    f"⏳ Яндекс ещё обрабатывает ролик. Повторите /ad_video {d.draft_id}"), fact
        if op == "ad_creative":  # N + picture | N | gen:заявка | N | layout:проект | N | sha256 | content_type (staged through the web page)
            ref, sha, ctype = ([x.strip() for x in arg.split("|")] + ["", ""])[:3]
            d = ap.by_ref(drafts, ref)
            if d.target is None:
                raise ValueError("сначала выберите кампанию и группу: /ad_target")
            if staged := _ad_file(body, effects, env, sha, visuals):
                sha, ctype = staged["sha256"], staged["content_type"]
            if not sha:
                raise ValueError("пришлите картинку с подписью /ad_creative КОД или укажите готовую: /ad_creative КОД | gen:заявка")
            res = read("upload_image", {"account_id": d.target["account_id"], "sha256": sha}, key=f"adimg:{sha}")
            return "🖼 Изображение загружено в кабинет и подтверждено чтением.", ap.creative_fact(d, res, ctype)
        d = ap.by_ref(drafts, arg)
        key = stable_id("adpub", d.draft_id, d.approval_id)
        if op == "ad_publish":
            text, ch = ap.publish_decision(d, approvals, production_ready=True)  # per-connection readiness: gateway
            if not ch or ch.get("step") != "ad_publish_authorized":
                return text, ch
            text, pub = ap.publication_outcome(act("publish_ad", ap.publication_params(d, approvals, business_id=business), key))
            if pub["status"] in {"verified", "pending"}:  # the ad exists under this reservation
                return text, {**ch, "publication": pub}
            return text, {"step": "ad_publication_checked", "draft_id": d.draft_id, "publication": pub}
        oid = str((d.publication or {}).get("provider_object_id") or "")
        if not oid:
            return "Объявление ещё не создано в кабинете.", None
        res = dict(act("ad_status", {**ap.publication_params(d, approvals, business_id=business), "object_id": oid}, key).get("result") or {})
        pub = {"status": "verified" if res.get("verified") else str(res.get("status") or res.get("error") or "pending")[:40], "provider_object_id": oid}
        return f"📡 Статус в кабинете: {pub['status']}.", {"step": "ad_publication_checked", "draft_id": d.draft_id, "publication": pub}
    except (ValueError, LookupError, KeyError) as exc:
        return f"⚠️ {exc}", None


def _ads(body, done, st, op, arg, facts_, sl_replay=None, effects=None, env=None, flows=None, visuals=None):
    """Governed ad proposals (moved from business_catalog_ops next to _direct_ad_op, line cap): drafts, exact-cap consent via approvals, publish gated by connector truth."""
    from application.business_flows import ad_proposals as ap
    from interfaces.ads.registry import CONNECTORS
    from runtime.handler_impl.domains.business_catalog_ops import _creatives_text, _trials
    from runtime.platform.config.env_flags import env_str
    business = str(body.get("business_id") or "")
    drafts = ap.replay(facts_, business_id=business)
    if business and op == "ad_creative" and arg.startswith("layout:"):  # the layout already knows its draft
        from application.business_flows import ad_media as am
        from application.business_flows import event_series as es

        arg = f"{am.get_project(am.eap_replay(es.expand((visuals or list)())), str(body['user_id']), arg[7:]).publication_job_id} | {arg}"
    if business and op in {"ad_consent", "ad_edit", "ad_stats", "ad_target", "ad_creative", "ad_video", "ad_status", "ad_publish"} and arg.partition("|")[0].strip() not in drafts:
        raise ValueError("укажите код черновика из /ads")
    if op == "ad_draft":
        ch = ap.draft(arg, business_id=business)
        return done(
            f"📝 Черновик рекламы: {ch['draft_id']}. Дальше: /ad_consent {ch['draft_id']} | 5000 RUB", None if ch["draft_id"] in drafts else ch
        )
    if op == "ad_consent":
        floor = int(env_str("BUSINESAIOS_AD_MIN_WEEKLY_MINOR", "30000") or 30000)
        ch = ap.consent(drafts, arg, min_weekly_minor=floor)
        return done("🧾 Запрошено согласие владельца на кап. Решение: /approvals → /approve N", ch)
    if op == "ad_edit":
        ch = ap.edit_copy(drafts, arg)
        return done("✏️ Текст рекламы обновлён." if ch else "Без изменений.", ch)
    from application.business_flows import ad_analytics as aa
    from runtime.ads.connector_wiring import per_connection_readiness_enabled

    managed = [p for p in ap.business_facts(facts_, business) if p.get("step") == "ad_managed_campaign"]
    if (op in {"ad_targets", "ad_campaign", "ad_target", "ad_creative", "ad_video", "ad_report", "ad_status", "ad_publish"} and per_connection_readiness_enabled()
            and effects is not None and (op != "ad_report" or aa.report_plan(drafts, managed))):  # P4-1: Direct per-connection path in this same executor op
        return done(*_direct_ad_op(body, effects, env, drafts, st.approvals, op, arg, lambda: (managed, list(sl_replay().leads.values())), visuals or list))
    if op in {"ad_stats", "ad_report"}:
        if op == "ad_stats":
            return done("📈 Статистика записана. /ad_report", aa.record(drafts, arg))
        leads = list(sl_replay().leads.values())
        return done(aa.report(drafts, aa.replay(ap.business_facts(facts_, business)), leads, scoped=bool(business)))
    if op == "ad_creatives":  # advisory only: never changes provider budget/allocation
        return done(_creatives_text(arg))
    if op.startswith("ad_trial"):
        return done(*_trials(op, arg, ap.business_facts(facts_, business), flows))
    if op == "ad_publish":
        truth = CONNECTORS["yandex_direct"]
        ready = bool(truth["production_ready"]) and bool(truth["requires_human_approval"])
        text, ch = ap.publish_decision(ap.by_ref(drafts, arg), st.approvals, production_ready=ready)
        return done(text, ch)
    return done(ap.list_text(drafts, st.approvals, scoped=bool(business)))


__all__ = ["spend_op"]

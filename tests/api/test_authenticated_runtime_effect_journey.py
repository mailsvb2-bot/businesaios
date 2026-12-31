"""Isolated API->existing RuntimeExecutor proof; no network or financial action."""
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path


class _LocalASGIResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.text = body.decode("utf-8")

    def json(self):
        return json.loads(self.text)


class _LocalASGIClient:
    """Invoke the real ASGI application in its owning thread, with no network client."""
    def __init__(self, app):
        self.app = app

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def post(self, path, *, json, headers):
        import json as codec
        return await self._request("POST", path, codec.dumps(json).encode("utf-8"), headers)

    async def get(self, path, *, headers):
        return await self._request("GET", path, b"", headers)

    async def _request(self, method, path, payload, headers):
        from urllib.parse import urlsplit
        parsed = urlsplit(path)
        assert not parsed.scheme and not parsed.netloc
        request_sent = False
        completed = asyncio.Event()
        messages = []

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": payload, "more_body": False}
            await completed.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                completed.set()

        await self.app({
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": method, "scheme": "https", "path": parsed.path,
            "raw_path": parsed.path.encode("ascii"), "query_string": parsed.query.encode("ascii"), "root_path": "",
            "server": ("testserver", 443), "client": ("127.0.0.1", 1),
            "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                        (b"content-length", str(len(payload)).encode("ascii"))]
                       + [(key.lower().encode("ascii"), value.encode("ascii")) for key, value in headers.items()],
        }, receive, send)
        starts = [message for message in messages if message["type"] == "http.response.start"]
        bodies = [message for message in messages if message["type"] == "http.response.body"]
        assert len(starts) == 1 and bodies and completed.is_set()
        return _LocalASGIResponse(starts[0]["status"], b"".join(message.get("body", b"") for message in bodies))


def _clean_test_environment(data_dir):
    # Never inherit production DSNs, explicit store paths, provider tokens or config.
    env = {key: value for key, value in os.environ.items()
           if key in {"PATH", "LANG", "LC_ALL", "SYSTEMROOT", "TMP", "TEMP", "TMPDIR", "LD_LIBRARY_PATH"}}
    # Parent and child runtime processes in one proof share this store, not another proof's checkout.
    env["BUSINESAIOS_SAFETY_DATA_DIR"] = str(Path(data_dir).resolve() / "safety")
    return env


def test_authenticated_runtime_effect_journey(tmp_path):
    env = {**_clean_test_environment(tmp_path), "APP_ENV": "dev", "STORAGE_BACKEND": "sqlite", "DATA_DIR": str(tmp_path), "BUSINESAIOS_DATA_DIR": str(tmp_path),
           "BUSINESAIOS_HOME": str(tmp_path / "home"), "RUNTIME_DIR": str(tmp_path / "runtime"), "TENANT_ID": "tenant-a", "ENV": "dev",
           "RUN_MODE": "demo", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(tmp_path / "master.key"),
           "API_CONTROL_PLANE_API_KEY_PEPPER": "isolated-proof-pepper",
           "BUSINESAIOS_API_IDEMPOTENCY_PATH": str(tmp_path / "api-idem.db"),
           "BUSINESAIOS_API_KEY_STORE_PATH": str(tmp_path / "keys.json"),
           "BUSINESAIOS_TENANT_REGISTRY_PATH": str(tmp_path / "tenants.json"),
           "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    result = subprocess.run([sys.executable, __file__], env=env, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "AUTHENTICATED_RUNTIME_JOURNEY_VERIFIED" in result.stdout


def _run_isolated():

    from threading import get_ident

    from application.decisioning.authenticated_command import (
        AuthenticatedDecisionCommandBinding,
        authorize_authenticated_self_setting,
    )
    from bootstrap.boot_phases import boot_phase_20_keyring
    from bootstrap.system_boot_surface import build_system_boot_surface
    from core.users.read_model import user_settings
    from entrypoints.api.api_key_policy import PersistentApiKeyStore
    from governance.rbac_contract import RoleId
    from kernel.world_state import WorldStateV1
    from main import build_system
    from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store

    tenant = "tenant-a"
    actor = "operator-test"
    store, store_stack = build_canonical_ontology_event_store(None)
    try:
        _, executor, _, execution_store, _, stack, _ = build_system(event_store=store)
        try:
            assert execution_store is store
            owner_thread = get_ident()
            def world(context, payload):
                assert get_ident() == owner_thread, "borrowed runtime must remain on its owning thread"
                current = user_settings(store, tenant_id=context.tenant_id, user_id=context.actor_id)
                return WorldStateV1(schema_version=1, user={"id": context.actor_id, "settings": current},
                                    session={"source": "authenticated_api"}, product={}, economy={},
                                    timestamp_ms=int(time.time()*1000), tenant_id=context.tenant_id,
                                    user_id=context.actor_id, meta={"business_id": payload.get("business_id", "")})

            binding = AuthenticatedDecisionCommandBinding(keyring=boot_phase_20_keyring("dev"),
                world_state_provider=world, snapshot_store=executor._snapshot_store)
            keys = PersistentApiKeyStore(pepper="isolated-proof-pepper")
            _, key = keys.issue(tenant_id=tenant, subject=actor, actor_id=actor, roles=(RoleId.SYSTEM,))
            surface = build_system_boot_surface(
                shared_observability={"canonical_business_event_store": store},
                runtime_executor=executor, command_binding=binding,
                command_authority=authorize_authenticated_self_setting)
            assert surface.dependency_container.canonical_business_event_store() is store
            assert surface.dependency_container.worker_owned_action_dispatch is False
            import pytest

            signing_only = AuthenticatedDecisionCommandBinding(keyring=boot_phase_20_keyring("dev"))
            with pytest.raises(RuntimeError, match="runtime_command_owner_shared_store_binding_required"):
                build_system_boot_surface(shared_observability={"canonical_business_event_store":store},
                    runtime_executor=executor,command_binding=signing_only,command_authority=authorize_authenticated_self_setting)
            async def journey():
                async with _LocalASGIClient(surface.http_app) as client:
                    body = {"action_type": "set_user_setting@v1", "payload": {
                        "user_id": actor, "key": "timezone", "value": "Europe/Moscow"}}
                    def headers(action):
                        return {"x-api-key": key, "x-tenant-id": tenant, "x-action-id": action,
                                "x-idempotency-key": action}
                    assert user_settings(store, tenant_id=tenant, user_id=actor) == {}
                    first, concurrent_replay = await asyncio.gather(
                        client.post("/actions/execute", json=body, headers=headers("self-setting")),
                        client.post("/actions/execute", json=body, headers=headers("self-setting")),
                    )
                    assert concurrent_replay.json() == first.json()
                    assert first.status_code == 200 and first.json()["status"] == "verified", first.text
                    assert first.json()["details"]["effect_delivery"]["reconciliation"]["recovery_plan"]["recovery_action"] == "noop"
                    assert user_settings(store, tenant_id=tenant, user_id=actor) == {"timezone": "Europe/Moscow"}
                    replay = await client.post("/actions/execute", json=body, headers=headers("self-setting"))
                    assert replay.json() == first.json()
                    events = list(store.iter_events(tenant_id=tenant,start_ms=0,event_type="user_setting_set"))
                    assert len(events) == 1
                    body["payload"]["user_id"] = "other-actor"
                    denied = await client.post("/actions/execute", json=body, headers=headers("other-setting"))
                    assert denied.json()["status"] == "blocked" and denied.json()["reason"] == "authenticated_action_operation_not_authorized"
                    assert user_settings(store, tenant_id=tenant, user_id="other-actor") == {}
                    bad = await client.post("/actions/execute", json={"action_type":"pricing.publish_offer","payload":{}},headers=headers("unsupported"))
                    assert bad.status_code == 200 and bad.json()["status"] == "blocked"
            asyncio.run(journey())
            archived = executor._archive.get("api-command:tenant-a:self-setting")
            assert archived.decision.action == "set_user_setting@v1"
            assert executor._snapshot_store.get(archived.decision.snapshot_id) is not None
            assert executor._runtime_infra.ledger.verify_chain()
            print("AUTHENTICATED_RUNTIME_JOURNEY_VERIFIED")
        finally:
            stack.close()
    finally:
        if store_stack:
            store_stack.close()


if __name__ == "__main__":
    _run_isolated()


def test_full_boot_two_tenant_runtime_effects(tmp_path):
    env = {**_clean_test_environment(tmp_path), "APP_ENV": "dev", "STORAGE_BACKEND": "sqlite", "DATA_DIR": str(tmp_path), "BUSINESAIOS_DATA_DIR": str(tmp_path),
           "BUSINESAIOS_HOME": str(tmp_path / "home"), "RUNTIME_DIR": str(tmp_path / "runtime"), "TENANT_ID": "parent-tenant", "ENV": "dev",
           "RUN_MODE": "demo", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(tmp_path / "master.key"),
           "API_CONTROL_PLANE_API_KEY_PEPPER": "isolated-proof-pepper",
           "BUSINESAIOS_API_IDEMPOTENCY_PATH": str(tmp_path / "api-idem.db"),
           "BUSINESAIOS_API_KEY_STORE_PATH": str(tmp_path / "keys.json"),
           "BUSINESAIOS_TENANT_REGISTRY_PATH": str(tmp_path / "tenants.json"),
           "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    result = subprocess.run([sys.executable, "-c", "from tests.api.test_authenticated_runtime_effect_journey import _run_full_boot; _run_full_boot()"],
                            env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "FULL_BOOT_TENANT_RUNTIME_VERIFIED" in result.stdout


def _run_full_boot():
    os.environ["BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED"] = "1"
    os.environ["BAI_PROGRAM_LESSON_COMPLETION_ENABLED"] = "1"

    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from bootstrap.system_boot_surface import build_system_boot_surface
    from core.users.read_model import user_settings
    from entrypoints.api.api_key_policy import PersistentApiKeyStore
    from governance.rbac_contract import RoleId
    from runtime.service_names import RuntimeServiceName

    actor = "same-actor"
    keys = PersistentApiKeyStore(pepper="isolated-proof-pepper")
    tokens = {tenant: keys.issue(tenant_id=tenant, subject=actor, actor_id=actor, roles=(RoleId.SYSTEM,))[1]
              for tenant in ("tenant-a", "tenant-b")}
    first_surface = build_system_boot_surface()
    surface = build_platform_boot_surface()
    first_store = first_surface.dependency_container.canonical_business_event_store()
    store = surface.dependency_container.canonical_business_event_store()
    assert first_store is not store
    assert first_surface.dependency_container.worker_owned_action_dispatch is True
    assert surface.dependency_container.worker_owned_action_dispatch is True
    action_owner = first_surface.result.runtime.registry.get(RuntimeServiceName.ACTION_EXECUTOR)
    assert action_owner is surface.result.runtime.registry.get(RuntimeServiceName.ACTION_EXECUTOR)
    if os.environ.get("STORAGE_BACKEND") == "postgres":
        from runtime.platform.event_store.postgres_event_store import PostgresEventStore
        assert isinstance(store, PostgresEventStore), type(store)
    async def journey():
        async with (_LocalASGIClient(first_surface.http_app) as first_client,
                    _LocalASGIClient(surface.http_app) as client):
            for tenant, zone in (("tenant-a", "Europe/Moscow"), ("tenant-b", "Europe/Paris")):
                headers = {"x-api-key": tokens[tenant], "x-tenant-id": tenant,
                           "x-action-id": "self-setting", "x-idempotency-key": "self-setting"}
                body = {"action_type": "set_user_setting@v1", "payload": {"user_id": actor, "key": "timezone", "value": zone}}
                scoped_client = first_client if tenant == "tenant-a" else client
                result = await scoped_client.post("/actions/execute", json=body, headers=headers)
                assert result.status_code == 200 and result.json()["status"] == "verified", result.text
                assert (await scoped_client.post("/actions/execute", json=body, headers=headers)).json() == result.json()
                assert len(list(store.iter_events(tenant_id=tenant,start_ms=0,event_type="user_setting_set"))) == 1
                if tenant == "tenant-a":
                    assert user_settings(first_store, tenant_id=tenant, user_id=actor) == {"timezone": zone}
                    first_surface.dependency_container.shutdown()
            # A different actor or altered payload cannot consume a verified receipt.
            _, other_token = keys.issue(tenant_id="tenant-a", subject="other-actor", actor_id="other-actor", roles=(RoleId.SYSTEM,))
            headers = {"x-api-key": other_token, "x-tenant-id": "tenant-a", "x-action-id": "self-setting", "x-idempotency-key": "self-setting"}
            body = {"action_type":"set_user_setting@v1", "payload":{"user_id":"other-actor","key":"timezone","value":"Europe/Rome"}}
            blocked = await client.post("/actions/execute", json=body, headers=headers)
            assert blocked.json()["reason"] == "idempotency_authenticated_request_mismatch", blocked.text
            assert user_settings(store, tenant_id="tenant-a", user_id="other-actor") == {}
            headers["x-api-key"], body["payload"]["user_id"] = tokens["tenant-a"], actor
            blocked = await client.post("/actions/execute", json=body, headers=headers)
            assert blocked.json()["reason"] == "idempotency_authenticated_request_mismatch", blocked.text
            assert user_settings(store, tenant_id="tenant-a", user_id=actor) == {"timezone":"Europe/Moscow"}
            assert user_settings(store, tenant_id="tenant-b", user_id=actor) == {"timezone":"Europe/Paris"}
            from application.organization.registry import OrganizationRegistry, business_timezone
            from core.experiments.repositories.event_store_repository import EventStoreExperimentRepository
            from core.users.read_model import user_timezone_preference
            from entrypoints.api.api_key_policy import ApiKeyPolicy
            from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
            from runtime.experiments import build_experiments_service
            claims = SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"]) / "draft-claims.sqlite")
            org = OrganizationRegistry(event_store=store, idempotency_store=claims)
            for scoped_tenant, business in (("tenant-a", "draft-biz"), ("tenant-b", "draft-biz")):
                org.create(tenant_id=scoped_tenant,business_id=business,organization_id=business,idempotency_key=business,timezone_name="Asia/Tokyo")
                assert business_timezone(store, tenant_id=scoped_tenant, business_id=business) == "Asia/Tokyo"
                assert user_timezone_preference(store, tenant_id=scoped_tenant, user_id=actor) == ({"tenant-a":"Europe/Moscow", "tenant-b":"Europe/Paris"}[scoped_tenant])
            distinct = {"action_type":"set_user_setting@v1","payload":{"user_id":actor,"key":"timezone","value":"Europe/Rome"}}
            distinct_headers = {"x-api-key":tokens["tenant-a"],"x-tenant-id":"tenant-a","x-action-id":"personal-zone","x-idempotency-key":"personal-zone"}
            changed = await client.post("/actions/execute",json=distinct,headers=distinct_headers)
            assert changed.status_code == 200 and changed.json()["status"] == "verified", changed.text
            assert user_timezone_preference(store, tenant_id="tenant-a", user_id=actor) == "Europe/Rome"
            assert user_timezone_preference(store, tenant_id="tenant-b", user_id=actor) == "Europe/Paris"
            assert business_timezone(store, tenant_id="tenant-a", business_id="draft-biz") == "Asia/Tokyo"
            grant = {"target_user_id": actor, "role": "owner", "business_id": "draft-biz", "enabled": True}
            store.append_event({"tenant_id":"tenant-a","event_type":"admin_role_set","user_id":"admin","payload":grant})
            owner_keys = ApiKeyPolicy(store=keys)
            owner_token = owner_keys.issue_owner_session(tenant_id="tenant-a", business_id="draft-biz", subject=actor)[1]
            import json

            from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
            from crm.customer_registry import CustomerRegistry

            scope = {"tenant_id": "tenant-a", "business_id": "draft-biz"}
            customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=surface.dependency_container.secret_vault)
            customer = customers.ensure_customer_identity(**scope, channel="telegram", external_subject="123456789").customer.customer_id
            programs = ProgramPublicationRegistry(event_store=store, idempotency_store=claims, customer_registry=customers)
            program = programs.publish(**scope, actor_id=actor, title="Two lessons", idempotency_key="signed-lesson-program", lessons=[
                {"title": f"Lesson {n}", "content_kind": "link", "content_ref": f"https://example.org/{n}"} for n in (1, 2)])
            enrolled = programs.enroll_customer(**scope, actor_id=actor, program_id=program["id"], customer_id=customer)
            enrollment_scope = {**scope, "program_id": program["id"], "enrollment_id": enrolled["id"]}
            programs.record_provider_acceptance(**enrollment_scope, lesson_position=1, provider_key="telegram_bot", approval_id="synthetic-approval",
                decision_id="synthetic-decision", provider_message_id="synthetic-message", history_id="synthetic-history", recorded_at_ms=enrolled["enrolled_at_ms"])
            progress_url = f"/business-workspace/programs/{program['id']}/enrollments/{enrolled['id']}/provider-outcomes"
            lesson_headers = {"x-api-key": owner_token, "x-tenant-id": "tenant-a", "x-action-id": "complete-lesson", "x-idempotency-key": "complete-lesson"}
            before = await client.get(progress_url, headers=lesson_headers)
            assert before.status_code == 200 and before.json()["completions"] == [], before.text
            lesson_body = {"action_type": "business_admin@v1", "payload": {**scope, "user_id": actor, "channel": "web", "op": "program_lesson_complete",
                "arg": json.dumps({"program_id": program["id"], "enrollment_id": enrolled["id"], "lesson_position": 1}, separators=(",", ":"))}}
            if os.environ.get("BAI_TEST_REAL_PROGRAM_BROWSER") == "1":
                import threading

                import uvicorn

                port = 43751
                cert_dir = Path(os.environ["DATA_DIR"]) / "local-browser-cert"
                cert_dir.mkdir(mode=0o700)
                cert, tls_key = cert_dir / "cert.pem", cert_dir / "key.pem"
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
                                "-keyout", str(tls_key), "-out", str(cert)], check=True, capture_output=True)
                server = uvicorn.Server(uvicorn.Config(surface.http_app, host="127.0.0.1", port=port, log_level="warning",
                    ssl_certfile=str(cert), ssl_keyfile=str(tls_key), lifespan="off"))
                thread = threading.Thread(target=server.run, daemon=True)
                thread.start()
                try:
                    for _ in range(100):
                        if server.started:
                            break
                        await asyncio.sleep(.05)
                    assert server.started
                    browser_env = {**os.environ, "BAI_TEST_PROGRAM_API": f"https://127.0.0.1:{port}", "BAI_TEST_PROGRAM_OWNER_KEY": owner_token,
                                   "BAI_TEST_PROGRAM_ID": program["id"], "BAI_TEST_PROGRAM_ENROLLMENT": enrolled["id"], "BAI_TEST_PROGRAM_CUSTOMER": customer}
                    completed = await asyncio.to_thread(subprocess.run, ["node", "frontend/scripts/check-program-completion.mjs"],
                        env=browser_env, text=True, capture_output=True, timeout=90)
                    assert completed.returncode == 0, completed.stdout + completed.stderr
                    print(completed.stdout)
                    key = f"lesson-complete-{enrolled['id']}-1"
                    lesson_headers.update({"x-action-id": key, "x-idempotency-key": key})
                finally:
                    server.should_exit = True
                    thread.join(10)
            if os.environ.get("BAI_TEST_REAL_PROGRAM_BROWSER") == "1":
                result = await client.post("/actions/execute", json=lesson_body, headers=lesson_headers)
            else:
                result = await _concurrent_lesson_action_and_read(client, lesson_body, lesson_headers, progress_url)
            assert result.status_code == 200 and result.json()["status"] == "verified", result.text
            assert result.json()["details"]["verification"]["external_outcome_verified"] is False
            assert (await client.post("/actions/execute", json=lesson_body, headers=lesson_headers)).json() == result.json()
            readback = await client.get(progress_url, headers=lesson_headers)
            assert readback.json()["completions"] == [result.json()["details"]["completion"]]
            assert programs.list_lesson_completions(**enrollment_scope) == readback.json()["completions"]
            assert readback.json()["continuation"]["lesson_position"] == 2
            invalid = {**lesson_body, "payload": {**lesson_body["payload"], "arg": json.dumps({"program_id": program["id"], "enrollment_id": enrolled["id"], "lesson_position": 2})}}
            bad = await client.post("/actions/execute", json=invalid, headers={**lesson_headers, "x-action-id": "unsent-lesson", "x-idempotency-key": "unsent-lesson"})
            assert bad.json()["status"] != "verified", bad.text
            assert len(programs.list_lesson_completions(**enrollment_scope)) == 1
            native = programs.customer_program_progress(**scope, channel="telegram", external_subject="123456789", page=0, enrollment_id=enrolled["id"])
            assert native["item"]["completed"] == 1 and native["lessons"][0]["status"] == "completed"
            assert (await client.post("/actions/execute", json=lesson_body, headers={**lesson_headers,"x-api-key":tokens["tenant-a"]})).status_code == 403
            foreign_program_owner = owner_keys.issue_owner_session(tenant_id="tenant-b", business_id="draft-biz", subject=actor)[1]
            assert (await client.post("/actions/execute", json=lesson_body, headers={**lesson_headers,"x-api-key":foreign_program_owner,"x-tenant-id":"tenant-b"})).status_code == 403
            forged_scope = {**lesson_body,"payload":{**lesson_body["payload"],"business_id":"foreign-biz"}}
            assert (await client.post("/actions/execute",json=forged_scope,headers=lesson_headers)).status_code == 403
            forged_actor = {**lesson_body,"payload":{**lesson_body["payload"],"user_id":"foreign-actor"}}
            assert (await client.post("/actions/execute",json=forged_actor,headers=lesson_headers)).status_code == 403
            headers = {"x-api-key": owner_token, "x-tenant-id":"tenant-a", "x-action-id":"draft-exp", "x-idempotency-key":"draft-exp"}
            body = {"action_type":"create_experiment@v1","payload":{"business_id":"draft-biz","draft_only":True,"name":"First draft","hypothesis":"Test qualified demand","primary_metric":"qualified_lead"}}
            created = await client.post("/actions/execute",json=body,headers=headers)
            assert created.status_code == 200 and created.json()["status"] == "verified", created.text
            details = created.json()["details"]
            assert details["experiment_status"] == "draft"
            repository = EventStoreExperimentRepository(store,tenant_id="tenant-a",business_id="draft-biz")
            plan = repository.get(details["experiment_id"])
            assert plan.status.value == "draft" and plan.owner == actor and plan.hypothesis == body["payload"]["hypothesis"]
            assert (await client.post("/actions/execute",json=body,headers=headers)).json() == created.json()
            body["payload"]["hypothesis"] = "Changed"
            assert (await client.post("/actions/execute",json=body,headers=headers)).json()["reason"] == "idempotency_authenticated_request_mismatch"
            body["payload"]["hypothesis"] = plan.hypothesis
            foreign = owner_keys.issue_owner_session(tenant_id="tenant-b",business_id="draft-biz",subject=actor)[1]
            assert (await client.post("/actions/execute",json=body,headers={**headers,"x-api-key":foreign,"x-tenant-id":"tenant-b"})).status_code == 403
            assert (await client.post("/actions/execute",json={**body,"payload":{**body["payload"],"business_id":"foreign-biz"}},headers=headers)).status_code == 403
            forged = await client.post("/actions/execute",json={**body,"payload":{**body["payload"],"owner":"foreign-owner"}},headers={**headers,"x-action-id":"forged-draft","x-idempotency-key":"forged-draft"})
            assert forged.json()["status"] == "blocked"
            body["payload"]["draft_only"] = False
            assert (await client.post("/actions/execute",json=body,headers=headers)).status_code == 403
            body["payload"]["draft_only"] = True
            import pytest

            from core.experiments.errors import InvalidExperimentStateError
            from core.experiments.repositories.event_store_repository import plan_fingerprint
            assert plan_fingerprint(plan) == details["plan_fingerprint"]
            service = build_experiments_service(event_store=store,tenant_id="tenant-a",business_id="draft-biz")
            with pytest.raises(InvalidExperimentStateError):
                service.assign_subject(plan.experiment_id,"lead","draft-correlation","2026-01-01T00:00:00Z")
            assert len(list(store.iter_events(tenant_id="tenant-a",event_type="experiment.state_changed@v1"))) == 1
            assert not list(store.iter_events(tenant_id="tenant-a",event_type="experiment.assignment_recorded@v1"))
            from dataclasses import replace

            from core.experiments.enums import ExperimentStatus
            repository.save(replace(plan, status=ExperimentStatus.BLOCKED))  # synthetic lifecycle drift, not activation
            stale = await client.post("/actions/execute",json=body,headers=headers)
            assert stale.json()["reason"] == "experiment_draft_readback_mismatch" and stale.json()["status"] == "unverified"
            store.append_event({"tenant_id":"tenant-a","event_type":"admin_role_set","user_id":"admin","payload":{**grant,"enabled":False}})
            assert (await client.post("/actions/execute",json=body,headers=headers)).status_code == 403
            assert (await client.post("/actions/execute",json=lesson_body,headers=lesson_headers)).status_code == 403
            assert os.environ["TENANT_ID"] == "parent-tenant"
    asyncio.run(journey())
    assert action_owner.execute(object())["reason"] == "runtime_effect_executor_not_bound"
    from runtime.wiring import load_archived_decision
    for tenant in ("tenant-a", "tenant-b"):
        decision_id = f"api-command:{tenant}:self-setting"
        restored = load_archived_decision(tenant_id=tenant, decision_id=decision_id)
        assert restored is not None and restored.decision.payload["tenant_id"] == tenant
        assert load_archived_decision(tenant_id="parent-tenant", decision_id=decision_id) is None
    print("FULL_BOOT_TENANT_RUNTIME_VERIFIED")



async def _concurrent_lesson_action_and_read(client, body, headers, progress_url):
    """The actual tenant worker is gated before execution, never replaced with an effect mock."""
    from threading import Event, get_ident
    from unittest.mock import patch

    from bootstrap import authenticated_runtime_dispatch as dispatch

    original_worker = dispatch.execute_authenticated_tenant_worker
    caller_thread = get_ident()
    entered, release = Event(), Event()
    calls = []

    def gated_worker(**kwargs):
        assert get_ident() != caller_thread, "normal tenant dispatch must not block ASGI reads"
        calls.append(kwargs["envelope"].decision.decision_id)
        entered.set()
        assert release.wait(10), "signed read did not complete while tenant worker was pending"
        return original_worker(**kwargs)

    with patch.object(dispatch, "execute_authenticated_tenant_worker", gated_worker):
        first = asyncio.create_task(client.post("/actions/execute", json=body, headers=headers))
        queued = None
        try:
            deadline = time.monotonic() + 5
            while not entered.is_set() and time.monotonic() < deadline and not first.done():
                await asyncio.sleep(.01)
            assert entered.is_set(), "actual tenant dispatch never reached its worker"
            queued = asyncio.create_task(client.post("/actions/execute", json=body, headers=headers))
            pending_read = await asyncio.wait_for(client.get(progress_url, headers=headers), timeout=3)
            assert pending_read.status_code == 200 and pending_read.json()["completions"] == []
            assert not first.done() and not queued.done() and len(calls) == 1
        finally:
            release.set()
        result, replay = await asyncio.gather(first, queued)
        assert result.status_code == 200 and result.json()["status"] == "verified", result.text
        assert replay.json() == result.json() and len(calls) == 1
        print("SIGNED_OWNER_ACTION_READ_BOUNDARY_VERIFIED")
    return result

def test_full_boot_two_tenant_postgres_ci(tmp_path):
    """The existing Deep Release job provisions a disposable, uniquely named PG database."""
    import ipaddress
    from urllib.parse import urlsplit

    import pytest

    dsn = os.environ.get("BAI_AUTH_RUNTIME_PG_CI_DSN", "")
    if not dsn:
        pytest.skip("isolated PostgreSQL CI service not selected")
    parsed = urlsplit(dsn)
    assert os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("CI") == "true"
    assert parsed.scheme == "postgresql" and parsed.path == "/bai_auth_runtime_ci"
    assert parsed.username == "postgres" and parsed.password == "postgres" and parsed.port == 5432
    assert parsed.hostname and ipaddress.ip_address(parsed.hostname).is_private and not parsed.query and not parsed.fragment
    # Do not accept ambient production database URLs; only the CI-created database above.
    from runtime.platform.postgres_migration_runner import apply_postgres_migrations
    apply_postgres_migrations(dsn)
    env = {**_clean_test_environment(tmp_path), "APP_ENV": "dev", "ENV": "dev", "RUN_MODE": "demo",
           "STORAGE_BACKEND": "postgres", "DATABASE_URL": dsn, "POSTGRES_DSN": dsn,
           "POSTGRES_RUNTIME_ENABLED": "1", "BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE": "1",
           "POSTGRES_EVENT_STORE_ENABLED": "1", "POSTGRES_APPLY_MIGRATIONS": "1", "RUN_MIGRATIONS_BEFORE_START": "1",
           "DATA_DIR": str(tmp_path), "BUSINESAIOS_DATA_DIR": str(tmp_path), "BUSINESAIOS_HOME": str(tmp_path / "home"),
           "RUNTIME_DIR": str(tmp_path / "runtime"), "TENANT_ID": "parent-tenant",
           "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(tmp_path / "master.key"),
           "API_CONTROL_PLANE_API_KEY_PEPPER": "isolated-proof-pepper",
           "BUSINESAIOS_API_IDEMPOTENCY_PATH": str(tmp_path / "api-idem.db"),
           "BUSINESAIOS_API_KEY_STORE_PATH": str(tmp_path / "keys.json"),
           "BUSINESAIOS_TENANT_REGISTRY_PATH": str(tmp_path / "tenants.json"),
           "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    result = subprocess.run([sys.executable, "-c", "from tests.api.test_authenticated_runtime_effect_journey import _run_full_boot; _run_full_boot()"],
                            env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "FULL_BOOT_TENANT_RUNTIME_VERIFIED" in result.stdout

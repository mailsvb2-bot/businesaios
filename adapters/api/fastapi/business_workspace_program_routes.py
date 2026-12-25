"""Owner-scoped multi-lesson publication from ClientPlatform into canonical Business Facts."""
from __future__ import annotations

from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Request, Response

from adapters.api.fastapi.router_support import business_owner_scope, json_body
from application.commerce.phase18_program_lesson_delivery import reconcile_program_lesson_provider_acceptance
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry, lesson_continuation

_CREATE_CONFLICTS = {"program_idempotency_conflict", "program_creation_in_progress"}
_OWNER_UNAVAILABLE = {"enrollment_canonical_customer_owner_unavailable", "program_paid_access_authority_unavailable"}
_ENROLL_CONFLICTS = {"enrollment_order_mismatch", "commercial_enrollment_order_missing_or_ambiguous", "enrollment_program_not_active",
                     "enrollment_customer_not_active", "enrollment_creation_in_progress", "program_paid_entitlement_not_verified"}
_DELIVERY_CONFLICTS = {"enrollment_customer_not_active", "program_delivery_identity_missing", "program_delivery_identity_ambiguous",
                       "program_lesson_media_delivery_not_connected", "program_lesson_already_provider_accepted", "program_paid_entitlement_not_verified"}
_RECONCILE_CONFLICTS = {"program_delivery_provider_timestamp_missing", "program_delivery_provider_evidence_incomplete",
                        "program_delivery_approval_provenance_missing", "program_delivery_approval_provenance_invalid", "program_delivery_canonical_decision_missing"}
_DRAFT_CONFLICTS = {"program_revision_conflict", "program_idempotency_conflict", "program_draft_not_editable", "program_materials_editor_disabled"}

@contextmanager
def _program_errors(*, not_found=False, validation=(), conflicts=(), unavailable=(), transition=False):
    try:
        yield
    except KeyError as exc:
        if not not_found:
            raise
        raise HTTPException(404, detail=str(exc.args[0]) if not_found is True else not_found) from exc
    except (ValueError, TypeError) as exc:
        if not isinstance(exc, validation):
            raise
        raise HTTPException(422, detail=str(exc)) from exc
    except RuntimeError as exc:
        reason = str(exc)
        status = 503 if reason in unavailable else 409 if reason in conflicts or transition and reason.startswith("ontology transition rejected:") else None
        if status is None:
            raise
        raise HTTPException(status, detail=reason) from exc


def register_business_workspace_program_routes(
    *, router: APIRouter, auth_bundle, programs: ProgramPublicationRegistry,
    provider_admin_handlers=None,
) -> None:
    def scope(request: Request) -> tuple[str, str, str]:
        principal, tenant_id, business_id = business_owner_scope(
            request=request, auth_bundle=auth_bundle,
        )
        # business_owner_scope already enforces a valid non-empty authenticated actor.
        return tenant_id, business_id, str(principal.actor_id or principal.subject or "").strip()

    @router.get("/business-workspace/programs", tags=["business-workspace"])
    async def list_programs(request: Request, limit: int = 50):
        tenant_id, business_id, _ = scope(request)
        with _program_errors(validation=(ValueError,)):
            return {"programs": programs.list_for_business(
                tenant_id=tenant_id, business_id=business_id, limit=limit,
            )}

    @router.post("/business-workspace/programs", tags=["business-workspace"])
    async def publish_program(request: Request):
        tenant_id, business_id, actor_id = scope(request)
        body = await json_body(request)
        if set(body) not in (
            {"title", "lessons", "idempotency_key"},
            {"title", "lessons", "idempotency_key", "access_mode"},
        ):
            raise HTTPException(status_code=422, detail="program_publication_fields_invalid")
        with _program_errors(validation=(ValueError, TypeError), conflicts=_CREATE_CONFLICTS):
            return programs.publish(
                tenant_id=tenant_id, business_id=business_id, actor_id=actor_id,
                title=body["title"], lessons=body["lessons"],
                idempotency_key=body["idempotency_key"],
                access_mode=body.get("access_mode", "free"),
            )

    @router.get("/business-workspace/programs/{program_id}", tags=["business-workspace"])
    async def get_program(program_id: str, request: Request):
        tenant_id, business_id, _ = scope(request)
        with _program_errors(not_found="program_not_found", validation=(ValueError,)):
            return programs.get(
                tenant_id=tenant_id, business_id=business_id, program_id=program_id,
            )


    @router.get("/business-workspace/programs/{program_id}/enrollments", tags=["business-workspace"])
    async def list_program_enrollments(program_id: str, request: Request):
        tenant_id, business_id, _ = scope(request)
        with _program_errors(not_found="program_not_found"):
            return {"enrollments": programs.list_enrollments(
                tenant_id=tenant_id, business_id=business_id, program_id=program_id,
            )}

    @router.post("/business-workspace/programs/{program_id}/enrollments", tags=["business-workspace"])
    async def enroll_program_customer(program_id: str, request: Request):
        tenant_id, business_id, actor_id = scope(request)
        body = await json_body(request)
        if (set(body) - {"order_id"} != {"customer_id"} or not isinstance(body.get("customer_id"), str)
                or ("order_id" in body and (not isinstance(body["order_id"], str) or not body["order_id"]))):
            raise HTTPException(status_code=422, detail="enrollment_fields_invalid")
        with _program_errors(not_found=True, validation=(ValueError,), conflicts=_ENROLL_CONFLICTS, unavailable=_OWNER_UNAVAILABLE):
            return programs.enroll_customer(
                tenant_id=tenant_id, business_id=business_id, actor_id=actor_id,
                program_id=program_id, customer_id=body["customer_id"],
                **({"expected_order_id": body["order_id"]} if "order_id" in body else {}),
            )

    @router.get("/business-workspace/programs/{program_id}/enrollments/{enrollment_id}/lessons/{lesson_position}/send-plan", tags=["business-workspace"])
    async def program_lesson_send_plan(program_id: str, enrollment_id: str, lesson_position: int, request: Request, response: Response, channel: str = ""):
        tenant_id, business_id, _ = scope(request)
        with _program_errors(not_found=True, validation=(ValueError, TypeError), conflicts=_DELIVERY_CONFLICTS, unavailable=_OWNER_UNAVAILABLE):
            response.headers["Cache-Control"] = "private, no-store"
            return programs.lesson_send_plan(
                tenant_id=tenant_id, business_id=business_id,
                program_id=program_id, enrollment_id=enrollment_id,
                lesson_position=lesson_position, channel=channel, pending_only=True,
            )

    @router.get("/business-workspace/programs/lesson-completions/summary", tags=["business-workspace"])
    async def lesson_completion_summary(request: Request):
        from config.env_flags import env_bool
        if not env_bool("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", False):  # P3-44, default OFF
            raise HTTPException(status_code=404, detail="program_lesson_completion_disabled")
        tenant_id, business_id, _ = scope(request)
        return programs.lesson_completion_summary(tenant_id=tenant_id, business_id=business_id)

    @router.get("/business-workspace/programs/{program_id}/enrollments/{enrollment_id}/provider-outcomes", tags=["business-workspace"])
    async def lesson_provider_outcomes(program_id: str, enrollment_id: str, request: Request, response: Response):
        tenant_id, business_id, actor_id = scope(request)
        with _program_errors(not_found=True):
            response.headers["Cache-Control"] = "private, no-store"
            result = {"outcomes": programs.list_lesson_provider_outcomes(
                tenant_id=tenant_id, business_id=business_id,
                program_id=program_id, enrollment_id=enrollment_id,
            )}
            from config.env_flags import env_bool
            if env_bool("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", False):  # P3-44, default OFF
                result["completions"] = programs.list_lesson_completions(
                    tenant_id=tenant_id, business_id=business_id, program_id=program_id, enrollment_id=enrollment_id)
                program = programs.get(tenant_id=tenant_id, business_id=business_id, program_id=program_id)
                result["continuation"] = lesson_continuation(
                    (item["position"] for item in program["lessons"]),
                    {item["lesson_position"] for item in result["outcomes"]},
                    {item["lesson_position"] for item in result["completions"]},
                )
                # Marking completion is an owner action: /actions/execute -> DecisionCore -> executor op.
                result["completion_action"] = {"endpoint": "/actions/execute", "action_type": "business_admin@v1",
                                                 "op": "program_lesson_complete", "tenant_id": tenant_id,
                                                 "business_id": business_id, "actor_id": actor_id}
            return result

    @router.post("/business-workspace/programs/{program_id}/enrollments/{enrollment_id}/lessons/{lesson_position}/reconcile", tags=["business-workspace"])
    async def reconcile_lesson_provider_outcome(program_id: str, enrollment_id: str, lesson_position: int, request: Request):
        tenant_id, business_id, _ = scope(request)
        body = await json_body(request)
        if set(body) not in ({"channel"}, {"channel", "approval_id"}) or (
            not isinstance(body.get("channel"), str)
            or ("approval_id" in body and not isinstance(body["approval_id"], str))
        ):
            raise HTTPException(status_code=422, detail="program_reconcile_fields_invalid")
        with _program_errors(not_found=True, validation=(ValueError, TypeError), conflicts=_DELIVERY_CONFLICTS | _RECONCILE_CONFLICTS, unavailable=_OWNER_UNAVAILABLE | {"program_delivery_verifier_unavailable"}):
            return reconcile_program_lesson_provider_acceptance(
                programs=programs, provider_admin_handlers=provider_admin_handlers,
                tenant_id=tenant_id, business_id=business_id,
                program_id=program_id, enrollment_id=enrollment_id,
                lesson_position=lesson_position,
                channel=body["channel"], approval_id=body.get("approval_id", ""),
            )

    @router.get("/business-workspace/program-drafts", tags=["business-workspace"])
    async def list_program_drafts(request: Request):
        tenant_id, business_id, _ = scope(request)
        return {"drafts": programs.list_drafts(tenant_id=tenant_id, business_id=business_id)}

    @router.post("/business-workspace/program-drafts", tags=["business-workspace"])
    async def create_program_draft(request: Request):
        tenant_id, business_id, actor_id = scope(request)
        body = await json_body(request)
        if set(body) - {"access_mode"} != {"title", "lessons", "idempotency_key"}:
            raise HTTPException(status_code=422, detail="program_draft_fields_invalid")
        with _program_errors(validation=(ValueError, TypeError), conflicts=_CREATE_CONFLICTS):
            return programs.create_draft(
                tenant_id=tenant_id, business_id=business_id, actor_id=actor_id,
                title=body["title"], lessons=body["lessons"],
                idempotency_key=body["idempotency_key"], access_mode=body.get("access_mode", "free"),
            )

    @router.post("/business-workspace/program-drafts/{program_id}", tags=["business-workspace"])
    async def change_program_draft(program_id: str, request: Request):
        tenant_id, business_id, actor_id = scope(request)
        body = await json_body(request)
        action = body.get("action")
        expected = {"action", "expected_revision", "idempotency_key"}
        if action == "save":
            expected |= {"title", "lessons"}
        if set(body) != expected:
            raise HTTPException(status_code=422, detail="program_draft_transition_fields_invalid")
        with _program_errors(not_found="program_not_found", validation=(ValueError, TypeError), conflicts=_DRAFT_CONFLICTS, transition=True):
            return programs.change_draft(
                tenant_id=tenant_id, business_id=business_id, actor_id=actor_id,
                program_id=program_id, action=action,
                expected_revision=body["expected_revision"],
                idempotency_key=body["idempotency_key"],
                title=body.get("title"), lessons=body.get("lessons"),
            )


__all__ = ["register_business_workspace_program_routes"]

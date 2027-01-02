from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from adapters.api.fastapi import router_support
from adapters.api.fastapi.business_workspace_process_routes import _finish_mutation
from application.process_discovery import ProcessWorkspaceError


@pytest.mark.parametrize(("headers", "expected"), [
    ({}, ""), ({"idempotency-key": " legacy "}, "legacy"),
    ({"x-idempotency-key": " canonical ", "idempotency-key": "legacy"}, "canonical"),
    ({"x-idempotency-key": "   ", "idempotency-key": "legacy"}, ""),
])
def test_owner_request_key_preserves_both_existing_route_contracts(headers, expected):
    assert router_support.owner_idempotency_key(SimpleNamespace(headers=headers)) == expected


def test_replay_does_not_repeat_owner_mutation_or_completion():
    idem, operation = Mock(), Mock()
    assert _finish_mutation(idem, SimpleNamespace(replay_payload={"ok": True}), operation) == {"ok": True}
    operation.assert_not_called()
    idem.complete.assert_not_called()


@pytest.mark.parametrize("decision", [False, True])
def test_route_mutation_error_behavior_remains_exact(decision):
    idem, operation = Mock(), Mock(side_effect=RuntimeError("opaque failure"))
    lease = SimpleNamespace(replay_payload=None)
    with pytest.raises(RuntimeError, match="opaque failure"):
        _finish_mutation(idem, lease, operation, mark_unexpected=decision)
    if decision:
        idem.fail.assert_called_once_with(lease=lease, reason="RuntimeError")
    else:
        idem.fail.assert_not_called()
    idem.complete.assert_not_called()


def test_workspace_conflict_is_terminal_for_existing_idempotency_owner():
    idem, lease = Mock(), SimpleNamespace(replay_payload=None)
    with pytest.raises(HTTPException) as captured:
        _finish_mutation(idem, lease, Mock(side_effect=ProcessWorkspaceError("conflict", 409)))
    assert captured.value.status_code == 409
    idem.fail.assert_called_once_with(lease=lease, reason="conflict")
    idem.complete.assert_not_called()


def test_success_uses_existing_exact_receipt_owner():
    idem, lease = Mock(), SimpleNamespace(replay_payload=None)
    payload = {"ok": True}
    assert _finish_mutation(idem, lease, Mock(return_value=payload)) is payload
    idem.complete.assert_called_once_with(lease=lease, payload=payload)

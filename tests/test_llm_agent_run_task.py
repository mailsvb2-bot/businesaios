from __future__ import annotations

from core.llm.agent import LLMTaskContext, TaskType
from core.llm.agent.agent import LLMAgent, LLMAgentConfig


class FakeClient:
    def generate_sync(self, req):
        return type(
            "R",
            (),
            {
                "content": "```json\n{\"a\":1}\n```\nOK",
                "finish_reason": "stop",
                "usage": {"total_tokens": 3},
            },
        )()


def test_agent_run_task_extracts_json_and_text():
    agent = LLMAgent(FakeClient(), LLMAgentConfig(default_model="m"))
    ctx = LLMTaskContext(tenant_id="t1", product_id="p1")
    res = agent.run_task(TaskType.OFFER_GENERATE, ctx)
    assert res.json.get("a") == 1
    assert "OK" in res.text

def test_engineering_diagnosis_requires_evidence_bound_advisory_output():
    import json

    class DiagnosticClient:
        def generate_sync(self, req):
            assert req.metadata["task_type"] == "engineering.diagnose"
            assert "evidence-1" in req.messages[1].content
            return type("Response", (), {"content": "```json\n" + json.dumps({
                "root_cause_hypothesis": "Import conflict",
                "suggested_owner": "verification",
                "next_check": "Inspect dependency graph",
                "evidence_ids": ["evidence-1"],
            }) + "\n```"})()

    agent = LLMAgent(DiagnosticClient(), LLMAgentConfig(default_model="m"))
    ctx = LLMTaskContext(tenant_id="t1", user_id="operator", correlation_key="case-1",
                         engineering={"base_sha": "a" * 40, "finding_codes": ["I001"], "owner_ids": ["verification"]},
                         context_evidence_ids={"engineering": ["evidence-1"]})
    result = agent.run_task(TaskType.ENGINEERING_DIAGNOSE, ctx)
    assert result.meta["advisory_only"] is True
    assert result.meta["verified"] is False
    assert result.json["suggested_owner"] == "verification"


def test_engineering_diagnosis_rejects_unbound_output_and_raw_context():
    import pytest
    from dataclasses import replace

    agent = LLMAgent(FakeClient(), LLMAgentConfig(default_model="m"))
    ctx = LLMTaskContext(tenant_id="t1", user_id="operator", correlation_key="case-1",
                         engineering={"base_sha": "a" * 40, "finding_codes": ["I001"], "owner_ids": ["verification"]},
                         context_evidence_ids={"engineering": ["evidence-1"]})
    with pytest.raises(ValueError, match="engineering_diagnosis_unbound"):
        agent.run_task(TaskType.ENGINEERING_DIAGNOSE, ctx)
    with pytest.raises(ValueError, match="engineering_evidence_invalid"):
        agent.run_task(TaskType.ENGINEERING_DIAGNOSE, replace(ctx, engineering={**ctx.engineering, "raw_log": "secret"}))

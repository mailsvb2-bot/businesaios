from execution.inference_provider_contract import InferenceRequest
from runtime.inference.providers.distributed_gpu_provider import DistributedGPUProvider


def test_distributed_provider_supports_consensus_mode():
    provider = DistributedGPUProvider()
    response = provider.infer(InferenceRequest(
        request_id='q1',
        model='test-model',
        prompt='hello world again',
        max_output_tokens=64,
        metadata={'distributed_consensus_required': 'true'},
    ))
    assert response.provider_name == 'distributed_gpu_provider'
    assert response.raw_payload['node_id']


def test_shared_response_builder_cannot_bypass_distributed_gates(monkeypatch):
    import pytest

    req = InferenceRequest('q-fail', 'test-model', 'guarded prompt', 64)
    for owner, method, result, error in (
        ('_selector', 'select', None, 'has no healthy nodes'),
        ('_attestation_policy', 'allows', False, 'attestation failed'),
        ('_verifier', 'verify', False, 'did not pass verification'),
        ('_consensus', 'agrees', False, 'consensus self-check failed'),
    ):
        provider = DistributedGPUProvider()
        monkeypatch.setattr(getattr(provider, owner), method, lambda *args, **kwargs: result)
        with pytest.raises(RuntimeError, match=error):
            provider.infer(req)
        assert provider._meter.snapshot().requests == 0
        assert provider._meter.snapshot().estimated_cost_usd == 0.0

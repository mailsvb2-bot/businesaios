from __future__ import annotations

from execution.inference_capacity_contract import InferenceCapacityTier
from runtime.inference.providers.base_provider import DeterministicInferenceProvider, DeterministicInferenceProviderSpec

CANON_RUNTIME_EXTERNAL_CLOUD_INFERENCE_PROVIDER = True


class ExternalCloudInferenceProvider(DeterministicInferenceProvider):
    name = 'external_cloud_inference_provider'
    _spec = DeterministicInferenceProviderSpec(
        tier=InferenceCapacityTier.PREMIUM_EXTERNAL_CLOUD,
        limits=(64, 262144, 32768, 256),
        cost_per_1k_tokens_usd=0.0300,
        description='Premium external cloud fallback for rare high-pressure situations.',
        latency_ms=450,
        saturation_score=0.15,
        output_label='premium-cloud',
        prompt_chars=520,
        mode='premium_external_cloud',
    )

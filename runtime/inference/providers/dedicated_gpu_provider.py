from __future__ import annotations

from execution.inference_capacity_contract import InferenceCapacityTier
from runtime.inference.providers.base_provider import DeterministicInferenceProvider, DeterministicInferenceProviderSpec

CANON_RUNTIME_DEDICATED_GPU_PROVIDER = True


class DedicatedGPUProvider(DeterministicInferenceProvider):
    name = 'dedicated_gpu_provider'
    _spec = DeterministicInferenceProviderSpec(
        tier=InferenceCapacityTier.DEDICATED_GPU,
        limits=(8, 65536, 8192, 32),
        cost_per_1k_tokens_usd=0.0100,
        description='Reserved dedicated GPU tier for stable production inference.',
        latency_ms=650,
        saturation_score=0.25,
        output_label='dedicated-gpu',
        prompt_chars=300,
        mode='dedicated_gpu',
    )

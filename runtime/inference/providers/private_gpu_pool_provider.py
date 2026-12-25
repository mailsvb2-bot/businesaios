from __future__ import annotations

from execution.inference_capacity_contract import InferenceCapacityTier
from runtime.inference.providers.base_provider import DeterministicInferenceProvider, DeterministicInferenceProviderSpec

CANON_RUNTIME_PRIVATE_GPU_POOL_PROVIDER = True


class PrivateGPUPoolProvider(DeterministicInferenceProvider):
    name = 'private_gpu_pool_provider'
    _spec = DeterministicInferenceProviderSpec(
        tier=InferenceCapacityTier.PRIVATE_GPU_POOL,
        limits=(16, 131072, 16384, 64),
        cost_per_1k_tokens_usd=0.0130,
        description='Private GPU pool for multi-business autonomous workloads.',
        latency_ms=500,
        saturation_score=0.22,
        output_label='private-pool',
        prompt_chars=420,
        mode='private_gpu_pool',
    )

from __future__ import annotations

from execution.inference_capacity_contract import InferenceCapacityTier
from runtime.inference.providers.base_provider import DeterministicInferenceProvider, DeterministicInferenceProviderSpec

CANON_RUNTIME_LOCAL_GPU_PROVIDER = True


class LocalGPUProvider(DeterministicInferenceProvider):
    name = 'local_gpu_provider'
    _spec = DeterministicInferenceProviderSpec(
        tier=InferenceCapacityTier.LOCAL_GPU,
        limits=(4, 32768, 4096, 16),
        cost_per_1k_tokens_usd=0.0060,
        description='Local or attached GPU under platform control.',
        latency_ms=900,
        saturation_score=0.40,
        output_label='local-gpu',
        prompt_chars=180,
        mode='local_gpu',
    )

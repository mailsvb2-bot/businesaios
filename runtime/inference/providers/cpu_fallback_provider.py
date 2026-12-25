from __future__ import annotations

from execution.inference_capacity_contract import InferenceCapacityTier
from runtime.inference.providers.base_provider import DeterministicInferenceProvider, DeterministicInferenceProviderSpec

CANON_RUNTIME_CPU_FALLBACK_PROVIDER = True


class CPUFallbackProvider(DeterministicInferenceProvider):
    name = 'cpu_fallback_provider'
    _spec = DeterministicInferenceProviderSpec(
        tier=InferenceCapacityTier.CPU_FALLBACK,
        limits=(2, 8192, 2048, 8),
        cost_per_1k_tokens_usd=0.0025,
        description='Deterministic CPU fallback under runtime control.',
        latency_ms=1800,
        saturation_score=0.30,
        output_label='cpu-fallback',
        prompt_chars=256,
        mode='cpu_fallback',
    )

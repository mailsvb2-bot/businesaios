from __future__ import annotations

from dataclasses import dataclass

from execution.inference_capacity_contract import (
    InferenceCapacityLimits,
    InferenceCapacityProfile,
    InferenceCapacityTier,
)
from execution.inference_provider_contract import InferenceProviderHealth, InferenceRequest, InferenceResponse

CANON_RUNTIME_INFERENCE_BASE_PROVIDER = True


@dataclass
class BaseInferenceProviderState:
    latency_ms: int = 500
    error_rate: float = 0.01
    saturation_score: float = 0.10
    healthy: bool = True


class BaseInferenceProviderSupport:
    def build_health(self, *, provider_name: str, state: BaseInferenceProviderState) -> InferenceProviderHealth:
        provider_state = state
        is_healthy = bool(provider_state.healthy)
        return InferenceProviderHealth(
            provider_name=provider_name,
            healthy=is_healthy,
            availability_score=1.0 if is_healthy else 0.0,
            latency_score=max(0.0, 1.0 - min(float(provider_state.latency_ms) / 10000.0, 1.0)),
            error_rate=max(0.0, min(1.0, float(provider_state.error_rate))),
            saturation_score=max(0.0, min(1.0, float(provider_state.saturation_score))),
            notes='Synthetic deterministic provider health snapshot.',
        )


@dataclass(frozen=True)
class DeterministicInferenceProviderSpec:
    tier: InferenceCapacityTier
    limits: tuple[int, int, int, int]
    cost_per_1k_tokens_usd: float
    description: str
    latency_ms: int
    saturation_score: float
    output_label: str
    prompt_chars: int
    mode: str


class DeterministicInferenceProvider:
    """One synthetic inference path; concrete tiers supply an immutable profile.

    This is not a live transport. Health, token and cost estimates retain their
    existing deterministic semantics under the runtime's tier-specific guards.
    """

    name: str
    _spec: DeterministicInferenceProviderSpec

    def __init__(self) -> None:
        spec = self._spec
        self.profile = InferenceCapacityProfile(
            tier=spec.tier,
            limits=InferenceCapacityLimits(*spec.limits),
            estimated_cost_per_1k_tokens_usd=spec.cost_per_1k_tokens_usd,
            description=spec.description,
        )
        self._state = BaseInferenceProviderState(latency_ms=spec.latency_ms, saturation_score=spec.saturation_score)
        self._support = BaseInferenceProviderSupport()

    def health(self):
        return self._support.build_health(provider_name=self.name, state=self._state)

    def _build_response(self, request: InferenceRequest, **route_evidence: str) -> InferenceResponse:
        output = f"[{self._spec.output_label}] {request.prompt[:self._spec.prompt_chars]}"
        prompt_tokens = max(1, len(request.prompt) // 4)
        completion_tokens = max(1, len(output) // 4)
        return InferenceResponse(
            request_id=request.request_id,
            provider_name=self.name,
            tier=self.profile.tier,
            output_text=output,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=self._state.latency_ms,
            estimated_cost_usd=round((prompt_tokens + completion_tokens) / 1000 * self.profile.estimated_cost_per_1k_tokens_usd, 6),
            raw_payload={'mode': self._spec.mode, **route_evidence},
        )

    def infer(self, request: InferenceRequest) -> InferenceResponse:
        return self._build_response(request)

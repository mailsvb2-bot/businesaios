from __future__ import annotations

from typing import NamedTuple

from execution.inference_acceleration_contract import InferenceAccelerationProfile
from execution.inference_capacity_contract import InferenceCapacityTier

CANON_RUNTIME_INFERENCE_PROVIDER_ACCELERATION_PROFILE = True

class _AccelerationSpec(NamedTuple):
    execution_mode: str
    device_class: str
    supports_batch_execution: bool
    prefers_local_memory: bool
    transport_kind: str
    acceleration_path: str


# Ordered, immutable metadata; unknown tiers retain the previous external fallback.
_TIER_SPECS = (
    (InferenceCapacityTier.CPU_FALLBACK,
     _AccelerationSpec('synchronous', 'cpu', False, True, 'in_process', 'cpu_fallback')),
    (InferenceCapacityTier.LOCAL_GPU,
     _AccelerationSpec('accelerated', 'local_gpu', True, True, 'pci_local', 'local_gpu')),
    (InferenceCapacityTier.DEDICATED_GPU,
     _AccelerationSpec('accelerated', 'dedicated_gpu', True, False, 'dedicated_fabric', 'dedicated_gpu')),
    (InferenceCapacityTier.PRIVATE_GPU_POOL,
     _AccelerationSpec('pool_accelerated', 'private_gpu_pool', True, False, 'private_network', 'private_gpu_pool')),
    (InferenceCapacityTier.DISTRIBUTED_GPU_NETWORK,
     _AccelerationSpec('distributed_accelerated', 'distributed_gpu_network', True, False, 'distributed_network', 'distributed_gpu_network')),
)
_EXTERNAL_SPEC = _AccelerationSpec('external_accelerated', 'external_cloud', True, False, 'external_network', 'external_cloud')


class InferenceProviderAccelerationProfileCatalog:
    """Canonical owner of provider-tier acceleration metadata.

    This does not introduce a new routing brain. It only translates already-selected
    capacity tiers into stable runtime acceleration metadata.
    """

    def profile_for_tier(self, *, tier: InferenceCapacityTier) -> InferenceAccelerationProfile:
        spec = next(
            (spec for candidate, spec in _TIER_SPECS if tier == candidate),
            _EXTERNAL_SPEC,
        )
        return InferenceAccelerationProfile(
            tier=tier,
            execution_mode=spec.execution_mode,
            device_class=spec.device_class,
            supports_batch_execution=spec.supports_batch_execution,
            prefers_local_memory=spec.prefers_local_memory,
            transport_kind=spec.transport_kind,
            metadata={'acceleration_path': spec.acceleration_path},
        )

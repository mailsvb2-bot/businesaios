from runtime.inference.providers import (
    CPUFallbackProvider,
    InferenceProviderHealthMonitor,
    InferenceProviderRegistry,
    ProviderCircuitBreaker,
)


def test_runtime_inference_provider_package_exports() -> None:
    assert CPUFallbackProvider is not None
    assert InferenceProviderHealthMonitor is not None
    assert InferenceProviderRegistry is not None
    assert ProviderCircuitBreaker is not None


def test_deterministic_provider_class_identity_and_isolated_defaults() -> None:
    from inspect import signature

    from execution.inference_capacity_contract import InferenceCapacityTier
    from execution.inference_provider_contract import InferenceRequest
    from runtime.inference.providers import (
        DedicatedGPUProvider,
        DistributedGPUProvider,
        ExternalCloudInferenceProvider,
        LocalGPUProvider,
        PrivateGPUPoolProvider,
    )
    from runtime.inference.providers.base_provider import BaseInferenceProviderState

    defaults = BaseInferenceProviderState()
    assert (defaults.latency_ms, defaults.error_rate, defaults.saturation_score, defaults.healthy) == (500, .01, .10, True)
    expectations = (
        (CPUFallbackProvider, 'cpu_fallback_provider', InferenceCapacityTier.CPU_FALLBACK,
         (2, 8192, 2048, 8), .0025, 1800, .30, 'cpu-fallback', 256, 'cpu_fallback'),
        (LocalGPUProvider, 'local_gpu_provider', InferenceCapacityTier.LOCAL_GPU,
         (4, 32768, 4096, 16), .006, 900, .40, 'local-gpu', 180, 'local_gpu'),
        (DedicatedGPUProvider, 'dedicated_gpu_provider', InferenceCapacityTier.DEDICATED_GPU,
         (8, 65536, 8192, 32), .01, 650, .25, 'dedicated-gpu', 300, 'dedicated_gpu'),
        (PrivateGPUPoolProvider, 'private_gpu_pool_provider', InferenceCapacityTier.PRIVATE_GPU_POOL,
         (16, 131072, 16384, 64), .013, 500, .22, 'private-pool', 420, 'private_gpu_pool'),
        (DistributedGPUProvider, 'distributed_gpu_provider', InferenceCapacityTier.DISTRIBUTED_GPU_NETWORK,
         (32, 131072, 16384, 128), .008, 1200, .35, 'distributed-gpu', 360, 'distributed_gpu'),
        (ExternalCloudInferenceProvider, 'external_cloud_inference_provider', InferenceCapacityTier.PREMIUM_EXTERNAL_CLOUD,
         (64, 262144, 32768, 256), .03, 450, .15, 'premium-cloud', 520, 'premium_external_cloud'),
    )
    for cls, name, tier, limits, rate, latency, saturation, label, chars, mode in expectations:
        provider, peer = cls(), cls()
        assert cls.__module__ == f'runtime.inference.providers.{name}'
        assert not signature(cls).parameters
        assert type(provider) is cls
        assert provider.name == name and provider.profile.tier == tier
        assert provider.profile is not peer.profile and provider.profile.limits is not peer.profile.limits
        assert provider._state is not peer._state and provider._support is not peer._support
        profile = provider.profile
        assert (profile.limits.max_parallel_jobs, profile.limits.max_context_tokens,
                profile.limits.max_output_tokens, profile.limits.max_batch_items) == limits
        assert profile.estimated_cost_per_1k_tokens_usd == rate
        assert profile.supports_multimodal is False and profile.supports_strict_verification is True
        health = provider.health()
        assert health.provider_name == name and health.healthy and health.error_rate == .01
        assert health.saturation_score == saturation and health.availability_score == 1.0
        assert health.latency_score == 1.0 - latency / 10000.0
        for index, prompt in enumerate(('', 'short', 'Привет🔥' * 100)):
            request = InferenceRequest(f'run-{index}', 'unused', prompt, 1)
            result = provider.infer(request)
            output = f'[{label}] {prompt[:chars]}'
            tokens = (max(1, len(prompt) // 4), max(1, len(output) // 4))
            assert (result.request_id, result.provider_name, result.tier) == (request.request_id, name, tier)
            assert (result.output_text, result.latency_ms) == (output, latency)
            assert (result.prompt_tokens, result.completion_tokens) == tokens
            assert result.estimated_cost_usd == round(sum(tokens) / 1000 * rate, 6)
            expected_raw = {'mode': mode}
            if cls is DistributedGPUProvider:
                expected_raw.update(node_id='default-eu-1', node_region='eu')
            assert result.raw_payload == expected_raw
        provider._state.healthy = False
        provider._state.latency_ms = 543
        provider._state.error_rate = 2.0
        provider._state.saturation_score = -.1
        changed = provider.health()
        assert not changed.healthy and changed.availability_score == 0.0
        assert changed.error_rate == 1.0 and changed.saturation_score == 0.0
        assert peer.health() == health
        assert provider.infer(InferenceRequest('changed', 'unused', 'test', 16)).latency_ms == 543


def test_acceleration_catalog_retains_exact_tier_metadata_and_fresh_receipts() -> None:
    from execution.inference_capacity_contract import InferenceCapacityTier
    from runtime.inference.providers import InferenceProviderAccelerationProfileCatalog

    catalog = InferenceProviderAccelerationProfileCatalog()
    expected = (
        ('synchronous', 'cpu', False, True, 'in_process', 'cpu_fallback'),
        ('accelerated', 'local_gpu', True, True, 'pci_local', 'local_gpu'),
        ('accelerated', 'dedicated_gpu', True, False, 'dedicated_fabric', 'dedicated_gpu'),
        ('pool_accelerated', 'private_gpu_pool', True, False, 'private_network', 'private_gpu_pool'),
        ('distributed_accelerated', 'distributed_gpu_network', True, False, 'distributed_network', 'distributed_gpu_network'),
        ('external_accelerated', 'external_cloud', True, False, 'external_network', 'external_cloud'),
    )
    for tier, values in zip(InferenceCapacityTier, expected, strict=True):
        profile = catalog.profile_for_tier(tier=tier)
        assert profile.tier is tier
        assert (profile.execution_mode, profile.device_class, profile.supports_batch_execution,
                profile.prefers_local_memory, profile.transport_kind, profile.metadata['acceleration_path']) == values
        profile.metadata['acceleration_path'] = 'mutated'
        assert catalog.profile_for_tier(tier=tier).metadata == {'acceleration_path': values[-1]}
    # Catalog is a translation, not a second routing/validation authority.
    assert catalog.profile_for_tier(tier='unknown').execution_mode == expected[-1][0]

"""Product service facades over the shared kinded payload."""

from shared.kinded_payloads import build_kinded_payload


class AutopilotService:
    def run(self, payload: dict) -> dict:
        return build_kinded_payload('autopilot_result', payload)


class BusinessActivationService:
    def activate(self, payload: dict) -> dict:
        return build_kinded_payload('activation_result', payload)


class CustomerAcquisitionService:
    def build(self, payload: dict) -> dict:
        return build_kinded_payload('customer_acquisition_plan', payload)


class GrowthVisibilityService:
    def build(self, payload: dict) -> dict:
        return build_kinded_payload('growth_visibility', payload)


class OwnerSummaryService:
    def build(self, payload: dict) -> dict:
        return build_kinded_payload('owner_summary', payload)


class ValueRealizationService:
    def build(self, payload: dict) -> dict:
        return build_kinded_payload('value_realization', payload)


__all__ = ["AutopilotService", "BusinessActivationService", "CustomerAcquisitionService", "GrowthVisibilityService", "OwnerSummaryService", "ValueRealizationService"]

"""Product copy builders."""

from shared.kinded_payloads import build_kinded_payload


class HeroCopy:
    def build(self, payload: dict) -> dict:
        return build_kinded_payload('copy', payload)


class MagicMomentCopy:
    def build(self, payload: dict) -> dict:
        return build_kinded_payload('copy', payload)


class NotificationCopy:
    def build(self, payload: dict) -> dict:
        return build_kinded_payload('copy', payload)


class OnboardingCopy:
    def build(self, payload: dict) -> dict:
        return build_kinded_payload('copy', payload)


__all__ = ["HeroCopy", "MagicMomentCopy", "NotificationCopy", "OnboardingCopy"]

"""Product notification builders."""

from shared.kinded_payloads import build_kinded_payload


class EmailNotifications:
    def send(self, payload: dict) -> dict:
        return build_kinded_payload('notification', payload)


class InAppNotifications:
    def send(self, payload: dict) -> dict:
        return build_kinded_payload('notification', payload)


class PushNotifications:
    def send(self, payload: dict) -> dict:
        return build_kinded_payload('notification', payload)


class SmsNotifications:
    def send(self, payload: dict) -> dict:
        return build_kinded_payload('notification', payload)


__all__ = ["EmailNotifications", "InAppNotifications", "PushNotifications", "SmsNotifications"]

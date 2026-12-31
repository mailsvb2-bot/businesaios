from __future__ import annotations

from application.business_service.projector import BusinessServiceProjector
from application.organization.projector import active_businesses
from contracts.business_service import BusinessServiceStatus
from contracts.supply import BusinessSupplyProfile
from supply_directory.business_profile_store import BusinessProfileStore


class BusinessDirectory:
    def __init__(self, store: BusinessProfileStore | None = None) -> None:
        self._store = store or BusinessProfileStore()
        self._event_store = None
        self._tenant_id = None

    @classmethod
    def from_event_store(cls, *, event_store, tenant_id: str):
        if event_store is None:
            raise ValueError("demand_directory_event_store_required")
        if not tenant_id or tenant_id == "demand_network":
            raise ValueError("demand_directory_tenant_required")
        directory = cls()
        directory._event_store = event_store
        directory._tenant_id = tenant_id
        return directory

    def add_profile(self, profile: BusinessSupplyProfile) -> None:
        if self._event_store is not None:
            raise RuntimeError('canonical directory is read-only')
        self._store.add(profile)

    def list_profiles(self) -> tuple[BusinessSupplyProfile, ...]:
        if self._event_store is None:
            return self._store.list_all()
        services = BusinessServiceProjector(self._event_store)
        profiles = []
        for business_id, name in sorted(active_businesses(self._event_store, tenant_id=self._tenant_id).items()):
            categories = tuple(sorted({service.category for service in services.list_for_business(tenant_id=self._tenant_id, business_id=business_id) if service.status is BusinessServiceStatus.ACTIVE and service.category}))
            if categories:
                profiles.append(BusinessSupplyProfile(business_id=business_id, name=name, service_categories=categories, notification_channels=('crm',), active=True))
        return tuple(profiles)

    def get_profile(self, business_id: str) -> BusinessSupplyProfile | None:
        for profile in self.list_profiles():
            if profile.business_id == str(business_id):
                return profile
        return None

    def require_profile(self, business_id: str) -> BusinessSupplyProfile:
        profile = self.get_profile(business_id)
        if profile is None:
            raise KeyError(str(business_id))
        return profile

    def seed_defaults(self) -> None:
        if self._event_store is not None:
            raise RuntimeError('canonical directory cannot seed demo profiles')
        if self._store.list_all():
            return
        self._store.add(BusinessSupplyProfile(
            business_id="biz-1", name="North Service", service_categories=("general", "local"), service_area_codes=("amsterdam",), price_band="mid", notification_channels=("email", "telegram"), tags=("verified",), active=True,
        ))
        self._store.add(BusinessSupplyProfile(
            business_id="biz-2", name="Premium Service", service_categories=("general", "premium"), service_area_codes=("amsterdam", "remote"), price_band="high", notification_channels=("email",), tags=("verified", "premium"), active=True,
        ))
        self._store.add(BusinessSupplyProfile(
            business_id="biz-3", name="Fast Service", service_categories=("general",), service_area_codes=("remote",), price_band="low", notification_channels=("sms",), tags=("new_supply",), active=True,
        ))

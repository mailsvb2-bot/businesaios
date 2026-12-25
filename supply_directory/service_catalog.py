from __future__ import annotations

from contracts.supply import BusinessSupplyProfile
from supply_directory.profile_lookup import lookup_profiles_by_field


class ServiceCatalog:
    def lookup(self, profiles: tuple[BusinessSupplyProfile, ...], query: str) -> tuple[BusinessSupplyProfile, ...]:
        return lookup_profiles_by_field(profiles, query, "service_categories")

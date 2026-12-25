from __future__ import annotations

from typing import Any

from contracts.supply import BusinessSupplyProfile


def get_profile(directory: object, business_id: str) -> Any | None:
    target = str(business_id)
    getter = getattr(directory, 'get_profile', None)
    if callable(getter):
        return getter(target)
    lister = getattr(directory, 'list_profiles', None)
    if not callable(lister):
        return None
    for profile in lister():
        if getattr(profile, 'business_id', None) == target:
            return profile
    return None

def lookup_profiles_by_field(
    profiles: tuple[BusinessSupplyProfile, ...], query: str, field: str,
) -> tuple[BusinessSupplyProfile, ...]:
    """The common case-insensitive lookup rule for all directory indexes."""
    q = str(query).lower()
    result = []
    for profile in profiles:
        value = getattr(profile, field)
        if (isinstance(value, tuple) and any(q in str(v).lower() for v in value)) or q in str(value).lower():
            result.append(profile)
    return tuple(result)


class ProfileFieldIndex:
    """One read-only directory lookup owner with explicit field-specific adapters."""

    field: str

    def lookup(self, profiles: tuple[BusinessSupplyProfile, ...], query: str) -> tuple[BusinessSupplyProfile, ...]:
        return lookup_profiles_by_field(profiles, query, self.field)


class BusinessStatusIndex(ProfileFieldIndex):
    field = "active"


class CapacityIndex(BusinessStatusIndex):
    pass


class BusinessTagIndex(ProfileFieldIndex):
    field = "tags"


class ReputationIndex(BusinessTagIndex):
    pass


class CategoryIndex(ProfileFieldIndex):
    field = "service_categories"


class GeoIndex(ProfileFieldIndex):
    field = "service_area_codes"


class PriceBandIndex(ProfileFieldIndex):
    field = "price_band"

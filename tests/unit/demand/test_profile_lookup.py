from dataclasses import dataclass

from supply_directory.profile_lookup import get_profile


@dataclass(frozen=True)
class Profile:
    business_id: str


class Directory:
    def list_profiles(self):
        return (Profile('biz-1'), Profile('biz-2'))


def test_profile_lookup_falls_back_to_listing():
    assert get_profile(Directory(), 'biz-2').business_id == 'biz-2'
    assert get_profile(Directory(), 'biz-3') is None

def test_directory_indexes_share_the_same_search_semantics():
    from supply_directory.business_directory import BusinessDirectory
    from supply_directory.profile_lookup import (
        BusinessStatusIndex,
        BusinessTagIndex,
        CapacityIndex,
        CategoryIndex,
        GeoIndex,
        PriceBandIndex,
        ReputationIndex,
    )
    from supply_directory.service_catalog import ServiceCatalog

    directory = BusinessDirectory()
    directory.seed_defaults()
    profiles = directory.list_profiles()
    cases = (
        (GeoIndex(), 'AMSTERDAM', ('biz-1', 'biz-2')),
        (CategoryIndex(), 'PREMIUM', ('biz-2',)),
        (ServiceCatalog(), 'GENERAL', ('biz-1', 'biz-2', 'biz-3')),
        (BusinessStatusIndex(), 'TRUE', ('biz-1', 'biz-2', 'biz-3')),
        (CapacityIndex(), 'FALSE', ()),
        (BusinessTagIndex(), 'VERIFIED', ('biz-1', 'biz-2')),
        (ReputationIndex(), 'new_supply', ('biz-3',)),
        (PriceBandIndex(), 'HIGH', ('biz-2',)),
    )
    for index, query, expected in cases:
        assert tuple(p.business_id for p in index.lookup(profiles, query)) == expected
        assert index.lookup((), query) == ()

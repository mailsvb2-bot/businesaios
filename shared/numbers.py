"""Compatibility facade for the canonical kernel numeric primitives."""

from kernel.numbers import coerce_float, coerce_int, legacy_bool, legacy_float, legacy_int

__all__ = ["coerce_float", "coerce_int", "legacy_bool", "legacy_float", "legacy_int"]

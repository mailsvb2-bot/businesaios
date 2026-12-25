from __future__ import annotations

from canon.owner_module_installer import install_owner_submodules as install_owner_alias_modules
from shared.alias_modules import install_public_api_alias

CANON_PUBLIC_API_ALIAS = True
CANON_NO_ALIAS_EXPANSION = True


__all__ = [
    'CANON_NO_ALIAS_EXPANSION',
    'CANON_PUBLIC_API_ALIAS',
    'install_public_api_alias',
    'install_owner_alias_modules',
]

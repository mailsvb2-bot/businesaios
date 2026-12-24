"""Package marker for BUSINESAIOS canonical runtime namespace.

This root must stay import-light. It intentionally avoids eager compat-target imports
so foundational modules such as runtime.service_names can be imported without pulling
in runtime.application and triggering circular initialization.
"""

from __future__ import annotations

from shared.alias_modules import install_lazy_module_aliases
from shared.registry import ComponentRegistry, ServiceRegistry

CANON_RUNTIME_NAMESPACE = True
CANON_COMPAT_SHIM = True
__all__ = ["CANON_RUNTIME_NAMESPACE", "CANON_COMPAT_SHIM", "CANON_RUNTIME_PACKAGE_ALIAS_OWNER", "ServiceRegistry", "ComponentRegistry"]
CANON_RUNTIME_PACKAGE_ALIAS_OWNER = True
_COMPAT_ALIAS_MAP = {
    "bootstrap_process": "bootstrap.process_hygiene",
    "bootstrap_prod_guards": "bootstrap.prod_guards",
    "executor_effects": "runtime.execution.executor_state",
    "executor_infra": "runtime.execution.executor_state",
    "executor_ports": "runtime.execution.executor_state",
    "llm_provider_factory": "runtime.llm",
}

def _install_runtime_compat_aliases() -> None:
    install_lazy_module_aliases(__name__, _COMPAT_ALIAS_MAP)


_install_runtime_compat_aliases()

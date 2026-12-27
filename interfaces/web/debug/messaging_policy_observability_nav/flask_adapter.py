from __future__ import annotations

from typing import Any

from interfaces.web.debug.common.query_utils import register_flask_debug_pair
from interfaces.web.debug.messaging_policy_observability_nav.route_bundle import OBSERVABILITY_NAV_JSON_PATH


def register_flask_routes(*, app: Any, bundle) -> None:
    register_flask_debug_pair(app, bundle, OBSERVABILITY_NAV_JSON_PATH, {"tenant_id":"default"})

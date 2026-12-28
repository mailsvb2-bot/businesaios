from __future__ import annotations

from typing import Any

from interfaces.web.debug.common.query_utils import register_flask_debug_pair


def register_flask_routes(*, app: Any, bundle) -> None:
    register_flask_debug_pair(app, bundle, "/api/debug/messaging-policy-dashboard", {"tenant_id":"default", "user_id":"", "date_from":"", "date_to":"", "limit":"500"})

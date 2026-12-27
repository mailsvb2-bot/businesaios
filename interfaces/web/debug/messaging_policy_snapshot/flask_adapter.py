from __future__ import annotations

from typing import Any

from interfaces.web.debug.common.query_utils import register_flask_debug_pair


def register_flask_routes(*, app: Any, bundle) -> None:
    register_flask_debug_pair(app, bundle, "snapshot", {"tenant_id":"default", "user_id":"", "correlation_id":""})

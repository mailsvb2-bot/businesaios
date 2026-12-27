from __future__ import annotations

from typing import Any

from interfaces.web.debug.common.query_utils import register_fastapi_debug_window


def register_fastapi_routes(*, app: Any, bundle) -> None:
    register_fastapi_debug_window(app, bundle, "dashboard", 500)

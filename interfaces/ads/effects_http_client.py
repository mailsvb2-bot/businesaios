from __future__ import annotations

import asyncio
from inspect import isawaitable
from typing import Any

from runtime.effects import http_get, http_post, http_post_form


async def _call(fn: Any, **kwargs: Any) -> Any:
    """The sealed effects facade is synchronous; run it off the event loop (an async fake is awaited)."""
    result = fn(**kwargs) if asyncio.iscoroutinefunction(fn) else await asyncio.to_thread(fn, **kwargs)
    return await result if isawaitable(result) else result


def _payload(r: Any) -> dict[str, Any]:
    if isinstance(r.json, dict):
        return r.json
    # Non-JSON responses are treated as an error envelope.
    return {"status": r.status, "text": r.text}


class EffectsHTTPClient:
    """HTTPClient adapter powered by runtime.effects.

    This keeps network dependencies out of boot wiring.
    """

    async def get(self, url: str, *, headers: dict[str, str], params: dict[str, str] | None = None) -> dict[str, Any]:
        return _payload(await _call(http_get, url=url, headers=headers or {}, params=params or {}))

    async def post(self, url: str, *, headers: dict[str, str], data: dict[str, Any] | None = None) -> dict[str, Any]:
        return _payload(await _call(http_post, url=url, headers=headers or {}, data=data or {}))

    async def post_exact(self, url: str, *, data: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        r = await _call(http_post, url=url, headers=headers or {}, data=data, timeout_s=10, exact_response=True)
        return {"status": r.status, "text": r.text}



class EffectsFormHTTPClient(EffectsHTTPClient):
    """Same sealed transport; ``post`` sends application/x-www-form-urlencoded (OAuth token endpoints)."""

    async def post(self, url: str, *, headers: dict[str, str], data: dict[str, Any] | None = None) -> dict[str, Any]:
        return _payload(await _call(http_post_form, url=url, headers=headers or {}, data=data or {}))

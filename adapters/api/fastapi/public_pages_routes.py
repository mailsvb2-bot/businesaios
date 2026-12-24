"""HTTP surface of the public web pages; every answer comes from the injected ingress."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from application.public_site.landing_content import SECURITY_HEADERS

MAX_FORM_BYTES = 16 * 1024


def _response(page: tuple[int, str, str]) -> Response:
    status, html, location = page
    if location:
        return RedirectResponse(location, status_code=status, headers=SECURITY_HEADERS)
    return HTMLResponse(html, status_code=status, headers=SECURITY_HEADERS)


async def _form(request: Request) -> dict[str, str]:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_FORM_BYTES:
            raise HTTPException(status_code=413, detail="payload_too_large")
        raw.extend(chunk)
    try:
        return {k: v[0] for k, v in parse_qs(raw.decode("utf-8"), max_num_fields=20).items()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="form_invalid") from exc


def register_public_pages_routes(*, router: Any, ingress: Any) -> None:
    @router.get("/clientplatform/b/{token}", response_model=None)
    async def business_page(token: str, request: Request) -> Response:
        return _response(await run_in_threadpool(ingress.business, token, dict(request.query_params)))

    @router.post("/clientplatform/b/{token}", response_model=None)
    async def business_submit(token: str, request: Request) -> Response:
        return _response(await run_in_threadpool(ingress.business, token, {}, await _form(request)))

    @router.get("/clientplatform/acquire", response_model=None)
    async def promotion_entry(source: str = "") -> Response:
        return _response(await run_in_threadpool(ingress.promotion, source))

    @router.get("/e/{slug}", response_model=None)
    async def event_entry(slug: str, request: Request) -> Response:
        return _response(await run_in_threadpool(ingress.event, slug, dict(request.query_params)))


__all__ = ["register_public_pages_routes"]

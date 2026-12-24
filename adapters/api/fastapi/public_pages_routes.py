"""HTTP surface of the public web pages; every answer comes from the injected ingress."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from application.public_site.landing_content import SECURITY_HEADERS

MAX_FORM_BYTES = 16 * 1024


def _response(page: tuple[int, str, str]) -> Response:
    status, html, location = page
    if location:
        return RedirectResponse(location, status_code=status, headers=SECURITY_HEADERS)
    return HTMLResponse(html, status_code=status, headers=SECURITY_HEADERS)


async def _body(request: Request) -> bytes:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_FORM_BYTES:
            raise HTTPException(status_code=413, detail="payload_too_large")
        raw.extend(chunk)
    return bytes(raw)


async def _form(request: Request) -> dict[str, str]:
    raw = await _body(request)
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
        return _response(ingress.business(token, {}, await _form(request)))  # a decision: same thread as the Telegram webhook

    @router.get("/clientplatform/my-data/{token}", response_model=None)
    async def personal_data_page(token: str) -> Response:
        return _response(await run_in_threadpool(ingress.personal_data, token, confirmed=False))

    @router.post("/clientplatform/my-data/{token}", response_model=None)
    async def personal_data_archive(token: str) -> Response:
        result = ingress.personal_data(token, confirmed=True)
        if isinstance(result, bytes):
            return Response(result, media_type="application/zip", headers={**SECURITY_HEADERS, "Content-Disposition": 'attachment; filename="my-data.zip"'})
        return _response(result)

    @router.get("/clientplatform/acquire", response_model=None)
    async def promotion_entry(source: str = "") -> Response:
        return _response(await run_in_threadpool(ingress.promotion, source))

    @router.get("/e/{slug}", response_model=None)
    async def event_entry(slug: str, request: Request) -> Response:
        return _response(await run_in_threadpool(ingress.event, slug, dict(request.query_params)))


MINI_APP_FILES = {"": "index.html", "/app.js": "app.js", "/app.css": "app.css"}
MINI_APP_HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": ("default-src 'none'; base-uri 'none'; form-action 'none'; script-src 'self' https://telegram.org; "
                                "style-src 'self'; connect-src 'self'; frame-ancestors https://web.telegram.org https://*.telegram.org"),
}


def register_mini_app_routes(*, router: Any, mini_app: Any) -> None:
    """Cockpit inside Telegram; identity comes only from the signature checked by the injected app."""
    root = Path(__file__).resolve().parent / "mini_app"

    def page(name: str) -> Any:
        async def serve() -> Response:
            return FileResponse(root / name, headers=MINI_APP_HEADERS)
        return serve

    for suffix, name in MINI_APP_FILES.items():
        router.add_api_route(f"/clientplatform/cockpit{suffix}", page(name), methods=["GET"], response_model=None)

    async def answer(request: Request, call: Any) -> Response:
        from runtime.integration.telegram_mini_app import MiniAppAccessError

        try:
            body = json.loads(await _body(request))
            if not isinstance(body, dict):
                raise ValueError("request_invalid")
            result = call(body)  # like the Telegram webhook: one decision at a time, on the thread that owns the stores
        except MiniAppAccessError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="request_invalid") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result, headers={"Cache-Control": "no-store, max-age=0"})

    @router.post("/clientplatform/cockpit/api/open", response_model=None)
    async def open_app(request: Request) -> Response:
        return await answer(request, lambda body: mini_app.open(str(body.get("init_data") or "")))

    @router.post("/clientplatform/cockpit/api/act", response_model=None)
    async def act(request: Request) -> Response:
        return await answer(request, lambda body: {"replies": mini_app.act(str(body.get("session") or ""), body)})


__all__ = ["register_mini_app_routes", "register_public_pages_routes"]

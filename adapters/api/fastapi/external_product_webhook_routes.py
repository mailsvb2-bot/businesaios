"""POST /businesaios/webhooks/xp/{connector_id}: signed external-product events -> injected ingest."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool


def register_external_product_webhook_routes(*, router, ingest: Callable[..., tuple[int, str]]) -> None:
    @router.post("/businesaios/webhooks/xp/{connector_id}", response_model=None)
    async def external_product_webhook(connector_id: str, request: Request):
        headers = dict(request.headers)
        limit = 96000 if headers.get("content-type", "").split(";", 1)[0].strip().lower() == "application/jose" else 65536
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > limit:
                raise HTTPException(status_code=413, detail="external_product_body_too_large")
            raw.extend(chunk)
        status, code = await run_in_threadpool(ingest, connector_id=connector_id, raw_body=bytes(raw), headers=headers)
        if status >= 400:
            raise HTTPException(status_code=status, detail="external_product_webhook_rejected")
        return JSONResponse({"status": code}, status_code=status)


__all__ = ["register_external_product_webhook_routes"]

from __future__ import annotations

from pathlib import Path

from interfaces.web.common.http_response import HttpResponse


def read_text_asset(*, root: Path, relative_path: str) -> str:
    return (root / relative_path).read_text(encoding="utf-8")


def static_asset_response(*, root: Path, relative_path: str, content_type: str) -> HttpResponse:
    return HttpResponse(status_code=200, content_type=content_type, body=read_text_asset(root=root, relative_path=relative_path))

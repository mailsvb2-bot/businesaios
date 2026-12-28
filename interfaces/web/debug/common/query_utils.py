from __future__ import annotations


def clean_text(value: object | None, *, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def clamp_int(value: object | None, *, default: int, lower: int, upper: int) -> int:
    try:
        out = int(value)
    except Exception:
        out = int(default)
    return max(int(lower), min(out, int(upper)))


def parse_messaging_policy_query(
    *,
    tenant_id: object | None,
    user_id: object | None,
    date_from: object | None,
    date_to: object | None,
    limit: object | None,
) -> dict:
    return {
        "tenant_id": clean_text(tenant_id, default="default"),
        "user_id": clean_text(user_id),
        "date_from": clean_text(date_from),
        "date_to": clean_text(date_to),
        "limit": clamp_int(limit, default=500, lower=1, upper=5000),
    }


def register_flask_debug_pair(app, bundle, api_path, defaults):
    slug = api_path.removeprefix("/api/debug/messaging-policy-")
    def make(kind):
        def view():
            from flask import request
            res = getattr(bundle, kind)(**{key: request.args.get(key, default) for key, default in defaults.items()})
            return (res.body, res.status_code) if kind == "json" else (res.body, res.status_code, {"content-type": res.content_type})
        view.__name__ = "debug_messaging_policy_" + slug.replace("-", "_") + "_" + kind
        return view
    app.get(api_path)(make("json"))
    app.get(api_path.removeprefix("/api"))(make("html"))


def register_fastapi_debug_window(app, bundle, slug, limit_default):
    def make(kind):
        def view(tenant_id: str = "default", user_id: str = "", date_from: str = "", date_to: str = "", limit: int = limit_default):
            res = getattr(bundle, kind)(tenant_id=tenant_id, user_id=user_id, date_from=date_from, date_to=date_to, limit=limit)
            if kind == "json":
                return res.body
            from fastapi.responses import HTMLResponse
            return HTMLResponse(content=res.body, status_code=res.status_code)
        view.__name__ = "debug_messaging_policy_" + slug.replace("-", "_") + "_" + kind
        return view
    app.get("/api/debug/messaging-policy-" + slug)(make("json"))
    app.get("/debug/messaging-policy-" + slug)(make("html"))


__all__ = ["clean_text", "clamp_int", "parse_messaging_policy_query"]

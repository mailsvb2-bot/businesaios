"""Telegram Mini App: the owner cockpit inside Telegram.

A press or a form becomes an ordinary Telegram update of the verified person and takes the one existing ingress:
processor -> DecisionCore -> executor -> handler. The app only shows the replies addressed to that person; everything
else (messages to clients, photos) is delivered as usual.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from runtime.decision_gateway import DecisionGatewayContractError
from runtime.execution.context import reply_capture_scope

INIT_DATA_MAX_AGE_S = 300
LOGGER = logging.getLogger(__name__)
SESSION_TTL_S = 3600
MAX_INIT_DATA_BYTES = 12_288
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


class MiniAppAccessError(ValueError):
    """The launch data or the session of the Mini App is missing, stale or forged."""


@cache
def forms() -> dict[str, dict[str, Any]]:
    return json.loads((Path(__file__).resolve().parents[2] / "config" / "cockpit_forms.json").read_text(encoding="utf-8"))


def _hmac(key: bytes, value: str) -> bytes:
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).digest()


def verify_init_data(init_data: str, *, bot_token: str, now: float) -> int:
    """Telegram user id proven by the bot-token signature; fields sent by the page itself are never trusted."""
    if not bot_token:
        raise MiniAppAccessError("bot_token_missing")
    if not init_data or len(init_data.encode("utf-8")) > MAX_INIT_DATA_BYTES:
        raise MiniAppAccessError("init_data_invalid")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        values = dict(pairs)
        if len(values) != len(pairs):
            raise MiniAppAccessError("init_data_invalid")
        supplied = bytes.fromhex(values.pop("hash", ""))
        expected = _hmac(_hmac(b"WebAppData", bot_token), "\n".join(f"{key}={values[key]}" for key in sorted(values)))
        if not hmac.compare_digest(supplied, expected):
            raise MiniAppAccessError("init_data_invalid")
        age = now - int(values["auth_date"])
        user_id = json.loads(values["user"])["id"]
    except MiniAppAccessError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise MiniAppAccessError("init_data_invalid") from exc
    if not -30 <= age <= INIT_DATA_MAX_AGE_S:
        raise MiniAppAccessError("init_data_expired")
    if type(user_id) is not int or user_id <= 0:
        raise MiniAppAccessError("init_data_invalid")
    return user_id


def build_command(form_id: str, values: Mapping[str, Any]) -> str:
    """Owner command from a form; a value can never add a separator."""
    form = forms().get(form_id)
    if form is None:
        raise ValueError("form_unknown")
    clean: dict[str, str] = {}
    for item in form["fields"]:
        value = str(values.get(item["name"]) or "").replace("|", "/")
        value = (value if item["kind"] == "textarea" else " ".join(value.split())).strip()[: int(item.get("max", 200))]
        if item["kind"] == "datetime":
            value = value.replace("T", " ")
        if item["kind"] == "select" and value not in {option[0] for option in item["options"]}:
            raise ValueError(f"Выберите значение: {item['label']}")
        if not value and not item.get("optional"):
            raise ValueError(f"Заполните поле: {item['label']}")
        clean[item["name"]] = value or str(item.get("empty", ""))
    return _PLACEHOLDER.sub(lambda match: clean[match[1]], form["command"]).strip()


class TelegramMiniApp:
    def __init__(self, *, process_update: Callable[[dict[str, Any]], None], bot_token: str,
                 clock: Callable[[], float] = time.time) -> None:
        self._process, self._token, self._clock = process_update, bot_token, clock
        self._session_key = _hmac(b"BusinesAIOSMiniAppSession", bot_token)

    def open(self, init_data: str) -> dict[str, Any]:
        user_id, expires = verify_init_data(init_data, bot_token=self._token, now=self._clock()), int(self._clock()) + SESSION_TTL_S
        body = f"{user_id}.{expires}"
        return {"session": f"{body}.{_hmac(self._session_key, body).hex()}", "forms": forms()}

    def _user(self, session: str) -> int:
        body, _, signature = str(session or "").rpartition(".")
        if not hmac.compare_digest(signature.encode("utf-8"), _hmac(self._session_key, body).hex().encode("ascii")):
            raise MiniAppAccessError("session_invalid")
        user_id, expires = map(int, body.split("."))
        if self._clock() > expires:
            raise MiniAppAccessError("session_expired")
        return user_id

    def act(self, session: str, request: Mapping[str, Any]) -> list[dict[str, Any]]:
        """One press, form or command; roles are checked by the same policy and handler as in the chat."""
        user_id, request_id = self._user(session), str(request.get("request_id") or "")
        if not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("request_id_invalid")
        if request.get("form"):
            text, press = build_command(str(request["form"]), dict(request.get("values") or {})), ""
        else:
            text, press = str(request.get("text") or "").strip()[:4096], str(request.get("press") or "")
        if bool(text) == bool(press) or len(press.encode("utf-8")) > 64:
            raise ValueError("request_invalid")
        # Stable per request: a repeated request is recognised as the same update and is not carried out twice.
        digest = hashlib.sha256(f"mini-app:{user_id}:{request_id}".encode()).digest()
        update_id = 2**52 + int.from_bytes(digest[:6], "big")
        person, chat = {"id": user_id, "is_bot": False}, {"id": user_id, "type": "private"}
        message = {"message_id": update_id, "date": int(self._clock()), "chat": chat}
        update = ({"callback_query": {"from": person, "message": message, "data": press}} if press
                  else {"message": {**message, "from": person, "text": text}})
        with reply_capture_scope(str(user_id)) as replies:
            try:
                self._process({"update_id": update_id, **update})
            except DecisionGatewayContractError:
                if not replies:
                    raise
                # Refused, and the person has been told why: that answer is what the app shows.
                LOGGER.warning("mini app request was refused", exc_info=True)
        return list(replies)


__all__ = ["MiniAppAccessError", "TelegramMiniApp", "build_command", "forms", "verify_init_data"]

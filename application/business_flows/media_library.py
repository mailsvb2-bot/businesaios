"""Owner files (lesson materials, ad pictures and clips, event visuals): one content-addressed place, one reference format.

``media:<sha256>.<ext>`` means nothing outside its business: the folder is derived from tenant and business. A person never
receives a reference. A lesson file is reached by a personal link, and the server re-checks the enrollment on every request.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

CANON_MEDIA_LIBRARY_OWNER = True
MAX_BYTES = 20_000_000  # a bot may download at most 20 MB from Telegram; a longer video goes by an external link
ORPHAN_AGE_S = 86400
HOW_TO = ("📎 Файл получен, но не сохранён: подпишите его командой и пришлите ещё раз.\n"
          "Урок — /programs add КОД ВЕРСИЯ | Название\nКартинка объявления — /ad_creative КОД\nРолик объявления — /ad_video КОД\n"
          "Визуал мероприятия — /event_asset КОД | этап | место")
_REF = re.compile(r"media:([0-9a-f]{64})\.([a-z0-9]{2,5})")
_OFFICE = "application/vnd.openxmlformats-officedocument."
_ZIP, _OLE = (0, b"PK\x03\x04"), (0, b"\xd0\xcf\x11\xe0")
# extension -> (content type, kind, signatures as (offset, bytes))
TYPES: dict[str, tuple[str, str, tuple[tuple[int, bytes], ...]]] = {
    "jpg": ("image/jpeg", "image", ((0, b"\xff\xd8\xff"),)), "png": ("image/png", "image", ((0, b"\x89PNG"),)),
    "gif": ("image/gif", "image", ((0, b"GIF8"),)), "webp": ("image/webp", "image", ((8, b"WEBP"),)),
    "mp4": ("video/mp4", "video", ((4, b"ftyp"),)), "mov": ("video/quicktime", "video", ((4, b"ftyp"),)),
    "webm": ("video/webm", "video", ((0, b"\x1aE\xdf\xa3"),)),
    "mp3": ("audio/mpeg", "audio", ((0, b"ID3"), (0, b"\xff\xfb"), (0, b"\xff\xf3"), (0, b"\xff\xf2"))),
    "ogg": ("audio/ogg", "audio", ((0, b"OggS"),)), "m4a": ("audio/mp4", "audio", ((4, b"ftyp"),)),
    "wav": ("audio/wav", "audio", ((8, b"WAVE"),)), "pdf": ("application/pdf", "document", ((0, b"%PDF"),)),
    "docx": (_OFFICE + "wordprocessingml.document", "document", (_ZIP,)), "xlsx": (_OFFICE + "spreadsheetml.sheet", "document", (_ZIP,)),
    "pptx": (_OFFICE + "presentationml.presentation", "document", (_ZIP,)), "epub": ("application/epub+zip", "document", (_ZIP,)),
    "doc": ("application/msword", "document", (_OLE,)), "xls": ("application/vnd.ms-excel", "document", (_OLE,)),
    "ppt": ("application/vnd.ms-powerpoint", "document", (_OLE,)), "txt": ("text/plain; charset=utf-8", "document", ()),
}
_SAME = {"jpeg": "jpg", "oga": "ogg", "opus": "ogg", "m4v": "mp4"}
_SENT_AS = {"voice": "ogg", "video_note": "mp4", "video": "mp4", "animation": "mp4", "audio": "mp3"}


def telegram_attachment(message: object) -> dict[str, Any] | None:
    """The one file of a Telegram message, described and not yet downloaded."""
    if not isinstance(message, Mapping):
        return None
    photos = message.get("photo")
    if isinstance(photos, list) and photos and isinstance(photos[-1], Mapping):  # sizes go from the smallest to the original
        kind, item = "photo", photos[-1]
    else:
        kind, item = next(((k, message[k]) for k in ("video", "animation", "voice", "audio", "video_note", "document") if isinstance(message.get(k), Mapping)),
                          ("", {}))
    file_id = str(item.get("file_id") or "")
    if not kind or not re.fullmatch(r"[A-Za-z0-9_-]{10,250}", file_id):
        return None
    size = item.get("file_size")
    return {"file_id": file_id, "sent_as": kind, "name": " ".join(str(item.get("file_name") or "").split())[:120],
            "mime": str(item.get("mime_type") or "").lower()[:100], "size": size if type(size) is int and size > 0 else 0}


def extension(data: bytes, *, name: str = "", mime: str = "", sent_as: str = "") -> str:
    """The type is decided by the bytes; the name and the declared type only choose between look-alike formats."""
    suffix = Path(name).suffix.lower().lstrip(".")
    declared = _SAME.get(suffix, suffix)
    if declared not in TYPES:
        declared = next((e for e, (m, _, _) in TYPES.items() if m.partition(";")[0] == mime), "") or _SENT_AS.get(sent_as, "")

    def fits(ext: str) -> bool:
        if ext == "txt":
            try:
                return "\x00" not in data.decode("utf-8")
            except UnicodeDecodeError:
                return False
        return any(data.startswith(magic, at) for at, magic in TYPES[ext][2])

    if declared and fits(declared):
        return declared
    found = [e for e, (_, kind, _) in TYPES.items() if kind == "image" and fits(e)]
    if len(found) != 1:
        raise ValueError("media_type_unsupported")
    return found[0]


def folder(tenant_id: str, business_id: str) -> Path:
    from application.business_autonomy.persistence import business_autonomy_runtime_dir

    if not tenant_id or not business_id:
        raise ValueError("media_scope_required")
    return business_autonomy_runtime_dir().resolve() / "media" / hashlib.sha256(f"{tenant_id!r}:{business_id!r}".encode()).hexdigest()


def store(data: bytes, ext: str, *, tenant_id: str, business_id: str) -> dict[str, Any]:
    from tempfile import NamedTemporaryFile

    if ext not in TYPES or not 0 < len(data) <= MAX_BYTES:
        raise ValueError("media_size_or_type_invalid")
    place, sha = folder(tenant_id, business_id), hashlib.sha256(data).hexdigest()
    place.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=place, delete=False) as handle:  # a reader never sees half a file
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            temp.replace(place / f"{sha}.{ext}")
        finally:
            temp.unlink(missing_ok=True)
    return {"reference": f"media:{sha}.{ext}", "kind": TYPES[ext][1], "content_type": TYPES[ext][0], "size": len(data)}


def is_reference(value: object) -> bool:
    match = _REF.fullmatch(value) if isinstance(value, str) else None
    return bool(match and match[2] in TYPES)


def path_of(reference: str, *, tenant_id: str, business_id: str) -> Path:
    if not is_reference(reference):
        raise ValueError("media_reference_invalid")
    path = folder(tenant_id, business_id) / reference.removeprefix("media:")
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError("media_file_missing")
    return path


def content_type(reference: str) -> str:
    return TYPES[reference.rpartition(".")[2]][0]


def prune(in_use: Collection[str], *, tenant_id: str, business_id: str, now_s: float | None = None) -> int:
    """Remove files that no lesson and no event visual refers to; a day of grace covers a change that is still being recorded."""
    limit, keep, gone = (time.time() if now_s is None else now_s) - ORPHAN_AGE_S, {str(r).removeprefix("media:") for r in in_use}, 0
    for path in folder(tenant_id, business_id).glob("*"):
        try:
            if path.name not in keep and path.stat().st_mtime < limit:
                path.unlink()
                gone += 1
        except FileNotFoundError:
            continue
    return gone


def _link_settings() -> tuple[str, str]:
    from config.env_flags import env_str

    base, secret = env_str("PUBLIC_BASE_URL", "").strip().rstrip("/"), env_str("BAI_MEDIA_LINK_SECRET", "").strip()
    return (base, secret) if base.startswith("https://") and len(secret) >= 32 else ("", "")


def links_ready() -> bool:
    return bool(_link_settings()[0])


def _signature(secret: str, *scope: object) -> str:
    seed = "\0".join(("lesson-file", *map(str, scope))).encode()
    return hmac.new(secret.encode(), seed, hashlib.sha256).hexdigest()[:40]


def lesson_link(*, tenant_id: str, business_id: str, enrollment_id: str, position: int, index: int) -> str:
    """Always the same address for one participant and one file, so the approved message and the sent one are equal."""
    base, secret = _link_settings()
    if not base:
        raise RuntimeError("program_lesson_media_delivery_not_connected")
    sig = _signature(secret, tenant_id, business_id, enrollment_id, position, index)
    return f"{base}/program-files/{enrollment_id}/{position}/{index}?t={quote(tenant_id, safe='')}&b={quote(business_id, safe='')}&s={sig}"


def lesson_link_valid(signature: str, *, tenant_id: str, business_id: str, enrollment_id: str, position: int, index: int) -> bool:
    _, secret = _link_settings()
    return bool(secret) and hmac.compare_digest(
        _signature(secret, tenant_id, business_id, enrollment_id, position, index).encode(), str(signature or "").encode())


def program_argument(arg: str, stored: Mapping[str, Any], *, name: str) -> str:
    """``add REF | title`` + file -> the ordinary editor line; the file replaces kind and content."""
    verb, _, tail = arg.partition(" ")
    parts = [x.strip() for x in tail.split("|")]
    need = {"add": 2, "edit": 3, "attach": 3, "replace": 4}.get(verb)
    if need is None:
        raise ValueError("Файл добавляют командами add, edit, attach и replace.")
    if len(parts) == need - 1:
        parts.append(Path(name).stem.replace("|", " ").strip() or "Материал")
    if len(parts) != need or not all(parts):
        raise ValueError("Подпись к файлу: /programs add КОД ВЕРСИЯ | Название")
    kind = str(stored["kind"])
    if verb in {"attach", "replace"} and kind == "audio":
        kind = "document"  # extra materials of a lesson have no audio kind; the file is the same
    return f"{verb} " + " | ".join([*parts, kind, str(stored["reference"])])


__all__ = ["HOW_TO", "MAX_BYTES", "TYPES", "content_type", "extension", "is_reference", "lesson_link", "lesson_link_valid",
           "links_ready", "path_of", "program_argument", "prune", "store", "telegram_attachment"]

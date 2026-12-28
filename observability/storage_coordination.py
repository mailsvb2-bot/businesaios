from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

CANON_COMPAT_SHIM = True
CANON_STORAGE_COORDINATION = True
logger = logging.getLogger(__name__)


def _best_effort_flock(handle, *, exclusive: bool) -> None:
    try:
        import fcntl  # type: ignore
    except ImportError:
        return
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    try:
        fcntl.flock(handle.fileno(), mode)
    except OSError:
        logger.debug('advisory_file_lock: flock acquire failed', exc_info=True)


def _best_effort_unlock(handle) -> None:
    try:
        import fcntl  # type: ignore
    except ImportError:
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        logger.debug('advisory_file_lock: flock release failed', exc_info=True)


@contextmanager
def advisory_file_lock(target_path: str | Path, *, exclusive: bool) -> Iterator[Path]:
    target = Path(target_path)
    lock_path = target.with_suffix(target.suffix + '.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # The inode must remain stable while other writers may be waiting.
    with lock_path.open('a+b') as handle:
        try:
            _best_effort_flock(handle, exclusive=exclusive)
            yield lock_path
        finally:
            _best_effort_unlock(handle)


def append_strict_jsonl(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        handle.write("\n")


def iter_strict_jsonl(path: Path) -> Iterator[object]:
    if path.exists():
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    yield json.loads(line)


__all__ = ['CANON_STORAGE_COORDINATION', 'advisory_file_lock', 'append_strict_jsonl', 'iter_strict_jsonl']

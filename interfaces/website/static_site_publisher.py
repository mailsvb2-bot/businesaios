from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path


class StaticSitePublisher:
    """Filesystem transport for an operator-provisioned static site root.

    The root must be exclusively writable by the trusted site deployment user.
    No caller-controlled paths, templates, credentials or network destinations.
    """

    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("site_root_invalid")

    def _target(self, slug: str) -> Path:
        if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", slug):
            raise ValueError("site_slug_invalid")
        target = self.root / (slug + ".html")
        if target.is_symlink():
            raise ValueError("site_symlink_denied")
        return target

    @staticmethod
    def _content(html: str) -> bytes:
        if not isinstance(html, str):
            raise ValueError("site_html_invalid")
        data = html.encode("utf-8")
        if not data or len(data) > 2 * 1024 * 1024:
            raise ValueError("site_html_size_invalid")
        return data

    def publish(self, slug: str, html: str) -> str:
        target = self._target(slug)
        data = self._content(html)
        digest = hashlib.sha256(data).hexdigest()
        # Same bytes at the same target are idempotent. Different bytes are
        # atomically replaced, never partially visible to the web server.
        if self.verify(slug, digest):
            return digest
        fd, tmp = tempfile.mkstemp(prefix=".publish-", dir=self.root)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), 0o644)
                os.fsync(stream.fileno())
            os.replace(tmp, target)
            dir_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        if not self.verify(slug, digest):
            raise RuntimeError("site_readback_mismatch")
        return digest

    def verify(self, slug: str, digest: str) -> bool:
        target = self._target(slug)
        try:
            with target.open("rb") as stream:
                data = stream.read(2 * 1024 * 1024 + 1)
        except FileNotFoundError:
            return False
        return len(data) <= 2 * 1024 * 1024 and hashlib.sha256(data).hexdigest() == digest

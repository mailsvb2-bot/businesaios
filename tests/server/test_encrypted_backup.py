"""The backup script end to end: real encryption, a live SQLite file, a local S3 stand-in, and refusal to report a bad copy."""
from __future__ import annotations

import http.server
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/server/encrypted_backup.sh"
pytestmark = pytest.mark.skipif(not all(map(shutil.which, ("age", "age-keygen", "curl"))), reason="age and curl are required")


@pytest.fixture
def host(tmp_path):
    data = tmp_path / "data"
    (data / "security").mkdir(parents=True)
    (data / "security/key.json").write_text("SECRET-MARK")
    live = sqlite3.connect(data / "events.db")
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("CREATE TABLE t (v)")
    live.execute("INSERT INTO t VALUES ('SECRET-MARK')")
    live.commit()  # stays in the WAL file: a plain copy of events.db would lose it
    key = tmp_path / "id.key"
    subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
    env = {"PATH": os.environ["PATH"], "PYTHON_BIN": sys.executable, "BAI_BACKUP_DIR": str(tmp_path / "copies"), "BAI_BACKUP_SOURCE_DIR": str(data),
           "BAI_BACKUP_AGE_RECIPIENT": re.search(r"age1\w+", key.read_text())[0], "BAI_BACKUP_AGE_IDENTITY_FILE": str(key), "TMPDIR": str(tmp_path),
           "POSTGRES_DSN": os.environ.get("BAI_TEST_BACKUP_POSTGRES_DSN", "")}

    def run(action, **change):
        out = subprocess.run(["bash", str(SCRIPT), action], env={**env, **change}, capture_output=True, text=True, timeout=60)
        return out.returncode, out.stdout + out.stderr

    yield run, tmp_path / "copies", tmp_path
    live.close()


def test_copy_is_encrypted_complete_and_readable_with_the_private_key(host):
    run, copies, tmp = host
    assert run("freshness") == (1, "BUSINESAIOS_BACKUP_FAILED:no_backup\n")
    code, out = run("backup")
    assert code == 0, out
    copy, = copies.glob("*.tar.age")
    assert b"SECRET-MARK" not in copy.read_bytes() and copy.stat().st_mode & 0o077 == 0
    assert run("freshness")[0] == 0 and "RESTORE_CHECK_OK" in run("restore-check")[1]
    subprocess.run(f"age -d -i {tmp}/id.key {copy} | tar x -C {copies}", shell=True, check=True)
    assert sqlite3.connect(copies / "data/events.db").execute("SELECT v FROM t").fetchall() == [("SECRET-MARK",)]
    assert not list(tmp.glob("tmp.*")) and not list(copies.glob(".*partial"))


def test_missing_key_stale_and_damaged_copies_are_reported(host):
    run, copies, _ = host
    assert run("backup", BAI_BACKUP_AGE_RECIPIENT="")[0] == 1 and not list(copies.glob("*"))
    assert "s3_url_must_be_https" in run("backup", BAI_BACKUP_S3_URL="http://example.com/b")[1]
    run("backup")
    copy, = copies.glob("*.tar.age")
    os.utime(copy, (time.time() - 9000 * 2,) * 2)
    assert "stale" in run("freshness")[1]
    with copy.open("ab") as handle:
        handle.write(b"x")
    assert "checksum" in run("freshness")[1] and run("restore-check")[0] != 0


def test_upload_is_signed_and_verified(host):
    run, _, _ = host
    stored, seen, broken = {}, [], []

    class S3(http.server.BaseHTTPRequestHandler):
        def do_PUT(self):
            seen.append(self.headers.get("Authorization", ""))
            stored[self.path] = self.rfile.read(int(self.headers["Content-Length"]))[: 10 if broken else None]
            self.send_response(200)
            self.end_headers()

        def do_HEAD(self):
            self.send_response(200 if self.path in stored else 404)
            self.send_header("Content-Length", str(len(stored.get(self.path, b""))))
            self.end_headers()

        def log_message(self, *args):
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), S3)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    s3 = {"BAI_BACKUP_S3_URL": f"http://127.0.0.1:{server.server_port}/bucket", "BAI_BACKUP_S3_ACCESS_KEY": "id", "BAI_BACKUP_S3_SECRET_KEY": "top-secret",
          "BAI_BACKUP_S3_ALLOW_LOOPBACK_HTTP": "1", "no_proxy": "127.0.0.1"}
    try:
        code, out = run("backup", **s3)
        assert code == 0 and "top-secret" not in out, out
        assert len(stored) == 2 and all(a.startswith("AWS4-HMAC-SHA256 Credential=id/") for a in seen)
        assert run("freshness", **s3)[0] == 0
        stored.clear()
        assert run("freshness", **s3)[0] == 1
        broken.append(True)
        time.sleep(1.1)
        assert "s3_size_mismatch" in run("backup", **s3)[1]
    finally:
        server.shutdown()


def test_units_run_unprivileged_and_are_opt_in():
    for name in ("businesaios-backup", "businesaios-backup-freshness"):
        service = (ROOT / f"deploy/systemd/{name}.service").read_text()
        assert "User=businesaios" in service and "ProtectSystem=strict" in service and "encrypted_backup.sh" in service
        assert f"Unit={name}.service" in (ROOT / f"deploy/systemd/{name}.timer").read_text()
    assert 'ENABLE_BACKUPS="${ENABLE_BACKUPS:-0}"' in (ROOT / "deploy/systemd/install.sh").read_text()

#!/usr/bin/env bash
# Encrypted backups of the whole installation: PostgreSQL (when POSTGRES_DSN is set) and the runtime data directory.
#   encrypted_backup.sh backup         create, verify, upload to S3 (when configured), drop expired local copies
#   encrypted_backup.sh freshness      fail when the newest copy (the uploaded one, when S3 is configured) is too old
#   encrypted_backup.sh restore-check  decrypt the newest local copy and prove that it can be read back
# Only the public age key lives on this server. Plain data exists only in a private temporary directory.
set -Eeuo pipefail
umask 077

ACTION="${1:-backup}"
DIR="${BAI_BACKUP_DIR:-/var/lib/businesaios-backup}"
SOURCE="${BAI_BACKUP_SOURCE_DIR:-${DATA_DIR:-/var/lib/businesaios/runtime}}"
PYTHON="${PYTHON_BIN:-/opt/businesaios/.venv/bin/python}"
KEEP_DAYS="${BAI_BACKUP_RETENTION_DAYS:-14}"
MAX_AGE_MINUTES="${BAI_BACKUP_MAX_AGE_MINUTES:-150}"
S3_URL="${BAI_BACKUP_S3_URL:-}" # https://endpoint/bucket[/prefix]

fail() { echo "BUSINESAIOS_BACKUP_FAILED:$1" >&2; exit 1; }

[[ "$KEEP_DAYS" =~ ^[1-9][0-9]{0,3}$ && "$MAX_AGE_MINUTES" =~ ^[1-9][0-9]{0,5}$ ]] || fail "invalid_retention_or_age"
if [[ -n "$S3_URL" ]]; then
  [[ "$S3_URL" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._/-]+$ || "${BAI_BACKUP_S3_ALLOW_LOOPBACK_HTTP:-0}:$S3_URL" == 1:http://127.0.0.1:* ]] || fail "s3_url_must_be_https"
  [[ -n "${BAI_BACKUP_S3_ACCESS_KEY:-}" && -n "${BAI_BACKUP_S3_SECRET_KEY:-}" ]] || fail "s3_credentials_missing"
fi

WORK="$(mktemp -d)"
PARTIAL=""
trap 'rm -rf "$WORK"; [[ -z "$PARTIAL" ]] || rm -f "$PARTIAL"' EXIT

s3() { # credentials travel through a private config file, never through the process list
  printf 'user = "%s:%s"\naws-sigv4 = "aws:amz:%s:s3"\n' "$BAI_BACKUP_S3_ACCESS_KEY" "$BAI_BACKUP_S3_SECRET_KEY" "${BAI_BACKUP_S3_REGION:-ru-central1}" >"$WORK/s3.conf"
  curl --config "$WORK/s3.conf" --silent --show-error --fail --connect-timeout 15 --max-time 2400 "$@"
}

newest() { [[ ! -d "$DIR" ]] || find "$DIR" -maxdepth 1 -type f -name 'businesaios-*.tar.age' -printf '%f\n' | sort | tail -n 1; }

backup() {
  [[ "${BAI_BACKUP_AGE_RECIPIENT:-}" =~ ^age1[0-9a-z]{50,100}$ ]] || fail "age_recipient_missing"
  [[ -n "${POSTGRES_DSN:-}" || -d "$SOURCE" ]] || fail "nothing_to_back_up"
  mkdir -p "$DIR" "$WORK/data"
  if [[ -n "${POSTGRES_DSN:-}" ]]; then
    PGSERVICEFILE="$WORK/pg_service.conf" "$PYTHON" -c '
import os
from psycopg.conninfo import conninfo_to_dict
with open(os.environ["PGSERVICEFILE"], "w") as out:
    out.write("[backup]\n" + "".join(f"{k}={v}\n" for k, v in conninfo_to_dict(os.environ["POSTGRES_DSN"]).items()))'
    PGSERVICEFILE="$WORK/pg_service.conf" pg_dump --format=custom --no-owner --no-privileges --dbname=service=backup --file="$WORK/postgres.dump"
    pg_restore --list "$WORK/postgres.dump" >/dev/null || fail "postgres_dump_unreadable"
    rm -f "$WORK/pg_service.conf"
  fi
  if [[ -d "$SOURCE" ]]; then # a live SQLite file is copied through its own backup API, everything else as is
    "$PYTHON" -I -c '
import shutil, sqlite3, sys
from contextlib import closing
from pathlib import Path
source, target = Path(sys.argv[1]), Path(sys.argv[2])
for path in sorted(source.rglob("*")):
    if path.is_symlink() or not path.is_file() or path.name.endswith(("-wal", "-shm", "-journal")):
        continue
    out = target / path.relative_to(source)
    out.parent.mkdir(parents=True, exist_ok=True)
    with path.open("rb") as handle:
        live = handle.read(16) == b"SQLite format 3\x00"
    if not live:
        shutil.copy2(path, out)
        continue
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=60)) as db, closing(sqlite3.connect(out)) as copy:
        db.backup(copy)
        if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise SystemExit(f"sqlite copy is damaged: {path.name}")' "$SOURCE" "$WORK/data" || fail "runtime_data_copy"
  fi
  local name
  name="businesaios-$(date -u +%Y%m%dT%H%M%SZ).tar.age"
  PARTIAL="$DIR/.$name.partial"
  local -a parts=(data)
  [[ ! -f "$WORK/postgres.dump" ]] || parts+=(postgres.dump)
  (cd "$WORK" && find "${parts[@]}" -type f -print0 | sort -z | xargs -0 -r sha256sum) >"$WORK/SHA256SUMS"
  [[ -s "$WORK/SHA256SUMS" ]] || fail "nothing_to_back_up"
  tar --create --file=- --directory="$WORK" SHA256SUMS "${parts[@]}" | age --encrypt --recipient "$BAI_BACKUP_AGE_RECIPIENT" >"$PARTIAL"
  [[ "$(head -c 21 "$PARTIAL")" == "age-encryption.org/v1" ]] || fail "result_is_not_encrypted"
  mv "$PARTIAL" "$DIR/$name"
  PARTIAL=""
  (cd "$DIR" && sha256sum "$name" >"$name.sha256")
  if [[ -n "$S3_URL" ]]; then
    s3 --upload-file "$DIR/$name" "$S3_URL/$name" >/dev/null || fail "s3_upload"
    s3 --upload-file "$DIR/$name.sha256" "$S3_URL/$name.sha256" >/dev/null || fail "s3_upload"
    remote_matches "$name" || fail "s3_size_mismatch"
  fi
  # Old local copies go only after a new one is complete; remote retention belongs to the bucket lifecycle.
  find "$DIR" -maxdepth 1 -type f -name 'businesaios-*.tar.age*' -mtime "+$KEEP_DAYS" ! -name "$name*" -delete
  echo "BUSINESAIOS_BACKUP_OK:$name"
}

remote_matches() {
  local size
  size="$(s3 --head "$S3_URL/$1" | tr -d '\r' | awk 'tolower($1) == "content-length:" {print $2}' | tail -n 1)"
  [[ -n "$size" && "$size" == "$(stat -c %s "$DIR/$1")" ]]
}

freshness() {
  local name age
  name="$(newest)"
  [[ -n "$name" ]] || fail "no_backup"
  (cd "$DIR" && sha256sum --check --status "$name.sha256") || fail "checksum"
  age=$((($(date +%s) - $(stat -c %Y "$DIR/$name")) / 60))
  ((age <= MAX_AGE_MINUTES)) || fail "stale:${age}_minutes"
  [[ -z "$S3_URL" ]] || remote_matches "$name" || fail "not_uploaded"
  echo "BUSINESAIOS_BACKUP_FRESH:$name:${age}_minutes"
}

restore_check() { # the private key is brought for the check only: BAI_BACKUP_AGE_IDENTITY_FILE
  local name
  name="$(newest)"
  [[ -n "$name" ]] || fail "no_backup"
  [[ -r "${BAI_BACKUP_AGE_IDENTITY_FILE:-}" ]] || fail "identity_file_missing"
  age --decrypt --identity "$BAI_BACKUP_AGE_IDENTITY_FILE" "$DIR/$name" | tar --extract --file=- --directory="$WORK" || fail "decrypt"
  (cd "$WORK" && sha256sum --check --quiet SHA256SUMS) || fail "contents"
  [[ ! -f "$WORK/postgres.dump" ]] || pg_restore --file=/dev/null "$WORK/postgres.dump" || fail "postgres_dump_unreadable"
  echo "BUSINESAIOS_RESTORE_CHECK_OK:$name"
}

case "$ACTION" in
  backup) backup ;;
  freshness) freshness ;;
  restore-check) restore_check ;;
  *) echo "usage: $0 backup|freshness|restore-check" >&2; exit 64 ;;
esac

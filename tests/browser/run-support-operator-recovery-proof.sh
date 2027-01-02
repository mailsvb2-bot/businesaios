#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd);cd "$ROOT"
: "${PROOF_CHROMIUM:?Supply Chromium}"
: "${PROOF_PYTHON:=python3}"
N="${PROOF_NODE_MODULES:-$ROOT/frontend/node_modules}"
R=$(mktemp -d "${TMPDIR:-/tmp}/bai-support-consent-proof-XXXXXX")
NODE_PATH="$N" "$N/esbuild/bin/esbuild" tests/browser/support-operator-recovery-fixture.jsx --bundle --format=esm --outfile="$R/bundle.js" --jsx=automatic
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=127.0.0.1' -addext 'subjectAltName=IP:127.0.0.1' -keyout "$R/key.pem" -out "$R/cert.pem" >/dev/null 2>&1
mkdir -p "$R/home"
env -i PATH="$PATH" HOME="$R/home" LANG=C.UTF-8 PYTHONPATH="$ROOT" APP_ENV=dev BUSINESAIOS_ALLOW_NETWORK=0 PROOF_OPERATOR=1 PROOF_POSTGRES_DSN="${PROOF_POSTGRES_DSN:-}" "$PROOF_PYTHON" tests/browser/support_consent_fixture.py "$R" > "$R/server.log" 2>&1 & pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT
PORT=""
for _ in $(seq 1 50);do PORT=$(awk '/SUPPORT_PROOF_PORT /{print $2;exit}' "$R/server.log");[[ -n "$PORT" ]] && break;kill -0 "$pid" || { tail -30 "$R/server.log";exit 1; };sleep 1;done
[[ "$PORT" =~ ^[0-9]+$ ]]
for _ in $(seq 1 30);do curl --noproxy '*' --cacert "$R/cert.pem" -fsS -o /dev/null "https://127.0.0.1:$PORT/__fixture__/scope" 2>/dev/null && break;sleep 1;done
NODE_EXTRA_CA_CERTS="$R/cert.pem" PROOF_UI="https://127.0.0.1:$PORT" PW_MODULE="$N/@playwright/test/index.mjs" PROOF_CHROMIUM="$PROOF_CHROMIUM" node tests/browser/support-operator-recovery-browser-proof.mjs > "$R/browser.log" 2>&1 || { tail -30 "$R/browser.log";tail -15 "$R/server.log";exit 1; }
cat "$R/browser.log"

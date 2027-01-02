#!/usr/bin/env bash
# Real signed SQLite or isolated PostgreSQL API + owner component in loopback Chromium.
# Run with PROOF_CHROMIUM and PROOF_PYTHON; width 1=desktop, 0=phone.
# All data is synthetic; no production login or provider calls.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"
: "${PROOF_CHROMIUM:?Supply an existing sandbox-capable Chromium executable}"
: "${PROOF_PYTHON:=python3}"
WIDTH=${1:-1}; [[ "$WIDTH" == 0 || "$WIDTH" == 1 ]]
N="$ROOT/frontend/node_modules"
R=$(mktemp -d "${TMPDIR:-/tmp}/businessaios-service-page-proof-XXXXXX")
printf 'Isolated proof: %s\n' "$R"
mkdir -p "$R/data"
NODE_PATH="$N" "$N/esbuild/bin/esbuild" tests/browser/service-operations-page-fixture.jsx --bundle --format=esm --outfile="$R/bundle.js" --jsx=automatic --define:import.meta.env='{}'
cp frontend/src/styles.css "$R/styles.css"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=127.0.0.1' -addext 'subjectAltName=IP:127.0.0.1' -keyout "$R/key.pem" -out "$R/cert.pem" >/dev/null 2>&1
PORT=$("$PROOF_PYTHON" - <<'PY'
import socket
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    print(sock.getsockname()[1])
PY
)
# Do not inherit credentials, remote provider settings or production database.
backend=(STORAGE_BACKEND=sqlite)
if [[ -n "${PROOF_POSTGRES_DSN:-}" ]]; then
 backend=(STORAGE_BACKEND=postgres "POSTGRES_DSN=$PROOF_POSTGRES_DSN" BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE=1)
fi
env -i PATH="$PATH" LANG=C.UTF-8 HOME="$R/data/home" XDG_CONFIG_HOME="$R/data/xdg" APP_ENV=dev "${backend[@]}" \
 DATA_DIR="$R/data" BUSINESAIOS_DATA_DIR="$R/data" BUSINESAIOS_HOME="$R/data/home" RUNTIME_DIR="$R/data/runtime" TENANT_ID=parent-tenant ENV=dev RUN_MODE=demo \
 BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH="$R/data/master.key" API_CONTROL_PLANE_API_KEY_PEPPER=booking-proof-pepper BUSINESAIOS_API_IDEMPOTENCY_PATH="$R/data/api-idem.db" \
 BUSINESAIOS_API_KEY_STORE_PATH="$R/data/keys.json" BUSINESAIOS_TENANT_REGISTRY_PATH="$R/data/tenants.json" BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED=1 BAI_BUSINESS_ROLE_BINDINGS_ENABLED=1 BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED=1 \
 BUSINESAIOS_ALLOW_NETWORK=0 PYTHONPATH="$ROOT" "$PROOF_PYTHON" tests/browser/service_operations_page_fixture.py "$R" "$PORT" > "$R/server.log" 2>&1 & pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
ready=false
for _ in $(seq 1 100); do
 if curl --noproxy '*' --cacert "$R/cert.pem" -fsS -o /dev/null "https://127.0.0.1:$PORT/__fixture__/scope" 2>/dev/null; then ready=true; break; fi
 kill -0 "$pid" || { tail -30 "$R/server.log"; exit 1; }; sleep 1
done
[[ "$ready" == true ]] || { tail -30 "$R/server.log"; exit 1; }
PIN=$(openssl x509 -in "$R/cert.pem" -pubkey -noout | openssl pkey -pubin -outform DER | openssl dgst -sha256 -binary | openssl base64)
NODE_EXTRA_CA_CERTS="$R/cert.pem" PROOF_UI="https://127.0.0.1:$PORT" PROOF_TLS_PIN="$PIN" PW_MODULE="$N/playwright/index.mjs" PROOF_CHROMIUM="$PROOF_CHROMIUM" PROOF_DESKTOP="$WIDTH" node tests/browser/service-operations-page-proof.mjs > "$R/browser.log" 2>&1 || { tail -30 "$R/browser.log"; tail -15 "$R/server.log"; exit 1; }
cat "$R/browser.log"

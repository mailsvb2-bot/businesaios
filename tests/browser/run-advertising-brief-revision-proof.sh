#!/usr/bin/env bash
# Real signed advertising brief revision and actual desktop/mobile Chromium.
# All data synthetic, no external provider or financial I/O.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"
: "${PROOF_CHROMIUM:?Supply an existing sandbox-capable Chromium executable}"
: "${PROOF_PYTHON:=python3}"
N="${PROOF_NODE_MODULES:-$ROOT/frontend/node_modules}"
R=$(mktemp -d "${TMPDIR:-/tmp}/bai-advertising-brief-revision-proof-XXXXXX")
printf 'Isolated proof: %s\n' "$R"
pid=""
cleanup(){
 if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi
 # R was created solely by this invocation; never delete shared scratch.
 if [[ -d "$R" && ! -L "$R" && "$(basename "$R")" == bai-advertising-brief-revision-proof-* ]]; then rm -rf -- "$R"; fi
}
trap cleanup EXIT
mkdir -p "$R/data"
NODE_PATH="$N" "$N/esbuild/bin/esbuild" tests/browser/advertising-brief-revision-fixture.jsx --bundle --format=esm --outfile="$R/bundle.js" --jsx=automatic --define:import.meta.env='{"VITE_BAI_AD_CREATIVE_LIBRARY":"true"}'
cp frontend/src/styles.css "$R/styles.css"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=127.0.0.1' -addext 'subjectAltName=IP:127.0.0.1' -keyout "$R/key.pem" -out "$R/cert.pem" >/dev/null 2>&1
PORT=$("$PROOF_PYTHON" - <<'PY'
import socket
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    print(sock.getsockname()[1])
PY
)
backend=(STORAGE_BACKEND=sqlite)
if [[ -n "${PROOF_POSTGRES_DSN:-}" ]]; then
 backend=(STORAGE_BACKEND=postgres "POSTGRES_DSN=$PROOF_POSTGRES_DSN" BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE=1)
fi
env -i PATH="$PATH" LANG=C.UTF-8 HOME="$R/data/home" XDG_CONFIG_HOME="$R/data/xdg" APP_ENV=dev "${backend[@]}" \
 DATA_DIR="$R/data" BUSINESAIOS_DATA_DIR="$R/data" BUSINESAIOS_HOME="$R/data/home" RUNTIME_DIR="$R/data/runtime" TENANT_ID=parent-tenant ENV=dev RUN_MODE=demo \
 BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH="$R/data/master.key" API_CONTROL_PLANE_API_KEY_PEPPER=isolated-proof-pepper BUSINESAIOS_API_IDEMPOTENCY_PATH="$R/data/api-idem.db" \
 BUSINESAIOS_API_KEY_STORE_PATH="$R/data/keys.json" BUSINESAIOS_TENANT_REGISTRY_PATH="$R/data/tenants.json" BAI_BUSINESS_ROLE_BINDINGS_ENABLED=1 BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED=1 BAI_AD_CREATIVE_LIBRARY_ENABLED=true \
 BUSINESAIOS_ALLOW_NETWORK=0 PYTHONPATH="$ROOT" "$PROOF_PYTHON" tests/browser/advertising_brief_revision_fixture.py "$R" "$PORT" > "$R/server.log" 2>&1 & pid=$!
ready=false
for _ in $(seq 1 100); do
 if curl --noproxy '*' --cacert "$R/cert.pem" -fsS -o /dev/null "https://127.0.0.1:$PORT/__fixture__/scope" 2>/dev/null; then ready=true; break; fi
 kill -0 "$pid" || { tail -30 "$R/server.log"; exit 1; }; sleep 1
done
[[ "$ready" == true ]] || { tail -30 "$R/server.log"; exit 1; }
PIN=$(openssl x509 -in "$R/cert.pem" -pubkey -noout | openssl pkey -pubin -outform DER | openssl dgst -sha256 -binary | openssl base64)
NODE_EXTRA_CA_CERTS="$R/cert.pem" PROOF_UI="https://127.0.0.1:$PORT" PROOF_TLS_PIN="$PIN" PW_MODULE="$N/@playwright/test/index.mjs" PROOF_CHROMIUM="$PROOF_CHROMIUM" node tests/browser/advertising-brief-revision-browser-proof.mjs > "$R/browser.log" 2>&1 || { tail -30 "$R/browser.log"; tail -15 "$R/server.log"; exit 1; }
cat "$R/browser.log"

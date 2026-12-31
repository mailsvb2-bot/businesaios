#!/usr/bin/env bash
# Offline isolated acceptance. Requires previously installed Python, frontend
# dependencies, and an explicitly supplied sandbox-capable Chromium executable.
# This is a test host of the real AcquisitionPlanner, not a production login
# journey, release gate, live-provider check, or latency benchmark. Its only
# records and credentials are synthetic; use the fresh loopback SQLite fixture.
# Run github 1 for desktop, ted 0 for mobile. Logs remain in the isolated temp dir.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"
: "${PROOF_CHROMIUM:?Supply an existing sandbox-capable Chromium executable}"
: "${PROOF_PYTHON:=python3}"
PROVIDER=${1:-github}; DESKTOP=${2:-1}
[[ "$PROVIDER" == github || "$PROVIDER" == ted ]]
[[ "$DESKTOP" == 0 || "$DESKTOP" == 1 ]]
NODE_MODULES="$ROOT/frontend/node_modules"
R=$(mktemp -d "${TMPDIR:-/tmp}/businessaios-market-intent-proof-XXXXXX")
printf 'Isolated proof: %s\n' "$R"
mkdir -p "$R/data"
NODE_PATH="$NODE_MODULES" "$NODE_MODULES/esbuild/bin/esbuild" tests/browser/market-hypothesis-fixture.jsx \
  --bundle --format=esm --outfile="$R/bundle.js" --jsx=automatic --define:import.meta.env='{}'
cat frontend/src/styles.css "$R/bundle.css" > "$R/styles.css"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=127.0.0.1' \
  -addext 'subjectAltName=IP:127.0.0.1' -keyout "$R/key.pem" -out "$R/cert.pem" >/dev/null 2>&1
P=$("$PROOF_PYTHON" - <<'PY'
import socket
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    print(sock.getsockname()[1])
PY
)
# Do not inherit provider credentials, production DSNs, or server configuration.
env -i PATH="$PATH" LANG=C.UTF-8 APP_ENV=dev STORAGE_BACKEND=sqlite BUSINESAIOS_ALLOW_NETWORK=0 \
  DATA_DIR="$R/data" BUSINESAIOS_DATA_DIR="$R/data" BUSINESAIOS_HOME="$R/data/home" \
  RUNTIME_DIR="$R/data/runtime" TENANT_ID=parent-tenant ENV=dev RUN_MODE=demo \
  BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH="$R/data/master.key" API_CONTROL_PLANE_API_KEY_PEPPER=fixture \
  BUSINESAIOS_API_IDEMPOTENCY_PATH="$R/data/api-idem.db" BUSINESAIOS_API_KEY_STORE_PATH="$R/data/keys.json" \
  BUSINESAIOS_TENANT_REGISTRY_PATH="$R/data/tenants.json" PYTHONPATH="$ROOT:$ROOT/tests/market_intelligence" \
  "$PROOF_PYTHON" tests/browser/market_hypothesis_browser_fixture.py "$R" "$P" "$PROVIDER" > "$R/server.log" 2>&1 &
PID=$!
trap 'kill "$PID" 2>/dev/null || true' EXIT
ready=false
for _ in $(seq 1 100); do
  if curl --noproxy '*' --cacert "$R/cert.pem" -fsS -o /dev/null "https://127.0.0.1:$P/__fixture__/scope" 2>/dev/null; then
    ready=true; break
  fi
  kill -0 "$PID" || { tail -20 "$R/server.log"; exit 1; }
  sleep 1
done
[[ "$ready" == true ]] || { tail -20 "$R/server.log"; exit 1; }
PIN=$(openssl x509 -in "$R/cert.pem" -pubkey -noout | openssl pkey -pubin -outform DER | openssl dgst -sha256 -binary | openssl base64)
PROOF_BROWSER_TEST=market-hypothesis-owner-proof.mjs
if [[ "${PROOF_HISTORY:-0}" == 1 ]]; then PROOF_BROWSER_TEST=market-history-owner-proof.mjs; fi
NODE_EXTRA_CA_CERTS="$R/cert.pem" PROOF_UI="https://127.0.0.1:$P" PROOF_TLS_PIN="$PIN" \
  PW_MODULE="$NODE_MODULES/playwright/index.mjs" PROOF_CHROMIUM="$PROOF_CHROMIUM" \
  PROOF_DESKTOP="$DESKTOP" PROOF_PROVIDER="$PROVIDER" \
  node "tests/browser/${PROOF_BROWSER_TEST}" > "$R/browser.log" 2>&1 || { tail -25 "$R/browser.log"; tail -15 "$R/server.log"; exit 1; }
cat "$R/browser.log"

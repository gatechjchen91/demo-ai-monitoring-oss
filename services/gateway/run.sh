#!/usr/bin/env bash
set +e
cd "$(dirname "$0")"
ROOT=$(cd ../.. && pwd)
VENV="$ROOT/.venv"

if [[ -f "$ROOT/.env" ]]; then
  set -a; source "$ROOT/.env"; set +a
fi
if [[ -z "${NEW_RELIC_LICENSE_KEY:-}" ]]; then
  echo "[gateway] ERROR: NEW_RELIC_LICENSE_KEY not set." >&2
  exit 1
fi

export NEW_RELIC_CONFIG_FILE="./newrelic.ini"
export NEW_RELIC_APP_NAME="demo-aim-gateway"
PORT="${PORT:-8001}"
# Hostnames (not 127.0.0.1) so NR's service map doesn't create phantom
# "uninstrumented HTTPSERVICE" entities. Requires /etc/hosts entry:
#   127.0.0.1 demo-aim-gateway demo-aim-guardrail demo-aim-llm
# Falls back to 127.0.0.1 if hostnames don't resolve.
_resolve() {
  if getent hosts "$1" >/dev/null 2>&1 || dscacheutil -q host -a name "$1" 2>/dev/null | grep -q ip_address; then
    echo "$1"
  else
    echo "127.0.0.1"
  fi
}
GUARDRAIL_HOST="$(_resolve demo-aim-guardrail)"
LLM_HOST="$(_resolve demo-aim-llm)"
export GUARDRAIL_URL="${GUARDRAIL_URL:-http://${GUARDRAIL_HOST}:8002}"
export LLM_URL="${LLM_URL:-http://${LLM_HOST}:8003}"
echo "[gateway] guardrail → $GUARDRAIL_URL"
echo "[gateway] llm       → $LLM_URL"

while true; do
  "$VENV/bin/newrelic-admin" run-program \
    "$VENV/bin/uvicorn" app:app --host 0.0.0.0 --port "$PORT"
  code=$?
  if [[ $code -eq 0 || $code -eq 143 ]]; then
    echo "[gateway] exit $code — relaunching in 1s"
    sleep 1
  else
    echo "[gateway] crash exit $code"
    exit $code
  fi
done

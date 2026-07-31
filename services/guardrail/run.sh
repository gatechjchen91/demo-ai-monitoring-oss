#!/usr/bin/env bash
set +e
cd "$(dirname "$0")"
ROOT=$(cd ../.. && pwd)
VENV="$ROOT/.venv"

if [[ -f "$ROOT/.env" ]]; then
  set -a; source "$ROOT/.env"; set +a
fi
if [[ -z "${NEW_RELIC_LICENSE_KEY:-}" ]]; then
  echo "[guardrail] ERROR: NEW_RELIC_LICENSE_KEY not set." >&2
  exit 1
fi

export NEW_RELIC_CONFIG_FILE="./newrelic.ini"
export NEW_RELIC_APP_NAME="demo-aim-guardrail"
PORT="${GUARDRAIL_PORT:-8002}"

while true; do
  "$VENV/bin/newrelic-admin" run-program \
    "$VENV/bin/uvicorn" app:app --host 127.0.0.1 --port "$PORT"
  code=$?
  if [[ $code -eq 0 || $code -eq 143 ]]; then
    echo "[guardrail] exit $code — relaunching in 1s"
    sleep 1
  else
    echo "[guardrail] crash exit $code"
    exit $code
  fi
done

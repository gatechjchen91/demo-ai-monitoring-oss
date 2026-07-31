#!/usr/bin/env bash
# LLM service launcher. Called by root run.sh; can also be invoked standalone.
set +e
cd "$(dirname "$0")"

ROOT=$(cd ../.. && pwd)
VENV="$ROOT/.venv"

if [[ -f "$ROOT/.env" ]]; then
  set -a; source "$ROOT/.env"; set +a
fi

if [[ -z "${NEW_RELIC_LICENSE_KEY:-}" ]]; then
  echo "[llm] ERROR: NEW_RELIC_LICENSE_KEY not set." >&2
  exit 1
fi

export NEW_RELIC_CONFIG_FILE="./newrelic.ini"
export NEW_RELIC_APP_NAME="demo-aim-llm"
PORT="${LLM_PORT:-8003}"

while true; do
  "$VENV/bin/newrelic-admin" run-program \
    "$VENV/bin/uvicorn" app:app --host 127.0.0.1 --port "$PORT"
  code=$?
  if [[ $code -eq 0 || $code -eq 143 ]]; then
    echo "[llm] exit $code — relaunching in 1s"
    sleep 1
  else
    echo "[llm] crash exit $code"
    exit $code
  fi
done

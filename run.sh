#!/usr/bin/env bash
# Orchestrator — boots gateway + guardrail + llm in parallel.
#
# Ports:
#   gateway   8001   (user-facing, serves UI + Browser Agent)
#   guardrail 8002   (internal)
#   llm       8003   (internal)
#
# `stop` subcommand kills everything. Otherwise runs in foreground and tails
# each service's stdout/stderr with a prefix.
set -uo pipefail
cd "$(dirname "$0")"

LOG_DIR=/tmp/demo-aim-logs
mkdir -p "$LOG_DIR"

# ── Load shared .env so license key is available to sanity check ──
if [[ -f .env ]]; then
  set -a; source .env; set +a
fi
if [[ "${1:-}" != "stop" && -z "${NEW_RELIC_LICENSE_KEY:-}" ]]; then
  echo "ERROR: NEW_RELIC_LICENSE_KEY not set. Copy .env.example → .env." >&2
  exit 1
fi

# ── Find processes to kill ────────────────────────────────────
kill_all() {
  echo "[stop] killing existing demo-aim processes…"
  pkill -f "uvicorn app:app.*--port 800[123]" 2>/dev/null
  pkill -f "newrelic-admin run-program" 2>/dev/null
  pkill -f "services/gateway/run.sh" 2>/dev/null
  pkill -f "services/guardrail/run.sh" 2>/dev/null
  pkill -f "services/llm/run.sh" 2>/dev/null
  sleep 1
}

if [[ "${1:-}" == "stop" ]]; then
  kill_all
  echo "[stop] done."
  exit 0
fi

kill_all

# ── Start all 3, prefixed output ─────────────────────────────
echo "[run] booting 3 services (gateway, guardrail, llm) → http://localhost:8001"
echo "[run] logs in $LOG_DIR/*.log and prefixed on this terminal"

# Start order: llm → guardrail → gateway (downstream first so gateway has
# everything ready when it proxies). Each runs in its own process group so
# Ctrl-C at this level takes them all down.
( ./services/llm/run.sh       2>&1 | tee "$LOG_DIR/llm.log"       | sed -u 's/^/[llm]       /' ) &
PID_LLM=$!
( ./services/guardrail/run.sh 2>&1 | tee "$LOG_DIR/guardrail.log" | sed -u 's/^/[guardrail] /' ) &
PID_GUARDRAIL=$!
( ./services/gateway/run.sh   2>&1 | tee "$LOG_DIR/gateway.log"   | sed -u 's/^/[gateway]   /' ) &
PID_GATEWAY=$!

trap 'echo; echo "[run] shutdown requested"; kill_all; exit 0' INT TERM

echo "[run] pids: llm=$PID_LLM guardrail=$PID_GUARDRAIL gateway=$PID_GATEWAY"
echo "[run] Ctrl-C to stop all."
wait

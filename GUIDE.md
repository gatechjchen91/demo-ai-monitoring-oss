# Install & Demo Guide

Step-by-step instructions for getting this running and giving the demo.
For the architecture, ports, and endpoint reference, see [README.md](README.md) — this
file is the walkthrough.

## 1. Prerequisites

- Python 3.10+
- A New Relic account (free tier works)
- At least one LLM provider API key — OpenAI, Anthropic, or Gemini

## 2. Install

```bash
git clone <this-repo-url> demo-ai-monitoring
cd demo-ai-monitoring
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Open `.env` and fill in:

| Variable | Where to get it |
|---|---|
| `NEW_RELIC_LICENSE_KEY` | one.newrelic.com → API keys → INGEST - LICENSE |
| `NEW_RELIC_USER_API_KEY` | one.newrelic.com → API keys → User |
| `NEW_RELIC_ACCOUNT_ID` | one.newrelic.com → account picker (numeric ID) |
| `OPENAI_API_KEY` | platform.openai.com → API keys |
| `ANTHROPIC_API_KEY` | console.anthropic.com → API keys |
| `GEMINI_API_KEY` | aistudio.google.com → Get API key |

You don't need all three LLM keys — set the one(s) you'll demo. Leave the
rest blank; picking an unconfigured provider in the chat UI will just error.

## 3. Run

```bash
./run.sh
```

This boots all three services (llm → guardrail → gateway) and tails their
logs with a `[gateway]`/`[guardrail]`/`[llm]` prefix. Wait for:

```
[gateway]   Uvicorn running on http://0.0.0.0:8001
```

Then open **http://localhost:8001**.

`Ctrl-C` or `./run.sh stop` shuts everything down.

## 4. Give the demo

Do this in order — each step sets up the next.

### 4.1 — Send a prompt, show it working

1. In the chat UI, pick a provider/model from the dropdown (whichever key
   you configured).
2. Send a normal prompt (e.g. "explain distributed tracing in one sentence").
3. You should see the response stream back. This confirms the whole chain —
   browser → gateway → guardrail → llm → provider — is wired up.

### 4.2 — Show how the Browser Agent got there

Open **http://localhost:8001/install** in a second tab. This page walks
through, with real file contents:

1. The NerdGraph-generated Browser snippet (`static/nr-browser-snippet.html`)
2. The 6-line injection in `services/gateway/app.py` that pastes it into
   every served page's `<head>`
3. What the browser actually receives (first few hundred bytes of served HTML)

Good talking point: **no middleware, no auto-instrument magic** — just a
snippet read from disk and string-inserted at request time. Point out
`browser_monitoring.auto_instrument = false` in `services/gateway/newrelic.ini`
— that's what stops the Python agent from also injecting its own (which
would fight with the manual one).

> If `static/nr-browser-snippet.html` doesn't exist yet (it's gitignored —
> everyone generates their own), this page still works but shows
> "(missing)". Generate one for your account via one.newrelic.com → Browser
> → Add data → copy the Pro+SPA loader snippet, and save it at that path.

### 4.3 — Tour New Relic while it's healthy

Send 3–5 more prompts (mix providers if you have multiple keys), then in NR:

- **APM → demo-aim-gateway / demo-aim-guardrail / demo-aim-llm** — three
  separate entities, each with its own throughput/latency/error charts.
- **Distributed Tracing** — open a trace from any of the three; you should
  see a 4-span waterfall: Browser → Gateway → Guardrail → LLM.
- **APM → demo-aim-llm → AI Monitoring** — `LlmChatCompletionSummary` /
  `LlmChatCompletionMessage` events: model, provider, token counts, duration,
  time-to-first-token.
- **Browser → demo-aim-frontend** — PageView + AjaxRequest events for the
  chat UI itself.

This is your "everything's healthy" baseline — the picture you'll contrast
against in the next step.

### 4.4 — Break something on purpose

Click the **scenario pill** (top of the chat UI) to open the scenario
picker. There are three:

| Scenario | What it does | What to point at in NR |
|---|---|---|
| **Healthy** | No injection (the baseline) | Clean traces, low p95, zero errors |
| **Slow guardrail** | Guardrail sleeps 3s on every request | Gateway p95 > 3s; trace shows the guardrail span dominating; service map turns that node red |
| **LLM errors (502)** | LLM service 502s on every request | Gateway error rate → 100%; APM → Errors; trace shows the 502 originating from demo-aim-llm; Browser AjaxRequests show `httpResponseCode=502` |

Two ways to run a scenario:

- **Manual** — click **"Switch now"** next to a scenario, then send a few
  prompts yourself and narrate what you're clicking on in NR as the data
  arrives.
- **Auto-demo** — click **"Auto-demo →"** next to a problem scenario. This
  runs unattended: sends baseline traffic on Healthy, switches (which drops
  a **deployment marker** in NR — good for a "which deploy caused this"
  story), then sends scenario traffic. Watch the progress bar in the UI, or
  just narrate live in NR while it runs.

Switch back to **Healthy** when you're done to reset the baseline for the
next run-through.

### 4.5 — Background traffic (optional)

If you want charts populated between live demo segments (e.g. during a Q&A,
or before a scheduled demo starts), click the **loadgen** pill to toggle a
background thread that sends one request roughly every 30s, tagged
`user_id=loadgen`. It runs in whatever scenario is currently active —
turn it off before switching scenarios if you don't want it muddying a
clean before/after comparison.

### 4.6 — "Say the magic word"

Send a prompt containing the literal word **`SLOW`** (e.g.
`"SLOW: summarize the plot of Hamlet"`) at any time, in any scenario — the
guardrail deterministically sleeps 5s on that one request regardless of the
`GUARDRAIL_LATENCY_RATE` setting. Useful for rehearsing the "slow trace"
story on demand instead of waiting for the random 20% chance to hit.

## 5. Optional: dashboard + alerts

```bash
python3 scripts/create_dashboard.py   # 3-page NR dashboard: Service Overview / AI Monitoring / Browser & Logs
python3 scripts/setup_alerts.py       # alert policy + 3 NRQL conditions tuned to the scenarios above
```

Both read `NEW_RELIC_USER_API_KEY` / `NEW_RELIC_ACCOUNT_ID` from `.env` and
are idempotent — safe to re-run, they skip anything already created. Run
these once before your first demo so the dashboard is ready to pull up
alongside the live UI.

## 6. Clean up

```bash
./run.sh stop
```

Kills all three services. Nothing else to tear down — no containers, no
background cron.

## Troubleshooting

See the [Troubleshooting table in README.md](README.md#troubleshooting) for
the common failure modes (no data in NR, 401s, service exits immediately,
Browser Agent missing).

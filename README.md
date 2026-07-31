# NR AI Monitoring Demo — Distributed Edition

A 3-service chat stack for demoing **AI Monitoring + Distributed Tracing + Browser**
in New Relic. Talks directly to OpenAI, Anthropic, and Gemini using your own
API keys.

**New here?** See [GUIDE.md](GUIDE.md) for step-by-step install + demo
instructions. This README is the reference doc.

## Architecture

```
┌────────────────┐
│   Browser      │  NR Browser Agent auto-injected
│   (Chat UI)    │  → fetch() carries traceparent
└────────┬───────┘
         │
         ▼
┌────────────────┐    ┌───────────────────┐    ┌─────────────────┐
│  Gateway       │───→│  Guardrail        │───→│  LLM            │
│  8001          │    │  8002             │    │  8003           │
│  demo-aim-     │    │  demo-aim-        │    │  demo-aim-llm   │
│  gateway       │    │  guardrail        │    │                 │
│  serves UI     │    │  PII redaction    │    │  OpenAI         │
│  + proxy       │    │  latency inject   │    │  Anthropic      │
│                │    │                   │    │  Gemini         │
└────────────────┘    └───────────────────┘    └────────┬────────┘
                                                        │
                                             AIM events emit here
```

Each service registers as its own APM app in New Relic. `requests` calls between
them auto-propagate W3C `traceparent`, giving a 3-span trace (plus browser span
for RUM → DT linking).

## Ports

| Service | Port | APM app name |
|---|---|---|
| gateway (user-facing) | **8001** | demo-aim-gateway |
| guardrail (internal) | 8002 | demo-aim-guardrail |
| llm (internal) | 8003 | demo-aim-llm |

## Setup

```bash
git clone <this-repo-url> demo-ai-monitoring
cd demo-ai-monitoring
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and fill in:

- `NEW_RELIC_LICENSE_KEY`, `NEW_RELIC_USER_API_KEY`, `NEW_RELIC_ACCOUNT_ID` — your New Relic account
- At least one of `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` — the LLM provider(s) you want to demo

### Getting API keys

| Provider | Where |
|---|---|
| New Relic license key | one.newrelic.com → API keys → INGEST - LICENSE |
| New Relic user key | one.newrelic.com → API keys → User |
| OpenAI | platform.openai.com → API keys |
| Anthropic | console.anthropic.com → API keys |
| Gemini | aistudio.google.com → Get API key |

You only need keys for the providers you actually plan to demo — the LLM
service will happily run with just one of the three set; picking an
unconfigured provider in the UI will error at call time.

## Run it

```bash
./run.sh                    # → http://localhost:8001
./run.sh stop               # kills all 3 services
```

`run.sh` orchestrates all 3: boots llm, guardrail, gateway in order; tails each
service's output prefixed with `[gateway]`/`[guardrail]`/`[llm]`. Ctrl-C takes
them all down.

## Demo flair — intentional noise for good stories

| Trigger | Effect | Where |
|---|---|---|
| `GUARDRAIL_LATENCY_RATE` (default 0.2) | 20% of requests sleep 1–3 s in guardrail | `services/guardrail/app.py` |
| Prompt contains the literal word `SLOW` | Guardrail deterministically sleeps 5 s | `services/guardrail/app.py` |
| `LLM_ERROR_RATE` (default 0.1) | 10% of LLM calls raise 502 | `services/llm/app.py` |

Set rates to `0` in the service's `run.sh` via env var if you want a clean demo.

### Demo script ideas

- **"Which hop is slow?"** — Send normal prompts, 1-in-5 will be slow. Open
  Distributed Tracing, pick a slow trace, point at the guardrail span →
  `guardrail.random_latency=true` custom attribute tells the story.
- **"Find my error spike"** — Send a few prompts. Some will 502 from LLM.
  Browser sees the 502 via Ajax monitoring; APM sees it on the LLM entity;
  the trace shows which service originated it.
- **"Slow prompt on demand"** — Say `"SLOW: summarize this"` → guardrail
  deterministically adds 5 s. Handy for rehearsal.

## What shows up in NR

| Where | What |
|---|---|
| **APM → demo-aim-gateway** | Entry-point transactions, Ajax from browser, runtime-telemetry toggle attributes |
| **APM → demo-aim-guardrail** | PII redaction counts, random-latency attributes |
| **APM → demo-aim-llm → AI Monitoring** | LlmChatCompletionSummary / Message events, tokens, models, errors |
| **Distributed Tracing** | Browser → Gateway → Guardrail → LLM (4-span waterfall) |
| **Browser app (auto-created)** | PageView, AjaxRequest, JavaScriptError events for the chat UI |

## Runtime telemetry controls (gateway)

| Endpoint | What |
|---|---|
| `GET /api/config` | Current state + account list (no license keys) |
| `PUT /api/config` | Body `{enabled?, account_id?}`. `enabled=false` stops AIM events at source via `newrelic.agent.ignore_transaction()`. Changing `account_id` writes `.env` and returns `restart_required: true`. |
| `POST /api/restart` | Graceful gateway restart. Guardrail/llm keep running with old license until you also restart them (`./run.sh stop && ./run.sh`). |

## Optional: dashboard + alerts

```bash
python3 scripts/create_dashboard.py   # creates a 3-page NR dashboard
python3 scripts/setup_alerts.py       # creates an alert policy + 3 conditions
```

Both read `NEW_RELIC_USER_API_KEY` and `NEW_RELIC_ACCOUNT_ID` from `.env` and
are idempotent — re-running skips anything already created.

## Troubleshooting

| Problem | Fix |
|---|---|
| No data showing up in NR | Check `NEW_RELIC_LICENSE_KEY` in `.env` is correct and your account has ingest permission. Check `services/*/newrelic_agent.log` to confirm each agent connected. |
| Service exits immediately on start | Run `pip install -r requirements.txt` to make sure deps are installed. Check the ports aren't already in use: `lsof -i :8001` (repeat for 8002/8003). |
| LLM call returns 401 | You're missing (or have a bad) API key for that provider — check `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` in `.env` matches the provider you picked in the UI. |
| Browser Agent never shows up in NR | The snippet lives at `static/nr-browser-snippet.html` and is injected by the gateway on every `GET /`. If that file doesn't exist yet, generate one for your own account via NR's Browser app setup flow (one.newrelic.com → Browser → Add data → copy the Pro+SPA loader snippet) and drop it at that path. |
| Want a clean demo with no injected noise | Set `GUARDRAIL_LATENCY_RATE=0` and `LLM_ERROR_RATE=0` as env vars before `./run.sh`. |

## Backups / rollback

If you're iterating on the services, keep your own `.bak` copies before big
refactors — they're gitignored here so they never accidentally get committed.

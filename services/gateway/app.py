"""Gateway service — user-facing entry point.

- Serves the chat UI + browser agent (NR auto-injects via browser_monitoring).
- /api/chat/* → calls guardrail, then LLM service. Streams LLM response.
- Keeps /api/providers, /api/config, /api/restart (runtime telemetry toggle + account switcher).

Distributed tracing: the NR Python agent auto-instruments `requests`, so calls
to guardrail and llm automatically propagate W3C traceparent + NR headers.
Browser agent auto-injects on HTML responses and adds traceparent to fetch()
calls, closing the loop end-to-end.

Run via: newrelic-admin run-program uvicorn app:app --port 8001
"""
from __future__ import annotations

import json
import os
import signal
import textwrap
import threading
import time
from pathlib import Path

import newrelic.agent
import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent.parent
STATIC_DIR = ROOT / "static"
ACCOUNTS_FILE = ROOT / "accounts.json"
RUNTIME_FILE = ROOT / "runtime_config.json"
ENV_FILE = ROOT / ".env"
NR_SNIPPET_FILE = STATIC_DIR / "nr-browser-snippet.html"
SCENARIO_FILE = ROOT / "demo_scenario.json"

# Each scenario is a tuple of (label, description, what_to_look_for_in_NR).
# Picked in the chat UI header; written to demo_scenario.json; guardrail and
# llm services read the file on every request so changes take effect instantly.
SCENARIOS: dict[str, dict[str, str]] = {
    "healthy": {
        "label": "Healthy",
        "description": "All systems normal. No latency or error injection. Use as the baseline before switching to a problem scenario.",
        "look_for": "Clean traces, low p95 latency, zero errors. The 'before' picture.",
    },
    "slow_guardrail": {
        "label": "Slow guardrail",
        "description": "Guardrail service injects 3s latency on every request. Simulates a slow downstream dependency (DB lookup, ML model, etc).",
        "look_for": "Gateway p95 > 3s. Distributed trace shows guardrail span dominating. Service map: guardrail node turns red.",
    },
    "llm_errors": {
        "label": "LLM errors (502)",
        "description": "LLM service returns 502 on every request. Simulates upstream provider rate-limit or outage.",
        "look_for": "Gateway error rate spikes to 100%. APM → Errors. Trace shows 502 from demo-aim-llm. Browser AjaxRequests show httpResponseCode=502.",
    },
    "slow_openai": {
        "label": "Slow OpenAI only",
        "description": "Only OpenAI calls get +4s injected at LLM service. Anthropic and Gemini stay normal. Classic 'one provider is slow' scenario.",
        "look_for": "AIM → facet by vendor: openai latency spikes, others flat. Distributed traces show LLM span time depends on the model.",
    },
}


def _read_scenario() -> str:
    try:
        return json.loads(SCENARIO_FILE.read_text()).get("scenario", "healthy")
    except (FileNotFoundError, json.JSONDecodeError):
        return "healthy"


def _write_scenario(scenario: str) -> None:
    SCENARIO_FILE.write_text(json.dumps({"scenario": scenario}, indent=2) + "\n")


# Cache the gateway's APM entity GUID after the first NerdGraph lookup.
_GATEWAY_GUID_CACHE: list[str] = []


def _get_gateway_entity_guid(api_key: str) -> str | None:
    """Look up demo-aim-gateway's APM entity GUID once, cache it."""
    if _GATEWAY_GUID_CACHE:
        return _GATEWAY_GUID_CACHE[0]
    try:
        r = requests.post(
            "https://api.newrelic.com/graphql",
            headers={"Api-Key": api_key, "Content-Type": "application/json"},
            json={"query": (
                '{ actor { entitySearch(query: "name = \'demo-aim-gateway\' '
                'AND domain = \'APM\'") { results { entities { guid } } } } }'
            )},
            timeout=10,
        )
        r.raise_for_status()
        ents = r.json()["data"]["actor"]["entitySearch"]["results"]["entities"]
        if ents:
            _GATEWAY_GUID_CACHE.append(ents[0]["guid"])
            return ents[0]["guid"]
    except (requests.RequestException, KeyError, IndexError):
        pass
    return None


def _create_deployment_marker(scenario: str, label: str, description: str) -> dict:
    """Best-effort: create a NR deployment marker on demo-aim-gateway when
    the demo scenario changes. Returns {ok, ...details}. Never raises."""
    api_key = os.environ.get("NEW_RELIC_USER_API_KEY", "").strip()
    if not api_key.startswith("NRAK-"):
        return {"ok": False, "reason": "NEW_RELIC_USER_API_KEY not set"}
    guid = _get_gateway_entity_guid(api_key)
    if not guid:
        return {"ok": False, "reason": "could not resolve demo-aim-gateway entity GUID"}
    try:
        mutation = (
            "mutation($d: ChangeTrackingDeploymentInput!) { "
            "changeTrackingCreateDeployment(deployment: $d) { "
            "deploymentId entityGuid timestamp version description } }"
        )
        deployment = {
            "entityGuid": guid,
            "version": f"scenario:{scenario}",
            "description": description,
            "changelog": f"Demo scenario change: {label}",
            "user": "demo-aim-gateway",
            "deploymentType": "OTHER",
        }
        r = requests.post(
            "https://api.newrelic.com/graphql",
            headers={"Api-Key": api_key, "Content-Type": "application/json"},
            json={"query": mutation, "variables": {"d": deployment}},
            timeout=10,
        )
        r.raise_for_status()
        body = r.json()
        if body.get("errors"):
            return {"ok": False, "reason": str(body["errors"])[:200]}
        d = body["data"]["changeTrackingCreateDeployment"]
        return {"ok": True, "deploymentId": d["deploymentId"], "entityGuid": d["entityGuid"]}
    except (requests.RequestException, KeyError, ValueError) as e:
        return {"ok": False, "reason": f"{type(e).__name__}: {e}"}

GUARDRAIL_URL = os.environ.get("GUARDRAIL_URL", "http://127.0.0.1:8002")
LLM_URL = os.environ.get("LLM_URL", "http://127.0.0.1:8003")
INTERNAL_TIMEOUT = 60  # seconds — generous for streaming

app = FastAPI(title="demo-aim-gateway")

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ── Config file helpers (shared with runtime toggle) ──────────
def load_accounts() -> list[dict]:
    if not ACCOUNTS_FILE.exists():
        return []
    with open(ACCOUNTS_FILE) as f:
        return json.load(f).get("accounts", [])


def load_runtime() -> dict:
    if not RUNTIME_FILE.exists():
        return {"enabled": True, "account_id": None}
    with open(RUNTIME_FILE) as f:
        return json.load(f)


def save_runtime(cfg: dict) -> None:
    with open(RUNTIME_FILE, "w") as f:
        json.dump(cfg, f, indent=2)


def update_env_license(key: str, app_name: str | None = None) -> None:
    lines: list[str] = []
    if ENV_FILE.exists():
        with open(ENV_FILE) as f:
            lines = [ln.rstrip("\n") for ln in f]
    out, seen_key, seen_name = [], False, False
    for ln in lines:
        if ln.startswith("NEW_RELIC_LICENSE_KEY="):
            out.append(f"NEW_RELIC_LICENSE_KEY={key}")
            seen_key = True
        elif ln.startswith("NEW_RELIC_APP_NAME="):
            out.append(f"NEW_RELIC_APP_NAME={app_name}" if app_name else ln)
            seen_name = bool(app_name) or seen_name
        else:
            out.append(ln)
    if not seen_key:
        out.append(f"NEW_RELIC_LICENSE_KEY={key}")
    if app_name and not seen_name:
        out.append(f"NEW_RELIC_APP_NAME={app_name}")
    with open(ENV_FILE, "w") as f:
        f.write("\n".join(out) + "\n")
    os.chmod(ENV_FILE, 0o600)


# ── Static + providers proxy ──────────────────────────────────
def _load_snippet() -> str:
    """The NR Browser snippet for the dedicated 'demo-aim-frontend' app.
    Injected after <head> so the Browser entity is named separately from
    the APM gateway. Empty string if the file is missing — index.html still
    works, just without browser monitoring."""
    if NR_SNIPPET_FILE.exists():
        return NR_SNIPPET_FILE.read_text()
    return ""


_NR_SNIPPET = _load_snippet()


@app.get("/")
def index() -> HTMLResponse:
    html = (STATIC_DIR / "index.html").read_text()
    if _NR_SNIPPET and "nr-loader-spa" not in html:
        html = html.replace("<head>", "<head>\n" + _NR_SNIPPET, 1)
    return HTMLResponse(content=html)


@app.get("/install")
def install_walkthrough() -> HTMLResponse:
    """Demo page: shows how the NR Browser snippet ends up in the served HTML."""
    src_html = (STATIC_DIR / "index.html").read_text()
    snippet = _NR_SNIPPET or "(missing)"
    served = (STATIC_DIR / "index.html").read_text()
    if _NR_SNIPPET and "nr-loader-spa" not in served:
        served = served.replace("<head>", "<head>\n" + _NR_SNIPPET, 1)

    # Pull the head-of-file slices that matter for the demo
    src_excerpt = "\n".join(src_html.splitlines()[:18])
    served_excerpt = "\n".join(served.splitlines()[:6])
    served_size = f"{len(served):,} bytes total ({len(served) - len(src_html):,} added by NR snippet)"

    # The relevant 6-line injection routine in app.py
    inject_code = textwrap.dedent('''\
        @app.get("/")
        def index() -> HTMLResponse:
            html = (STATIC_DIR / "index.html").read_text()
            if _NR_SNIPPET and "nr-loader-spa" not in html:
                html = html.replace("<head>", "<head>\\n" + _NR_SNIPPET, 1)
            return HTMLResponse(content=html)
    ''').strip()

    # Snippet shown trimmed — first ~25 meaningful lines (init / loader_config / info),
    # rest summarized.
    snippet_lines = snippet.splitlines()
    snippet_top = "\n".join(snippet_lines[:6])
    snippet_summary = (
        f"… {sum(1 for ln in snippet_lines[6:] if ln.strip())} more lines: "
        "the inlined nr-loader-spa-1.314.0 bundle (RUM, AjaxRequest, "
        "Session Replay, Distributed Tracing). About "
        f"{len(snippet):,} bytes total."
    )

    return HTMLResponse(content=_render_install_page(
        src_excerpt=src_excerpt,
        snippet_top=snippet_top,
        snippet_summary=snippet_summary,
        inject_code=inject_code,
        served_excerpt=served_excerpt,
        served_size=served_size,
    ))


def _render_install_page(*, src_excerpt: str, snippet_top: str, snippet_summary: str,
                          inject_code: str, served_excerpt: str, served_size: str) -> str:
    def esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>How NR Browser Agent is Installed · demo-aim-gateway</title>
  <style>
    :root {{
      --bg: #0b0e14; --panel: #131820; --text: #e6edf3; --muted: #8b949e;
      --accent: #58a6ff; --green: #3fb950; --warn: #d29922;
      --border: #30363d; --code-bg: #0d1117;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; background: var(--bg); color: var(--text);
      font: 14px/1.6 -apple-system, "SF Pro", ui-sans-serif, system-ui;
    }}
    header {{
      padding: 16px 24px; border-bottom: 1px solid var(--border);
      background: var(--panel); display: flex; align-items: center; gap: 12px;
    }}
    header h1 {{ margin: 0; font-size: 16px; font-weight: 600; }}
    header a {{ color: var(--accent); text-decoration: none; font-size: 13px; }}
    header a:hover {{ text-decoration: underline; }}
    main {{ max-width: 1100px; margin: 0 auto; padding: 24px; }}
    .intro {{
      background: var(--panel); border: 1px solid var(--border);
      border-radius: 8px; padding: 20px; margin-bottom: 24px;
    }}
    .intro h2 {{ margin: 0 0 8px; font-size: 18px; }}
    .intro p {{ margin: 8px 0; color: var(--muted); }}
    .intro code {{ background: var(--code-bg); padding: 2px 6px; border-radius: 3px; color: var(--accent); }}
    .step {{
      background: var(--panel); border: 1px solid var(--border);
      border-radius: 8px; margin-bottom: 16px; overflow: hidden;
    }}
    .step-head {{
      padding: 14px 20px; border-bottom: 1px solid var(--border);
      display: flex; align-items: center; gap: 12px;
    }}
    .step-num {{
      width: 28px; height: 28px; border-radius: 50%; background: var(--accent);
      color: #000; display: flex; align-items: center; justify-content: center;
      font-weight: 700; flex-shrink: 0;
    }}
    .step-title {{ font-weight: 600; flex: 1; }}
    .step-meta {{ color: var(--muted); font-size: 12px; font-family: ui-monospace, monospace; }}
    .step-body {{ padding: 16px 20px; }}
    .step-body p {{ margin: 0 0 12px; color: var(--muted); }}
    .step-body p strong {{ color: var(--text); }}
    pre {{
      background: var(--code-bg); border: 1px solid var(--border);
      border-radius: 6px; padding: 14px 16px; margin: 0;
      overflow-x: auto; font-size: 12.5px; line-height: 1.55;
      font-family: ui-monospace, "SF Mono", monospace;
    }}
    .arrow {{
      text-align: center; color: var(--accent); font-size: 24px;
      padding: 4px 0;
    }}
    .hl {{ background: color-mix(in srgb, var(--green) 18%, transparent);
           border-left: 3px solid var(--green); padding-left: 8px; }}
    .summary {{ color: var(--muted); font-style: italic; padding: 8px 12px; font-size: 12.5px; }}
    .pill {{
      display: inline-block; font-size: 11px; padding: 2px 8px;
      border-radius: 999px; background: rgba(63,185,113,0.15); color: var(--green);
      margin-left: 8px;
    }}
    .pill.warn {{ background: rgba(210,153,34,0.15); color: var(--warn); }}
    .verify {{
      background: var(--panel); border: 1px solid var(--green);
      border-radius: 8px; padding: 16px 20px; margin-top: 24px;
    }}
    .verify h3 {{ margin: 0 0 8px; color: var(--green); font-size: 15px; }}
    .verify ul {{ margin: 8px 0 0 18px; padding: 0; }}
    .verify a {{ color: var(--accent); }}
  </style>
</head>
<body>
  <header>
    <h1>How the NR Browser Agent is installed on the chat UI</h1>
    <span style="color: var(--muted); font-size: 13px;">demo-aim-gateway → demo-aim-frontend</span>
    <div style="flex:1"></div>
    <a href="/">← back to chat</a>
  </header>
  <main>
    <div class="intro">
      <h2>The story in one sentence</h2>
      <p>
        Three files, one HTTP route. We <strong>turned off</strong> the NR Python agent's
        default auto-injection (so it can't name the Browser app after the APM app),
        pulled a Browser-app loader from <code>NerdGraph</code>, and wrote 6 lines of
        Python that splice it into <code>&lt;head&gt;</code> at request time.
      </p>
    </div>

    <div class="step">
      <div class="step-head">
        <span class="step-num">1</span>
        <span class="step-title">The source HTML — no NR anywhere</span>
        <span class="step-meta">static/index.html</span>
        <span class="pill warn">{len(src_excerpt.split(chr(10)))} of {{src_lines}} lines</span>
      </div>
      <div class="step-body">
        <p>This is what we author and check into git. <strong>Notice: no &lt;script src="newrelic"&gt;, no NREUM, no license key.</strong> The page knows nothing about monitoring.</p>
        <pre>{esc(src_excerpt)}
…</pre>
      </div>
    </div>

    <div class="arrow">↓</div>

    <div class="step">
      <div class="step-head">
        <span class="step-num">2</span>
        <span class="step-title">The Browser-agent loader — from NerdGraph</span>
        <span class="step-meta">static/nr-browser-snippet.html</span>
        <span class="pill">applicationID (yours)</span>
      </div>
      <div class="step-body">
        <p>One mutation against NR's GraphQL API created the Browser entity <code>demo-aim-frontend</code> and returned this snippet. It contains the agent config (<code>applicationID</code>, <code>licenseKey</code>, DT settings) plus the inlined <code>nr-loader-spa</code> JS bundle.</p>
        <pre>{esc(snippet_top)}
<span class="summary">{esc(snippet_summary)}</span></pre>
      </div>
    </div>

    <div class="arrow">↓</div>

    <div class="step">
      <div class="step-head">
        <span class="step-num">3</span>
        <span class="step-title">The injection — 6 lines of Python</span>
        <span class="step-meta">services/gateway/app.py · index()</span>
      </div>
      <div class="step-body">
        <p>On every <code>GET /</code>, we read the source, paste the snippet immediately after <code>&lt;head&gt;</code>, return it. <strong>No middleware, no framework magic, no auto-instrument.</strong></p>
        <pre>{esc(inject_code)}</pre>
        <p style="margin-top: 12px;">
          The matching config in <code>services/gateway/newrelic.ini</code>:
          <code>browser_monitoring.auto_instrument = false</code> — that disables the
          NR Python agent's default behavior of injecting its own snippet (which
          would have named the Browser app the same as the APM app).
        </p>
      </div>
    </div>

    <div class="arrow">↓</div>

    <div class="step">
      <div class="step-head">
        <span class="step-num">4</span>
        <span class="step-title">What every visitor's browser receives</span>
        <span class="step-meta">curl http://localhost:8001/ | head</span>
        <span class="pill">{esc(served_size)}</span>
      </div>
      <div class="step-body">
        <p>The first thing in <code>&lt;head&gt;</code> is now NR's loader. As soon as the browser parses this script, the agent registers, starts capturing PageView, AJAX, errors, and Session Replay — and ships it all to <code>demo-aim-frontend</code> in your New Relic account.</p>
        <pre><span class="hl">{esc(served_excerpt)}</span>
…</pre>
      </div>
    </div>

    <div class="verify">
      <h3>Verify it's working — open these in NR</h3>
      <ul>
        <li><a href="https://one.newrelic.com/" target="_blank">demo-aim-frontend Browser app</a> (search for it in your account) — should show PageViews + AjaxRequests</li>
        <li>
          <strong>Distributed trace</strong>: every prompt sent from the chat UI generates
          a 4-entity trace (Browser → Gateway → Guardrail → LLM) — open any session,
          click a fetch, click "View distributed trace".
        </li>
        <li>
          To prove it's <em>this</em> snippet doing the work, change <code>auto_instrument</code> back to <code>true</code> in <code>newrelic.ini</code>, restart the gateway,
          and watch the served HTML's <code>applicationID</code> change back to whatever the NR agent auto-created for you.
        </li>
      </ul>
    </div>
  </main>
</body>
</html>
""".replace("{{src_lines}}", str(len(src_excerpt.split('\n'))))


@app.get("/api/providers")
def providers() -> dict:
    """Proxy to LLM service so the UI sees the same catalog the LLM enforces."""
    try:
        r = requests.get(f"{LLM_URL}/providers", timeout=5)
        r.raise_for_status()
        return r.json()
    except requests.RequestException as e:
        raise HTTPException(status_code=503, detail=f"llm upstream: {e}") from e


# ── Chat proxy: gateway → guardrail → llm ─────────────────────
class ChatRequest(BaseModel):
    prompt: str
    model: str | None = None
    user_id: str | None = None


def _should_emit_aim() -> bool:
    runtime = load_runtime()
    enabled = bool(runtime.get("enabled", True))
    if not enabled:
        # Stop AIM events at source for THIS transaction.
        newrelic.agent.ignore_transaction(flag=True)
    return enabled


def _tag(provider: str, req: ChatRequest) -> None:
    newrelic.agent.add_custom_attribute("gateway.provider", provider)
    if req.model:
        newrelic.agent.add_custom_attribute("gateway.model", req.model)
    if req.user_id:
        newrelic.agent.add_custom_attribute("gateway.user_id", req.user_id)


def _call_guardrail(req: ChatRequest) -> ChatRequest:
    """Returns a ChatRequest with the prompt possibly annotated by guardrail."""
    r = requests.post(
        f"{GUARDRAIL_URL}/check",
        json={"prompt": req.prompt, "user_id": req.user_id},
        timeout=INTERNAL_TIMEOUT,
    )
    r.raise_for_status()
    data = r.json()
    newrelic.agent.add_custom_attribute("gateway.guardrail_redactions", data.get("redactions", 0))
    newrelic.agent.add_custom_attribute("gateway.guardrail_latency_ms", data.get("injected_latency_ms", 0))
    if not data.get("allow", True):
        raise HTTPException(status_code=403, detail=f"Guardrail rejected: {data.get('reason')}")
    return ChatRequest(prompt=data["annotated_prompt"], model=req.model, user_id=req.user_id)


def _proxy_streaming(provider: str, req: ChatRequest) -> StreamingResponse:
    _tag(provider, req)
    _should_emit_aim()
    effective = _call_guardrail(req)
    try:
        upstream = requests.post(
            f"{LLM_URL}/chat/{provider}",
            json=effective.model_dump(),
            stream=True,
            timeout=INTERNAL_TIMEOUT,
        )
    except requests.RequestException as e:
        raise HTTPException(status_code=502, detail=f"llm: {e}") from e
    if upstream.status_code >= 400:
        try:
            body = upstream.json()
            detail = body.get("detail", "upstream error")
        except ValueError:
            detail = upstream.text[:500] or "upstream error"
        raise HTTPException(status_code=upstream.status_code, detail=detail)

    def gen():
        try:
            for chunk in upstream.iter_content(chunk_size=None, decode_unicode=True):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    return StreamingResponse(gen(), media_type="text/plain")


@app.post("/api/chat/openai")
def chat_openai(req: ChatRequest) -> StreamingResponse:
    return _proxy_streaming("openai", req)


@app.post("/api/chat/anthropic")
def chat_anthropic(req: ChatRequest) -> StreamingResponse:
    return _proxy_streaming("anthropic", req)


@app.post("/api/chat/gemini")
def chat_gemini(req: ChatRequest) -> dict:
    _tag("gemini", req)
    _should_emit_aim()
    effective = _call_guardrail(req)
    try:
        r = requests.post(
            f"{LLM_URL}/chat/gemini",
            json=effective.model_dump(),
            timeout=INTERNAL_TIMEOUT,
        )
    except requests.RequestException as e:
        raise HTTPException(status_code=502, detail=f"llm: {e}") from e
    if r.status_code >= 400:
        try:
            body = r.json()
            detail = body.get("detail", "upstream error")
        except ValueError:
            detail = r.text[:500] or "upstream error"
        raise HTTPException(status_code=r.status_code, detail=detail)
    return r.json()


# ── Runtime telemetry toggle + account switcher ───────────────
@app.get("/api/config")
def get_config() -> dict:
    runtime = load_runtime()
    accounts = load_accounts()
    sanitized = [
        {"id": a["id"], "name": a["name"], "region": a.get("region", "US")}
        for a in accounts
    ]
    active = next((a for a in accounts if a["id"] == runtime.get("account_id")), None)
    return {
        "enabled": bool(runtime.get("enabled", True)),
        "account_id": runtime.get("account_id"),
        "account_name": active["name"] if active else None,
        "effective_account_id": _read_env_account_id(),
        "accounts": sanitized,
    }


class ConfigUpdate(BaseModel):
    enabled: bool | None = None
    account_id: int | None = None


@app.put("/api/config")
def update_config(req: ConfigUpdate) -> dict:
    runtime = load_runtime()
    restart_required = False

    if req.enabled is not None and req.enabled != runtime.get("enabled"):
        runtime["enabled"] = req.enabled

    if req.account_id is not None and req.account_id != runtime.get("account_id"):
        accounts = load_accounts()
        target = next((a for a in accounts if a["id"] == req.account_id), None)
        if not target:
            raise HTTPException(status_code=400, detail=f"Account {req.account_id} not in accounts.json")
        # Update the shared .env; all 3 services re-source it on next restart.
        update_env_license(target["license_key"], f"demo-aim-gateway-{target['id']}")
        runtime["account_id"] = req.account_id
        restart_required = True

    save_runtime(runtime)
    return {"ok": True, "restart_required": restart_required, **runtime}


@app.post("/api/restart")
def restart() -> dict:
    """Signal the gateway to restart. User should also restart guardrail/llm
    (root run.sh will pick them all back up)."""
    def _kill_soon():
        time.sleep(0.3)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=_kill_soon, daemon=True).start()
    return {"ok": True, "message": "Restarting gateway — guardrail/llm will continue running with old license key until they are also restarted."}


# ── Auto-demo orchestrator ────────────────────────────────────
# Drives traffic through the gateway to set up a clean before/after
# story in NR: baseline (healthy) → switch → scenario → done.

# Auto-demo runs for ~20 min total: 8 min baseline → switch → 12 min scenario.
# Weighted toward the "after" so the customer has plenty of time to walk
# through NR UI while broken traffic keeps streaming. Interval is 30s — at
# 2 requests/min, NR's 60s evaluation windows always have data.
_AUTO_BASELINE_REQUESTS = 16
_AUTO_SCENARIO_REQUESTS = 24
_AUTO_INTERVAL_SEC = 30

_AUTO_PROVIDERS = ["openai", "anthropic", "gemini"]
_AUTO_PROMPTS = [
    "Explain observability in one sentence.",
    "What is AI Monitoring useful for?",
    "Define p95 latency.",
    "Why is distributed tracing useful?",
    "What's the difference between an alert and an incident?",
    "Name three causes of a slow API endpoint.",
]

_AUTO_LOCK = threading.Lock()
_AUTO_STATE: dict = {
    "running": False,
    "phase": "idle",
    "scenario": None,
    "started_at": None,
    "completed_steps": 0,
    "total_steps": 0,
    "events": [],
    "cancel_requested": False,
}


def _auto_event(msg: str) -> None:
    with _AUTO_LOCK:
        _AUTO_STATE["events"] = (_AUTO_STATE["events"] + [
            {"ts": int(time.time() * 1000), "msg": msg}
        ])[-30:]


def _auto_set(**kwargs) -> None:
    with _AUTO_LOCK:
        _AUTO_STATE.update(kwargs)


def _auto_cancelled() -> bool:
    with _AUTO_LOCK:
        return _AUTO_STATE.get("cancel_requested", False)


def _drive_one_request(idx: int, user_id: str = "auto-demo") -> None:
    """Make one local /api/chat call. Best-effort, logs on failure."""
    provider = _AUTO_PROVIDERS[idx % len(_AUTO_PROVIDERS)]
    prompt = _AUTO_PROMPTS[idx % len(_AUTO_PROMPTS)]
    try:
        requests.post(
            f"http://127.0.0.1:8001/api/chat/{provider}",
            json={"prompt": prompt, "user_id": user_id},
            timeout=30,
        )
    except requests.RequestException as e:
        if user_id == "auto-demo":
            _auto_event(f"req {idx+1} failed: {type(e).__name__}")


def _drive_phase(phase_label: str, count: int) -> None:
    _auto_set(phase=phase_label, total_steps=count, completed_steps=0)
    _auto_event(f"phase: {phase_label} (target {count} requests)")
    for i in range(count):
        if _auto_cancelled():
            return
        _drive_one_request(i, user_id="auto-demo")
        _auto_set(completed_steps=i + 1)
        if i + 1 < count and not _auto_cancelled():
            time.sleep(_AUTO_INTERVAL_SEC)


# ── Background loadgen ────────────────────────────────────────
# Continuous "keep the NR charts warm" traffic. Independent from auto-demo:
# loadgen runs in whatever scenario is currently active, no marker churn.
_LOADGEN_LOCK = threading.Lock()
_LOADGEN_STATE: dict = {
    "running": False,
    "started_at": None,
    "requests_sent": 0,
    "interval_sec": 30,
    "stop_requested": False,
}


def _loadgen_loop() -> None:
    while True:
        with _LOADGEN_LOCK:
            if _LOADGEN_STATE["stop_requested"]:
                _LOADGEN_STATE["running"] = False
                return
            interval = _LOADGEN_STATE["interval_sec"]
            idx = _LOADGEN_STATE["requests_sent"]
        _drive_one_request(idx, user_id="loadgen")
        with _LOADGEN_LOCK:
            _LOADGEN_STATE["requests_sent"] = idx + 1
        # Sleep in 1s slices so stop-requests respond fast
        for _ in range(int(interval)):
            with _LOADGEN_LOCK:
                if _LOADGEN_STATE["stop_requested"]:
                    _LOADGEN_STATE["running"] = False
                    return
            time.sleep(1)


class LoadgenStart(BaseModel):
    interval_sec: int | None = None


@app.post("/api/loadgen/start")
def start_loadgen(req: LoadgenStart) -> dict:
    with _LOADGEN_LOCK:
        if _LOADGEN_STATE["running"]:
            raise HTTPException(409, "loadgen already running")
        _LOADGEN_STATE.update({
            "running": True,
            "started_at": int(time.time() * 1000),
            "requests_sent": 0,
            "interval_sec": max(5, req.interval_sec or 30),
            "stop_requested": False,
        })
    threading.Thread(target=_loadgen_loop, daemon=True).start()
    return {"ok": True, "interval_sec": _LOADGEN_STATE["interval_sec"]}


@app.post("/api/loadgen/stop")
def stop_loadgen() -> dict:
    with _LOADGEN_LOCK:
        if not _LOADGEN_STATE["running"]:
            return {"ok": False, "reason": "not running"}
        _LOADGEN_STATE["stop_requested"] = True
    return {"ok": True}


@app.get("/api/loadgen/status")
def loadgen_status() -> dict:
    with _LOADGEN_LOCK:
        return dict(_LOADGEN_STATE)


def _switch_scenario(scenario: str) -> None:
    """Internal scenario switch — bypasses HTTP self-call."""
    if scenario == _read_scenario():
        return
    _write_scenario(scenario)
    active = SCENARIOS[scenario]
    _create_deployment_marker(
        scenario=scenario,
        label=active["label"],
        description=f"Auto-demo → {active['label']}: {active['description']}",
    )


def _run_auto_demo(target_scenario: str) -> None:
    """Background thread: baseline → switch → scenario → done."""
    try:
        _auto_set(running=True, scenario=target_scenario, started_at=int(time.time() * 1000),
                  cancel_requested=False, events=[])
        _auto_event(f"auto-demo start → {target_scenario}")

        # Phase 1: ensure healthy baseline
        _switch_scenario("healthy")
        if _auto_cancelled():
            return

        # Phase 2: baseline traffic
        _drive_phase("baseline", _AUTO_BASELINE_REQUESTS)
        if _auto_cancelled():
            return

        # Phase 3: switch to target (deploy marker fires)
        _auto_set(phase="switching")
        _auto_event(f"switching to scenario: {target_scenario}")
        _switch_scenario(target_scenario)
        if _auto_cancelled():
            return

        # Phase 4: scenario traffic
        _drive_phase("scenario_active", _AUTO_SCENARIO_REQUESTS)
        if _auto_cancelled():
            return

        _auto_set(phase="complete")
        _auto_event("auto-demo complete")
    except Exception as e:  # pragma: no cover — safety net
        _auto_set(phase="error")
        _auto_event(f"FATAL: {type(e).__name__}: {e}")
    finally:
        _auto_set(running=False)


# ── Demo scenario endpoints ───────────────────────────────────
@app.get("/api/demo-mode")
def get_demo_mode() -> dict:
    current = _read_scenario()
    return {
        "scenario": current,
        "scenarios": SCENARIOS,
        "active": SCENARIOS.get(current, SCENARIOS["healthy"]),
    }


class DemoModeUpdate(BaseModel):
    scenario: str


@app.post("/api/demo-mode/auto")
def start_auto_demo(req: DemoModeUpdate) -> dict:
    if req.scenario not in SCENARIOS:
        raise HTTPException(400, f"Unknown scenario '{req.scenario}'")
    if req.scenario == "healthy":
        raise HTTPException(400, "Auto-demo only makes sense for problem scenarios.")
    with _AUTO_LOCK:
        if _AUTO_STATE["running"]:
            raise HTTPException(409, "auto-demo is already running")
        _AUTO_STATE["running"] = True
        _AUTO_STATE["cancel_requested"] = False
    threading.Thread(target=_run_auto_demo, args=(req.scenario,), daemon=True).start()
    return {
        "ok": True,
        "scenario": req.scenario,
        "estimated_seconds": (_AUTO_BASELINE_REQUESTS + _AUTO_SCENARIO_REQUESTS) * _AUTO_INTERVAL_SEC,
    }


@app.get("/api/demo-mode/auto/status")
def auto_demo_status() -> dict:
    with _AUTO_LOCK:
        return dict(_AUTO_STATE)


@app.post("/api/demo-mode/auto/cancel")
def cancel_auto_demo() -> dict:
    with _AUTO_LOCK:
        if not _AUTO_STATE["running"]:
            return {"ok": False, "reason": "no auto-demo running"}
        _AUTO_STATE["cancel_requested"] = True
    return {"ok": True, "message": "cancellation requested"}


@app.put("/api/demo-mode")
def set_demo_mode(req: DemoModeUpdate) -> dict:
    if req.scenario not in SCENARIOS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown scenario '{req.scenario}'. Valid: {list(SCENARIOS)}",
        )
    previous = _read_scenario()
    _write_scenario(req.scenario)
    newrelic.agent.add_custom_attribute("demo.scenario", req.scenario)

    marker = {"ok": False, "reason": "scenario unchanged"}
    if req.scenario != previous:
        active = SCENARIOS[req.scenario]
        marker = _create_deployment_marker(
            scenario=req.scenario,
            label=active["label"],
            description=f"Demo scenario → {active['label']}: {active['description']}",
        )

    return {
        "ok": True,
        "scenario": req.scenario,
        "active": SCENARIOS[req.scenario],
        "deployment_marker": marker,
    }


def _read_env_account_id() -> int | None:
    key = os.environ.get("NEW_RELIC_LICENSE_KEY", "").strip()
    if not key:
        return None
    for a in load_accounts():
        if a.get("license_key") == key:
            return a["id"]
    return None

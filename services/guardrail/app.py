"""Guardrail service — policy + PII checks + demo-flair latency injection.

Sits between Gateway and LLM. On each call:
- Redacts obvious PII in the prompt (email, phone)
- Returns {allow, reason, annotated_prompt, redactions}
- Demo flair:
    * 20% of requests: random 1-3s sleep (LATENCY_INJECTION_RATE)
    * Prompt containing literal "SLOW": deterministic 5s sleep
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import newrelic.agent
from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="demo-aim-guardrail")

# Where the project-wide demo scenario state lives (written by the gateway).
SCENARIO_FILE = Path(__file__).resolve().parent.parent.parent / "demo_scenario.json"
SLOW_KEYWORD = "SLOW"


def _read_scenario() -> str:
    try:
        return json.loads(SCENARIO_FILE.read_text()).get("scenario", "healthy")
    except (FileNotFoundError, json.JSONDecodeError):
        return "healthy"

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(r"\b(?:\+?1[-. ]?)?\(?\d{3}\)?[-. ]?\d{3}[-. ]?\d{4}\b")


class CheckRequest(BaseModel):
    prompt: str
    user_id: str | None = None


class CheckResponse(BaseModel):
    allow: bool
    reason: str
    annotated_prompt: str
    redactions: int
    injected_latency_ms: int


@app.get("/health")
def health() -> dict:
    return {"ok": True, "service": "demo-aim-guardrail"}


@app.post("/check", response_model=CheckResponse)
def check(req: CheckRequest) -> CheckResponse:
    newrelic.agent.add_custom_attribute("guardrail.prompt_length", len(req.prompt))
    if req.user_id:
        newrelic.agent.add_custom_attribute("guardrail.user_id", req.user_id)

    # ── PII redaction ─────────────────────────────
    redacted = req.prompt
    redactions = 0
    for pattern, label in ((EMAIL_RE, "[EMAIL]"), (PHONE_RE, "[PHONE]")):
        new, n = pattern.subn(label, redacted)
        redactions += n
        redacted = new
    newrelic.agent.add_custom_attribute("guardrail.redactions", redactions)

    # ── Latency injection ─────────────────────────
    # Scenario-driven so the demo has a clean baseline. The user explicitly
    # picks a scenario in the UI; "healthy" injects nothing.
    sleep_ms = 0
    scenario = _read_scenario()
    newrelic.agent.add_custom_attribute("demo.scenario", scenario)
    if SLOW_KEYWORD in req.prompt:
        sleep_ms = 5000
        newrelic.agent.add_custom_attribute("guardrail.slow_trigger", True)
    elif scenario == "slow_guardrail":
        sleep_ms = 3000
        newrelic.agent.add_custom_attribute("guardrail.scenario_latency", True)
    if sleep_ms > 0:
        newrelic.agent.add_custom_attribute("guardrail.injected_latency_ms", sleep_ms)
        # Custom span so the latency shows up clearly in the trace waterfall
        with newrelic.agent.FunctionTrace(name=f"Guardrail/inject_latency/{sleep_ms}ms"):
            time.sleep(sleep_ms / 1000.0)

    return CheckResponse(
        allow=True,  # never block in demo — just annotate
        reason="ok" if redactions == 0 else f"redacted {redactions} item(s)",
        annotated_prompt=redacted,
        redactions=redactions,
        injected_latency_ms=sleep_ms,
    )

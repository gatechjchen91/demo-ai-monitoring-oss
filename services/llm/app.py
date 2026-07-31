"""LLM service — the one that actually calls OpenAI / Anthropic / Gemini.

All AIM events (LlmChatCompletionSummary / LlmChatCompletionMessage) emit
from here; upstream services (gateway, guardrail) only contribute trace spans.

Run via: newrelic-admin run-program uvicorn app:app --port 8003
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import newrelic.agent
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import llm_clients

app = FastAPI(title="demo-aim-llm")

PROVIDERS = {
    "openai":    {"default_model": "gpt-4o-mini",         "options": ["gpt-4o-mini", "gpt-4o", "gpt-4.1", "gpt-5-chat"]},
    "anthropic": {"default_model": "claude-haiku-4-5",    "options": ["claude-haiku-4-5", "claude-sonnet-4-6", "claude-opus-4-7"]},
    "gemini":    {"default_model": "gemini-2.5-flash-lite","options": ["gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash"]},
}

# Demo scenario state — read on every request so picker changes take effect
# immediately, no restart.
SCENARIO_FILE = Path(__file__).resolve().parent.parent.parent / "demo_scenario.json"


def _read_scenario() -> str:
    try:
        return json.loads(SCENARIO_FILE.read_text()).get("scenario", "healthy")
    except (FileNotFoundError, json.JSONDecodeError):
        return "healthy"


class ChatRequest(BaseModel):
    prompt: str
    model: str | None = None
    user_id: str | None = None


def _tag_transaction(provider: str, model: str, user_id: str | None) -> None:
    newrelic.agent.add_custom_attribute("llm.provider", provider)
    newrelic.agent.add_custom_attribute("llm.model", model)
    if user_id:
        newrelic.agent.add_custom_attribute("llm.user_id", user_id)


def _apply_scenario(provider: str = "") -> None:
    """Scenario-driven injection. Healthy = no injection."""
    scenario = _read_scenario()
    newrelic.agent.add_custom_attribute("demo.scenario", scenario)
    if scenario == "llm_errors":
        newrelic.agent.add_custom_attribute("llm.injected_error", True)
        raise HTTPException(
            status_code=502,
            detail="Injected upstream error: LLM provider returned 502 (demo scenario: llm_errors)",
        )
    if scenario == "slow_openai" and provider == "openai":
        newrelic.agent.add_custom_attribute("llm.injected_latency_ms", 4000)
        with newrelic.agent.FunctionTrace(name="LLM/scenario/slow_openai/4000ms"):
            time.sleep(4)


@app.get("/health")
def health() -> dict:
    return {"ok": True, "service": "demo-aim-llm"}


@app.get("/providers")
def providers() -> dict:
    return PROVIDERS


@app.post("/chat/openai")
def chat_openai(req: ChatRequest) -> StreamingResponse:
    model = req.model or PROVIDERS["openai"]["default_model"]
    _tag_transaction("openai", model, req.user_id)
    _apply_scenario("openai")

    def gen():
        for chunk in llm_clients.openai_stream(model, req.prompt):
            yield chunk

    return StreamingResponse(gen(), media_type="text/plain")


@app.post("/chat/anthropic")
def chat_anthropic(req: ChatRequest) -> StreamingResponse:
    model = req.model or PROVIDERS["anthropic"]["default_model"]
    _tag_transaction("anthropic", model, req.user_id)
    _apply_scenario("anthropic")

    def gen():
        for chunk in llm_clients.anthropic_stream(model, req.prompt):
            yield chunk

    return StreamingResponse(gen(), media_type="text/plain")


@app.post("/chat/gemini")
def chat_gemini(req: ChatRequest) -> dict:
    model = req.model or PROVIDERS["gemini"]["default_model"]
    _tag_transaction("gemini", model, req.user_id)
    _apply_scenario("gemini")

    text = llm_clients.gemini_generate(model, req.prompt)
    return {"model": model, "content": text}

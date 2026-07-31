"""LLM client factories — direct provider API keys for OpenAI, Anthropic, Gemini.

NR AI Monitoring auto-instruments the OpenAI and Anthropic SDKs when
ai_monitoring.enabled=true in newrelic.ini. Gemini is NOT auto-instrumented
yet, so we emit custom LLM events manually.

Requires OPENAI_API_KEY, ANTHROPIC_API_KEY, and GEMINI_API_KEY (or
GOOGLE_API_KEY) in the environment — see .env.example.
"""
from __future__ import annotations

from typing import Iterator

import anthropic
import newrelic.agent
from google import genai
from openai import OpenAI


# ── OpenAI (auto-instrumented by NR agent) ────────────────────
def openai_client() -> OpenAI:
    return OpenAI()  # reads OPENAI_API_KEY


# ── Anthropic (auto-instrumented by NR agent) ─────────────────
def anthropic_client() -> anthropic.Anthropic:
    return anthropic.Anthropic()  # reads ANTHROPIC_API_KEY


# ── Gemini (auto-instrumented by NR agent >=13.0.0) ───────────
def gemini_client() -> genai.Client:
    return genai.Client()  # reads GEMINI_API_KEY / GOOGLE_API_KEY


def gemini_generate(model: str, prompt: str) -> str:
    # NR agent 13.0.0 auto-instruments google-genai but doesn't extract
    # the user prompt from contents[].parts[].text (captures response only,
    # leaves the user-turn LlmChatCompletionMessage with null content).
    # Mirror the prompt into transaction attributes so it's at least
    # queryable via NRQL on Transaction events.
    newrelic.agent.add_custom_attribute("llm.prompt", prompt[:4000])
    newrelic.agent.add_custom_attribute("llm.prompt_length", len(prompt))

    client = gemini_client()
    response = client.models.generate_content(
        model=model,
        contents=[{"role": "user", "parts": [{"text": prompt}]}],
    )
    text = response.text or ""
    newrelic.agent.add_custom_attribute("llm.response_length", len(text))
    return text


# ── Streaming helpers for OpenAI / Anthropic ──────────────────
def openai_stream(model: str, prompt: str) -> Iterator[str]:
    client = openai_client()
    stream = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        stream=True,
        max_tokens=800,
    )
    for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content


def anthropic_stream(model: str, prompt: str) -> Iterator[str]:
    client = anthropic_client()
    with client.messages.stream(
        model=model,
        max_tokens=800,
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        for text in stream.text_stream:
            yield text

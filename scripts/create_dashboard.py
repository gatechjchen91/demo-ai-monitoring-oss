#!/usr/bin/env python3
"""Create NR Dashboard: AIM Tech Stack Overview for your New Relic account."""

import json
import os
import sys
import urllib.request
import urllib.error
from pathlib import Path

# Load .env from project root
ENV_FILE = Path(__file__).parent.parent / ".env"
env = {}
if ENV_FILE.exists():
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip().strip('"').strip("'")

USER_KEY = env.get("NEW_RELIC_USER_API_KEY") or os.environ.get("NEW_RELIC_USER_API_KEY")
if not USER_KEY:
    print("ERROR: NEW_RELIC_USER_API_KEY not found in .env or environment", file=sys.stderr)
    sys.exit(1)

ACCOUNT_ID_RAW = env.get("NEW_RELIC_ACCOUNT_ID") or os.environ.get("NEW_RELIC_ACCOUNT_ID")
if not ACCOUNT_ID_RAW:
    print("ERROR: NEW_RELIC_ACCOUNT_ID not found in .env or environment", file=sys.stderr)
    sys.exit(1)
ACCOUNT_ID = int(ACCOUNT_ID_RAW)
NERDGRAPH_URL = "https://api.newrelic.com/graphql"

def q(account_id: int, nrql: str) -> dict:
    return {"accountIds": [account_id], "query": nrql}

def billboard(title: str, col: int, row: int, w: int, h: int, queries: list, thresholds: list | None = None) -> dict:
    cfg = {
        "nrqlQueries": [q(ACCOUNT_ID, nrql) for nrql in queries],
        "platformOptions": {"ignoreTimeRange": False},
    }
    if thresholds:
        cfg["thresholds"] = thresholds
    return {
        "title": title,
        "layout": {"column": col, "row": row, "width": w, "height": h},
        "visualization": {"id": "viz.billboard"},
        "rawConfiguration": cfg,
    }

def line(title: str, col: int, row: int, w: int, h: int, queries: list) -> dict:
    return {
        "title": title,
        "layout": {"column": col, "row": row, "width": w, "height": h},
        "visualization": {"id": "viz.line"},
        "rawConfiguration": {
            "legend": {"enabled": True},
            "nrqlQueries": [q(ACCOUNT_ID, nrql) for nrql in queries],
            "platformOptions": {"ignoreTimeRange": False},
            "yAxisLeft": {"zero": True},
        },
    }

def bar(title: str, col: int, row: int, w: int, h: int, queries: list) -> dict:
    return {
        "title": title,
        "layout": {"column": col, "row": row, "width": w, "height": h},
        "visualization": {"id": "viz.bar"},
        "rawConfiguration": {
            "nrqlQueries": [q(ACCOUNT_ID, nrql) for nrql in queries],
            "platformOptions": {"ignoreTimeRange": False},
        },
    }

def table(title: str, col: int, row: int, w: int, h: int, queries: list) -> dict:
    return {
        "title": title,
        "layout": {"column": col, "row": row, "width": w, "height": h},
        "visualization": {"id": "viz.table"},
        "rawConfiguration": {
            "nrqlQueries": [q(ACCOUNT_ID, nrql) for nrql in queries],
            "platformOptions": {"ignoreTimeRange": False},
        },
    }

def pie(title: str, col: int, row: int, w: int, h: int, queries: list) -> dict:
    return {
        "title": title,
        "layout": {"column": col, "row": row, "width": w, "height": h},
        "visualization": {"id": "viz.pie"},
        "rawConfiguration": {
            "nrqlQueries": [q(ACCOUNT_ID, nrql) for nrql in queries],
            "platformOptions": {"ignoreTimeRange": False},
        },
    }

def area(title: str, col: int, row: int, w: int, h: int, queries: list) -> dict:
    return {
        "title": title,
        "layout": {"column": col, "row": row, "width": w, "height": h},
        "visualization": {"id": "viz.area"},
        "rawConfiguration": {
            "legend": {"enabled": True},
            "nrqlQueries": [q(ACCOUNT_ID, nrql) for nrql in queries],
            "platformOptions": {"ignoreTimeRange": False},
            "yAxisLeft": {"zero": True},
        },
    }

# ── Page 1: Service Overview ─────────────────────────────────────────────────
page1_widgets = [
    # Row 1-3: Per-service KPI billboards
    billboard(
        "Gateway — Health",
        col=1, row=1, w=4, h=3,
        queries=[
            "SELECT rate(count(*), 1 minute) as 'Req/min', "
            "percentage(count(*), WHERE error IS true) as 'Error %', "
            "average(duration)*1000 as 'Avg ms' "
            "FROM Transaction WHERE appName = 'demo-aim-gateway' SINCE 1 hour ago"
        ],
        thresholds=[{"alertSeverity": "CRITICAL", "value": 5, "name": "Error % > 5"}],
    ),
    billboard(
        "Guardrail — Health",
        col=5, row=1, w=4, h=3,
        queries=[
            "SELECT rate(count(*), 1 minute) as 'Req/min', "
            "percentage(count(*), WHERE error IS true) as 'Error %', "
            "average(duration)*1000 as 'Avg ms' "
            "FROM Transaction WHERE appName = 'demo-aim-guardrail' SINCE 1 hour ago"
        ],
    ),
    billboard(
        "LLM Service — Health",
        col=9, row=1, w=4, h=3,
        queries=[
            "SELECT rate(count(*), 1 minute) as 'Req/min', "
            "percentage(count(*), WHERE error IS true) as 'Error %', "
            "average(duration)*1000 as 'Avg ms' "
            "FROM Transaction WHERE appName = 'demo-aim-llm' SINCE 1 hour ago"
        ],
    ),
    # Row 4-6: Throughput timeseries
    line(
        "Request Throughput (req/min) — All Services",
        col=1, row=4, w=12, h=3,
        queries=[
            "SELECT rate(count(*), 1 minute) FROM Transaction "
            "WHERE appName IN ('demo-aim-gateway','demo-aim-guardrail','demo-aim-llm') "
            "FACET appName TIMESERIES 1 minute SINCE 1 hour ago"
        ],
    ),
    # Row 7-9: Latency timeseries (LLM chat calls)
    line(
        "Response Latency (ms) — LLM Chat Endpoints",
        col=1, row=7, w=8, h=3,
        queries=[
            "SELECT average(duration)*1000, percentile(duration*1000, 95) "
            "FROM Transaction "
            "WHERE appName IN ('demo-aim-gateway','demo-aim-llm') "
            "AND name LIKE '%chat%' "
            "FACET appName TIMESERIES 1 minute SINCE 1 hour ago"
        ],
    ),
    billboard(
        "E2E Latency (last 1h)",
        col=9, row=7, w=4, h=3,
        queries=[
            "SELECT average(duration)*1000 as 'Avg (ms)', "
            "percentile(duration*1000, 95) as 'P95 (ms)', "
            "percentile(duration*1000, 99) as 'P99 (ms)' "
            "FROM Transaction WHERE appName = 'demo-aim-gateway' "
            "AND name LIKE '%chat%' SINCE 1 hour ago"
        ],
    ),
    # Row 10-12: Top endpoints table
    table(
        "Top Transactions — All Services",
        col=1, row=10, w=12, h=4,
        queries=[
            "SELECT count(*) as 'calls', "
            "average(duration)*1000 as 'avg_ms', "
            "percentage(count(*), WHERE error IS true) as 'error_pct' "
            "FROM Transaction "
            "WHERE appName IN ('demo-aim-gateway','demo-aim-guardrail','demo-aim-llm') "
            "FACET appName, name SINCE 1 hour ago LIMIT 20"
        ],
    ),
]

# ── Page 2: AI Monitoring ────────────────────────────────────────────────────
page2_widgets = [
    # Row 1-3: LLM KPI billboards
    billboard(
        "LLM Calls (1h)",
        col=1, row=1, w=3, h=3,
        queries=["SELECT count(*) as 'LLM Calls' FROM LlmChatCompletionSummary "
                 "WHERE appName = 'demo-aim-llm' SINCE 1 hour ago"],
    ),
    billboard(
        "Avg LLM Duration",
        col=4, row=1, w=3, h=3,
        queries=["SELECT average(duration)*1000 as 'Avg ms' FROM LlmChatCompletionSummary "
                 "WHERE appName = 'demo-aim-llm' SINCE 1 hour ago"],
    ),
    billboard(
        "Time to First Token",
        col=7, row=1, w=3, h=3,
        queries=["SELECT average(time_to_first_token)*1000 as 'TTFT (ms)' "
                 "FROM LlmChatCompletionSummary "
                 "WHERE appName = 'demo-aim-llm' SINCE 1 hour ago"],
    ),
    billboard(
        "Models in Use",
        col=10, row=1, w=3, h=3,
        queries=["SELECT uniqueCount(llm.model) as 'Models' FROM LlmChatCompletionSummary "
                 "WHERE appName = 'demo-aim-llm' SINCE 1 hour ago"],
    ),
    # Row 4-6: Calls & duration by model
    bar(
        "LLM Calls by Model",
        col=1, row=4, w=4, h=3,
        queries=["SELECT count(*) FROM LlmChatCompletionSummary "
                 "WHERE appName = 'demo-aim-llm' FACET llm.model SINCE 1 day ago"],
    ),
    bar(
        "Avg Duration by Model (ms)",
        col=5, row=4, w=4, h=3,
        queries=["SELECT average(duration)*1000 as 'avg ms' FROM LlmChatCompletionSummary "
                 "WHERE appName = 'demo-aim-llm' FACET llm.model SINCE 1 day ago"],
    ),
    pie(
        "Traffic Share by Provider",
        col=9, row=4, w=4, h=3,
        queries=["SELECT count(*) FROM LlmChatCompletionSummary "
                 "WHERE appName = 'demo-aim-llm' FACET llm.provider SINCE 1 day ago"],
    ),
    # Row 7-9: LLM duration timeseries by model
    line(
        "LLM Call Duration by Model (ms) — Timeseries",
        col=1, row=7, w=12, h=3,
        queries=["SELECT average(duration)*1000 as 'avg_ms' "
                 "FROM LlmChatCompletionSummary "
                 "WHERE appName = 'demo-aim-llm' "
                 "FACET llm.model TIMESERIES 5 minutes SINCE 1 day ago"],
    ),
    # Row 10-14: LLM completions table
    table(
        "Recent LLM Completions",
        col=1, row=10, w=12, h=5,
        queries=["SELECT timestamp, llm.model, llm.provider, llm.user_id, "
                 "llm.prompt_length as 'prompt_len', "
                 "numeric(duration)*1000 as 'duration_ms', "
                 "time_to_first_token*1000 as 'ttft_ms', "
                 "response.choices.finish_reason as 'finish_reason' "
                 "FROM LlmChatCompletionSummary "
                 "WHERE appName = 'demo-aim-llm' "
                 "SINCE 1 day ago ORDER BY timestamp DESC LIMIT 100"],
    ),
]

# ── Page 3: Browser & Logs ───────────────────────────────────────────────────
page3_widgets = [
    # Row 1-3: Browser KPIs
    billboard(
        "Browser — Page Views (1h)",
        col=1, row=1, w=4, h=3,
        queries=["SELECT count(*) as 'Page Views', "
                 "average(duration)*1000 as 'Avg Load (ms)' "
                 "FROM PageView WHERE appName = 'demo-aim-frontend' SINCE 1 hour ago"],
    ),
    billboard(
        "Browser — JS Errors (1h)",
        col=5, row=1, w=4, h=3,
        queries=["SELECT count(*) as 'JS Errors' FROM JavaScriptError "
                 "WHERE appName = 'demo-aim-frontend' SINCE 1 hour ago"],
    ),
    billboard(
        "Browser — Core Web Vitals",
        col=9, row=1, w=4, h=3,
        queries=["SELECT average(largestContentfulPaint) as 'LCP (ms)', "
                 "average(firstInputDelay) as 'FID (ms)', "
                 "average(cumulativeLayoutShift) as 'CLS' "
                 "FROM PageViewTiming WHERE appName = 'demo-aim-frontend' SINCE 1 hour ago"],
    ),
    # Row 4-6: Browser page load timeseries
    line(
        "Page Load Time — Timeseries",
        col=1, row=4, w=8, h=3,
        queries=["SELECT average(duration)*1000 as 'Avg Load (ms)', "
                 "percentile(duration*1000, 95) as 'P95 (ms)' "
                 "FROM PageView WHERE appName = 'demo-aim-frontend' "
                 "TIMESERIES 5 minutes SINCE 1 day ago"],
    ),
    billboard(
        "Browser — AJAX Calls (1h)",
        col=9, row=4, w=4, h=3,
        queries=["SELECT count(*) as 'AJAX Calls', "
                 "percentage(count(*), WHERE httpResponseCode >= 400) as 'Error %' "
                 "FROM AjaxRequest WHERE appName = 'demo-aim-frontend' SINCE 1 hour ago"],
    ),
    # Row 7-9: Log volume timeseries
    area(
        "Log Volume — All Services",
        col=1, row=7, w=12, h=3,
        queries=["SELECT count(*) FROM Log "
                 "WHERE entity.name IN ('demo-aim-gateway','demo-aim-guardrail','demo-aim-llm') "
                 "FACET entity.name TIMESERIES 5 minutes SINCE 1 day ago"],
    ),
    # Row 10-12: Error logs table
    table(
        "Recent Error Logs",
        col=1, row=10, w=12, h=4,
        queries=["SELECT timestamp, entity.name, level, message "
                 "FROM Log "
                 "WHERE entity.name IN ('demo-aim-gateway','demo-aim-guardrail','demo-aim-llm') "
                 "AND level IN ('error','critical','ERROR','CRITICAL') "
                 "SINCE 1 day ago ORDER BY timestamp DESC LIMIT 50"],
    ),
]

# ── Dashboard definition ─────────────────────────────────────────────────────
dashboard = {
    "name": "AIM Tech Stack Demo",
    "permissions": "PUBLIC_READ_WRITE",
    "pages": [
        {
            "name": "Service Overview",
            "description": "Gateway → Guardrail → LLM: throughput, latency, top transactions",
            "widgets": page1_widgets,
        },
        {
            "name": "AI Monitoring",
            "description": "LLM call volume, duration, TTFT, per-model breakdown, recent completions",
            "widgets": page2_widgets,
        },
        {
            "name": "Browser & Logs",
            "description": "RUM / Browser agent, Core Web Vitals, log volume, error logs",
            "widgets": page3_widgets,
        },
    ],
}

MUTATION = """
mutation CreateDashboard($accountId: Int!, $dashboard: DashboardInput!) {
  dashboardCreate(accountId: $accountId, dashboard: $dashboard) {
    entityResult {
      guid
      name
    }
    errors {
      description
      type
    }
  }
}
"""

payload = json.dumps({
    "query": MUTATION,
    "variables": {"accountId": ACCOUNT_ID, "dashboard": dashboard},
}).encode("utf-8")

req = urllib.request.Request(
    NERDGRAPH_URL,
    data=payload,
    headers={
        "Content-Type": "application/json",
        "API-Key": USER_KEY,
    },
    method="POST",
)

print(f"Creating dashboard in account {ACCOUNT_ID}...")
try:
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read())
except urllib.error.HTTPError as e:
    print(f"HTTP {e.code}: {e.read().decode()}", file=sys.stderr)
    sys.exit(1)

if "errors" in body:
    print("GraphQL errors:", json.dumps(body["errors"], indent=2), file=sys.stderr)
    sys.exit(1)

result = body.get("data", {}).get("dashboardCreate", {})
errors = result.get("errors", [])
if errors:
    print("Dashboard creation errors:", json.dumps(errors, indent=2), file=sys.stderr)
    sys.exit(1)

entity = result.get("entityResult", {})
guid = entity.get('guid', '')
print(f"\n✓ Dashboard created!")
print(f"  Name: {entity.get('name')}")
print(f"  GUID: {guid}")
if guid:
    print(f"  URL:  https://one.newrelic.com/redirect/entity/{guid}")

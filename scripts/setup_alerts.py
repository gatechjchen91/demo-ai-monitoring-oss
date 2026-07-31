#!/usr/bin/env python3
"""One-time setup for demo alerts.

Creates (idempotently):
  - Alert policy "demo-aim-monitoring"
  - NRQL static conditions on the 3 services that will fire when a
    demo scenario is active.

After running once, the policy + condition IDs are stored in
alert_state.json (repo root) so re-runs skip creation.

Usage: python3 scripts/setup_alerts.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
STATE_FILE = ROOT / "alert_state.json"
NERDGRAPH_URL = "https://api.newrelic.com/graphql"
ACCOUNT_ID: int  # set in main() from NEW_RELIC_ACCOUNT_ID
POLICY_NAME = "demo-aim-monitoring"

# Each condition: (display name, NRQL, threshold seconds, what scenario triggers it)
CONDITIONS = [
    {
        "name": "demo-aim-gateway latency > 2s",
        "nrql": "SELECT average(duration) FROM Transaction "
                "WHERE appName = 'demo-aim-gateway' AND `request.uri` LIKE '/api/chat/%'",
        "threshold": 2.0,
        "operator": "ABOVE",
        "duration": 60,  # seconds
    },
    {
        "name": "demo-aim-gateway error rate > 5%",
        "nrql": "SELECT percentage(count(*), WHERE error IS true) "
                "FROM Transaction WHERE appName = 'demo-aim-gateway'",
        "threshold": 5.0,
        "operator": "ABOVE",
        "duration": 60,
    },
    {
        "name": "demo-aim-llm latency > 4s",
        "nrql": "SELECT average(duration) FROM Transaction "
                "WHERE appName = 'demo-aim-llm'",
        "threshold": 4.0,
        "operator": "ABOVE",
        "duration": 60,
    },
]


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    if not ENV_FILE.exists():
        return env
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()
    return env


def gql(api_key: str, query: str, variables: dict | None = None) -> dict:
    r = requests.post(
        NERDGRAPH_URL,
        headers={"Api-Key": api_key, "Content-Type": "application/json"},
        json={"query": query, "variables": variables or {}},
        timeout=30,
    )
    r.raise_for_status()
    data = r.json()
    if data.get("errors"):
        raise RuntimeError(f"NerdGraph errors: {json.dumps(data['errors'], indent=2)}")
    return data["data"]


def find_or_create_policy(api_key: str) -> str:
    """Returns the policy ID, creating it if needed."""
    search = gql(api_key, """
        query($acct: Int!, $name: String!) {
          actor {
            account(id: $acct) {
              alerts {
                policiesSearch(searchCriteria: {nameLike: $name}) {
                  policies { id name }
                }
              }
            }
          }
        }
    """, {"acct": ACCOUNT_ID, "name": POLICY_NAME})

    for p in search["actor"]["account"]["alerts"]["policiesSearch"]["policies"]:
        if p["name"] == POLICY_NAME:
            print(f"  ✓ policy already exists: id={p['id']}")
            return p["id"]

    created = gql(api_key, """
        mutation($acct: Int!, $name: String!) {
          alertsPolicyCreate(accountId: $acct, policy: {
            name: $name,
            incidentPreference: PER_CONDITION
          }) { id name }
        }
    """, {"acct": ACCOUNT_ID, "name": POLICY_NAME})
    pid = created["alertsPolicyCreate"]["id"]
    print(f"  ✓ created policy: id={pid}")
    return pid


def find_or_create_condition(api_key: str, policy_id: str, spec: dict) -> str:
    existing = gql(api_key, """
        query($acct: Int!, $sc: AlertsNrqlConditionsSearchCriteriaInput) {
          actor {
            account(id: $acct) {
              alerts {
                nrqlConditionsSearch(searchCriteria: $sc) {
                  nrqlConditions { id name }
                }
              }
            }
          }
        }
    """, {"acct": ACCOUNT_ID, "sc": {"name": spec["name"], "policyId": policy_id}})

    for c in existing["actor"]["account"]["alerts"]["nrqlConditionsSearch"]["nrqlConditions"]:
        if c["name"] == spec["name"]:
            print(f"  ✓ condition already exists: {spec['name']!r} id={c['id']}")
            return c["id"]

    mutation = """
        mutation($acct: Int!, $pid: ID!, $cond: AlertsNrqlConditionStaticInput!) {
          alertsNrqlConditionStaticCreate(
            accountId: $acct, policyId: $pid, condition: $cond
          ) { id name }
        }
    """
    condition_input = {
        "name": spec["name"],
        "enabled": True,
        "nrql": {"query": spec["nrql"]},
        "valueFunction": "SINGLE_VALUE",
        "terms": [{
            "operator": spec["operator"],
            "priority": "CRITICAL",
            "threshold": spec["threshold"],
            "thresholdDuration": spec["duration"],
            "thresholdOccurrences": "AT_LEAST_ONCE",
        }],
        "signal": {
            "aggregationWindow": 60,
            "aggregationMethod": "EVENT_FLOW",
            "aggregationDelay": 60,
        },
        "violationTimeLimitSeconds": 86400,
    }
    created = gql(api_key, mutation, {"acct": ACCOUNT_ID, "pid": policy_id, "cond": condition_input})
    cid = created["alertsNrqlConditionStaticCreate"]["id"]
    print(f"  ✓ created condition: {spec['name']!r} id={cid}")
    return cid


def main() -> int:
    global ACCOUNT_ID
    env = load_env()
    api_key = env.get("NEW_RELIC_USER_API_KEY") or os.environ.get("NEW_RELIC_USER_API_KEY", "")
    if not api_key.startswith("NRAK-"):
        print("ERROR: NEW_RELIC_USER_API_KEY (NRAK-...) not set in .env or env.", file=sys.stderr)
        return 1

    account_id_raw = env.get("NEW_RELIC_ACCOUNT_ID") or os.environ.get("NEW_RELIC_ACCOUNT_ID", "")
    if not account_id_raw:
        print("ERROR: NEW_RELIC_ACCOUNT_ID not set in .env or env.", file=sys.stderr)
        return 1
    ACCOUNT_ID = int(account_id_raw)

    print(f"Setting up demo alerts in account {ACCOUNT_ID}…")
    policy_id = find_or_create_policy(api_key)
    condition_ids: dict[str, str] = {}
    for spec in CONDITIONS:
        condition_ids[spec["name"]] = find_or_create_condition(api_key, policy_id, spec)

    state = {
        "account_id": ACCOUNT_ID,
        "policy_id": policy_id,
        "policy_name": POLICY_NAME,
        "conditions": condition_ids,
    }
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n")
    print(f"\nSaved → {STATE_FILE.relative_to(ROOT)}")
    print(f"\nView the policy:")
    print(f"  https://one.newrelic.com/alerts-ai/condition-builder/policy-view/{policy_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

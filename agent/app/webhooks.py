"""Simple webhook system.

Subscribe a URL to events; the agent POSTs a JSON payload when they fire.

Events:
  project.generated   — AI created a project (payload: project summary)
  task.assigned       — a task was assigned (payload: task, employee, evidence score)
  estimate.created    — an AI estimate was produced

Failures are logged and never break the main flow.
"""

import json
import logging
from datetime import datetime, timezone

import httpx

from .db import q, x

log = logging.getLogger("webhooks")

EVENTS = ["project.generated", "task.assigned", "estimate.created", "*"]


def ensure_table():
    x("""CREATE TABLE IF NOT EXISTS webhook_subscription (
            webhook_id SERIAL PRIMARY KEY,
            url        VARCHAR(500) NOT NULL,
            event      VARCHAR(50) NOT NULL DEFAULT '*',
            active     BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )""")


def subscribe(url: str, event: str = "*") -> dict:
    if event not in EVENTS:
        return {"error": f"unknown event '{event}', valid: {EVENTS}"}
    row = q("INSERT INTO webhook_subscription (url, event) VALUES (%s,%s) RETURNING webhook_id",
            (url, event))
    return {"webhook_id": row[0]["webhook_id"], "url": url, "event": event}


def list_subscriptions() -> list[dict]:
    return q("SELECT * FROM webhook_subscription ORDER BY webhook_id")


def unsubscribe(webhook_id: int) -> dict:
    q("DELETE FROM webhook_subscription WHERE webhook_id=%s RETURNING webhook_id", (webhook_id,))
    return {"deleted": webhook_id}


def notify(event: str, payload: dict):
    """Fire-and-forget POST to all matching active subscriptions."""
    subs = q("""SELECT url FROM webhook_subscription
                WHERE active AND (event=%s OR event='*')""", (event,))
    if not subs:
        return
    body = {"event": event, "timestamp": datetime.now(timezone.utc).isoformat(), "data": payload}
    for s in subs:
        try:
            httpx.post(s["url"], json=body, timeout=5.0)
            log.info("webhook %s → %s ok", event, s["url"])
        except Exception as e:
            log.warning("webhook %s → %s failed: %s", event, s["url"], e)


def safe_notify(event: str, payload: dict):
    try:
        notify(event, json.loads(json.dumps(payload, default=str)))
    except Exception as e:
        log.warning("notify failed: %s", e)

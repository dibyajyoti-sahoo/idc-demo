"""Per-request debug context: collects executed SQL + LLM token usage.

Uses contextvars so tool calls made inside sub-agents (same async context tree)
land in the right request's collector.
"""

import os

from langchain_core.callbacks import BaseCallbackHandler

# Request-scoped registry. Sub-agent tools may execute in worker threads where
# contextvars don't propagate reliably, so we use module-level state reset at the
# start of every /chat request (fine for this single-process POC).
_SQL_LOG: list[dict] = []
_USER = {"name": "agent"}


def start_request(username: str):
    _SQL_LOG.clear()
    _USER["name"] = username or "anonymous"


def end_request() -> list[dict]:
    _USER["name"] = "agent"
    return list(_SQL_LOG)


def get_sql() -> list[dict]:
    return list(_SQL_LOG)


def log_sql(entry: dict):
    _SQL_LOG.append(entry)


def get_user() -> str:
    return _USER["name"]


class UsageTracker(BaseCallbackHandler):
    """Sums token usage across every LLM call in the request (incl. sub-agents)."""

    def __init__(self):
        self.input_tokens = 0
        self.output_tokens = 0
        self.llm_calls = 0

    def on_llm_end(self, response, **kwargs):
        self.llm_calls += 1
        try:
            for gens in response.generations:
                for g in gens:
                    um = getattr(getattr(g, "message", None), "usage_metadata", None)
                    if um:
                        self.input_tokens += um.get("input_tokens", 0)
                        self.output_tokens += um.get("output_tokens", 0)
        except Exception:
            pass


# USD per 1M tokens (input, output); override via env PRICE_IN_USD / PRICE_OUT_USD
PRICING = {
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
}
DEFAULT_PRICE = (0.40, 1.60)
INR_PER_USD = float(os.getenv("INR_PER_USD", "88"))


def cost(model: str, input_tokens: int, output_tokens: int) -> dict:
    p_in = float(os.getenv("PRICE_IN_USD", 0) or 0)
    p_out = float(os.getenv("PRICE_OUT_USD", 0) or 0)
    if not (p_in and p_out):
        p_in, p_out = PRICING.get(model, DEFAULT_PRICE)
    usd = input_tokens / 1e6 * p_in + output_tokens / 1e6 * p_out
    return {"cost_usd": round(usd, 6), "cost_inr": round(usd * INR_PER_USD, 4),
            "price_per_1m_usd": {"input": p_in, "output": p_out},
            "inr_per_usd": INR_PER_USD}

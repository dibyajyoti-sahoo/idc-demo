"""Token and cost accounting for a planning run.

Every LLM call in a delivery plan — intake, blueprint, task generation, refinement —
is metered through one `Tracker`. It collects LangChain's `usage_metadata` (which
already includes cached-prompt and reasoning-token breakdowns where the provider
reports them), prices it per model, and hands back a summary the UI can show.

Prices are USD per 1 million tokens and are overridable without a code change:

    AI_PRICE_GPT_4O="2.50/10.00"        # input/output
    AI_PRICE_DEFAULT="1.00/4.00"

so a price change never means a redeploy.
"""

import logging
import os
import re
from threading import Lock

from langchain_core.callbacks import BaseCallbackHandler

log = logging.getLogger("usage")

# USD per 1M tokens: model prefix -> (input, cached input, output)
PRICES: dict[str, tuple[float, float, float]] = {
    "gpt-4.1-nano":  (0.10,  0.025, 0.40),
    "gpt-4.1-mini":  (0.40,  0.10,  1.60),
    "gpt-4.1":       (2.00,  0.50,  8.00),
    "gpt-4o-mini":   (0.15,  0.075, 0.60),
    "gpt-4o":        (2.50,  1.25, 10.00),
    "o4-mini":       (1.10,  0.275, 4.40),
    "o3-mini":       (1.10,  0.55,  4.40),
    "o3":            (2.00,  0.50,  8.00),
    "gpt-5-mini":    (0.25,  0.025, 2.00),
    "gpt-5":         (1.25,  0.125, 10.00),
}
DEFAULT_PRICE = (1.00, 0.25, 4.00)


def _env_override(model: str) -> tuple[float, float, float] | None:
    """AI_PRICE_GPT_4O="2.50/10.00" or "2.50/1.25/10.00" (input/cached/output)."""
    key = "AI_PRICE_" + re.sub(r"[^A-Z0-9]+", "_", model.upper()).strip("_")
    raw = os.getenv(key) or os.getenv("AI_PRICE_DEFAULT")
    if not raw:
        return None
    try:
        parts = [float(x) for x in raw.split("/")]
        if len(parts) == 2:
            return (parts[0], parts[0] / 2, parts[1])
        if len(parts) == 3:
            return tuple(parts)          # type: ignore[return-value]
    except ValueError:
        log.warning("ignoring malformed %s=%r", key, raw)
    return None


def price_for(model: str) -> tuple[float, float, float]:
    if (o := _env_override(model)):
        return o
    m = (model or "").lower()
    for prefix in sorted(PRICES, key=len, reverse=True):   # longest match wins
        if m.startswith(prefix):
            return PRICES[prefix]
    return DEFAULT_PRICE


def cost(model: str, input_tokens: int, output_tokens: int, cached: int = 0) -> float:
    inp, cache_rate, out = price_for(model)
    billable_input = max(0, input_tokens - cached)
    return round((billable_input * inp + cached * cache_rate + output_tokens * out) / 1e6, 6)


class Tracker(BaseCallbackHandler):
    """Pass as a callback to every LLM call in one planning run.

    Thread-safe, because deepagents runs sub-agents concurrently.
    """

    def __init__(self, model: str = ""):
        self.model = model
        self.calls: list[dict] = []
        self._lock = Lock()

    # LangChain hands the whole LLMResult here, usage included
    def on_llm_end(self, response, **kwargs):
        try:
            model = self.model
            usage = {}
            for gen_list in (response.generations or []):
                for gen in gen_list:
                    msg = getattr(gen, "message", None)
                    if msg is not None and getattr(msg, "usage_metadata", None):
                        usage = msg.usage_metadata
                        model = (msg.response_metadata or {}).get("model_name") or model
                        break
                if usage:
                    break
            if not usage:                       # some providers only fill llm_output
                out = response.llm_output or {}
                tk = out.get("token_usage") or {}
                model = out.get("model_name") or model
                usage = {"input_tokens": tk.get("prompt_tokens", 0),
                         "output_tokens": tk.get("completion_tokens", 0),
                         "total_tokens": tk.get("total_tokens", 0)}
            if not (usage.get("input_tokens") or usage.get("output_tokens")):
                return

            cached = ((usage.get("input_token_details") or {}).get("cache_read", 0)) or 0
            reasoning = ((usage.get("output_token_details") or {}).get("reasoning", 0)) or 0
            entry = {
                "model": model or self.model,
                "run": (kwargs.get("tags") or [None])[0],
                "input_tokens": int(usage.get("input_tokens", 0)),
                "output_tokens": int(usage.get("output_tokens", 0)),
                "cached_tokens": int(cached),
                "reasoning_tokens": int(reasoning),
            }
            entry["total_tokens"] = entry["input_tokens"] + entry["output_tokens"]
            entry["cost_usd"] = cost(entry["model"], entry["input_tokens"],
                                     entry["output_tokens"], entry["cached_tokens"])
            with self._lock:
                self.calls.append(entry)
        except Exception:                       # metering must never break planning
            log.debug("could not read token usage", exc_info=True)

    def summary(self) -> dict:
        with self._lock:
            calls = list(self.calls)
        if not calls:
            return {"calls": 0, "total_tokens": 0, "cost_usd": 0.0, "by_step": [],
                    "note": "the provider did not report token usage"}
        by_step: dict[str, dict] = {}
        for c in calls:
            k = c["run"] or "llm"
            s = by_step.setdefault(k, {"step": k, "calls": 0, "input_tokens": 0,
                                       "output_tokens": 0, "cost_usd": 0.0})
            s["calls"] += 1
            s["input_tokens"] += c["input_tokens"]
            s["output_tokens"] += c["output_tokens"]
            s["cost_usd"] = round(s["cost_usd"] + c["cost_usd"], 6)
        total_in = sum(c["input_tokens"] for c in calls)
        total_out = sum(c["output_tokens"] for c in calls)
        total_cost = round(sum(c["cost_usd"] for c in calls), 6)
        models = sorted({c["model"] for c in calls if c["model"]})
        return {
            "calls": len(calls),
            "models": models,
            "input_tokens": total_in,
            "output_tokens": total_out,
            "cached_tokens": sum(c["cached_tokens"] for c in calls),
            "reasoning_tokens": sum(c["reasoning_tokens"] for c in calls),
            "total_tokens": total_in + total_out,
            "cost_usd": total_cost,
            "cost_display": f"${total_cost:.4f}" if total_cost < 1 else f"${total_cost:.2f}",
            "by_step": sorted(by_step.values(), key=lambda s: -s["cost_usd"]),
            "prices_usd_per_1m": {m: price_for(m) for m in models},
        }

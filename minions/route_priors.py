"""Numbers `route_options` falls back on. Data only, no logic.

QUALITY and LATENCY are copied from the cloud-versus-local trial (docs/cloud-vs-local-trial.md, run 2026-11-22):
quality is a 0..100 score on the trial's scored sets, latency is seconds per call (p50, p95). A pair that is not in
the table is "unmeasured". AGENT numbers are stated assumptions, not measurements, and are labelled as such in the
output. Prices are approximate public list prices or caps, in cents.
"""
from __future__ import annotations

# (model name, kind) -> score 0..100
QUALITY: dict = {
    ("air-qwen", "classify"): 84.9, ("air-qwen", "extract"): 93.3, ("air-qwen", "summarize"): 85.0,
    ("air-qwen", "check_claims"): 96.3, ("air-qwen", "ask"): 100.0, ("air-qwen", "grounded"): 96.8,
    ("typesafe-jev", "classify"): 100.0, ("groq-gptoss20b", "classify"): 96.9,
}
# (model name, kind) -> (p50, p95) seconds per call
LATENCY: dict = {
    ("air-qwen", "classify"): (0.6, 0.6), ("air-qwen", "extract"): (2.2, 2.3), ("air-qwen", "summarize"): (1.9, 2.6),
    ("air-qwen", "check_claims"): (3.7, 16.8), ("air-qwen", "ask"): (1.3, 2.2), ("air-qwen", "grounded"): (1.8, 2.8),
    ("typesafe-jev", "classify"): (0.2, 0.2), ("groq-gptoss20b", "classify"): (0.4, 0.5),
}
PRIOR_ALIAS = {"summarize_url": "summarize"}   # a tool that shares another tool's route shares its prior
# Fetching kinds add the time to fetch a page. The ledger records only the total, not the time before the model
# call, so this is a stated prior (low confidence): p95 is the fetch code's hard cap (fetch.TIMEOUT_S, tested to
# match), p50 an assumption.
FETCH_PRIOR = {"summarize_url": (5.0, 15.0)}
ADEQUATE_QUALITY = 80.0
REFERENCE_MODEL = "air-qwen"   # an unmeasured local model is assumed to be this much slower (assumption)
UNMEASURED_SLOWDOWN = 1.5

# Machines: memory in GB and the time to load a model that is not resident, in seconds.
HOSTS = {"air": {"ram_gb": 24.0, "load_s": 25.0}, "mini": {"ram_gb": 16.0, "load_s": 20.0}}
OTHER_HOST = {"ram_gb": 16.0, "load_s": 25.0}
DEFAULT_MODEL_GB = 6.0
DAY_MEMORY_SHARE, NIGHT_MEMORY_SHARE = 0.5, 0.8
NIGHT_START_H, NIGHT_END_H = 22, 7
NIGHT_PARALLEL, NIGHT_SPEEDUP = 2, 1.6

# Cloud minion lanes: only where the trial measured a pass, in this order. Public (low) text only.
CLOUD_LANES = {"classify": ("typesafe-jev", "groq-gptoss20b")}
# Hosted Jev is priced per INPUT token; output tokens are free. The ONE constant to change. Source: the owner,
# 2026-11-22 (42 USD per billion input tokens). The token count of a call is the estimate: about 4 characters per
# token from the text length (default 2000 characters, 500 tokens, per item), or the mean prompt tokens of the
# worker's ledger rows when it has at least MIN_LEDGER_ROWS of them.
JEV_USD_PER_MILLION_INPUT_TOKENS = 0.042
JEV_PRICE_SOURCE = "owner, 2026-11-22"
CHARS_PER_TOKEN = 4
DEFAULT_ITEM_CHARS = 2000
NEGLIGIBLE_CENTS = 1.0   # a job whose whole cost is under this counts as free when picking for today and whenever
# cents per call for models billed some other way. Groq's free tier bills nothing.
CLOUD_COST_CENTS = {"groq-gptoss20b": 0.0}
CLOUD_LIST_PRICE_NOTE = {"groq-gptoss20b": "free tier (list price about 0.02 cents a call)"}
JEV_CREDIT_CENTS = 1800.0
PROBE_TIMEOUT_S = 1.5
CLOUD_LIST_PRICE_NOTE = {"groq-gptoss20b": "free tier (list price about 0.02 cents a call)"}
JEV_CREDIT_CENTS = 1800.0

# Agent lanes (subagents): assumptions. setup seconds, per-item (p50, p95) seconds, cents per item.
MINION_KINDS = ("classify", "extract", "summarize", "check_claims", "ask", "grounded")
AGENT_KINDS = ("code", "open-ended")
KINDS = MINION_KINDS + AGENT_KINDS
AGENTS = {
    "haiku": {"setup_s": 10.0, "item": (1.2, 3.0), "cents": 0.1, "piece": (20.0, 45.0), "piece_cents": 2.0},
    "sonnet": {"setup_s": 12.0, "item": (2.5, 6.0), "cents": 0.5, "piece": (60.0, 150.0), "piece_cents": 8.0},
    "opus": {"setup_s": 15.0, "item": (5.0, 12.0), "cents": 2.5, "piece": (120.0, 300.0), "piece_cents": 40.0},
}

URGENCIES = ("now", "today", "whenever")
CONTEXTS = {"interactive": "now", "scheduled": "whenever", "background": "whenever"}
BUDGET_S = {"now": 120.0, "today": 3600.0, "whenever": None}
COST_CAP_CENTS = {"now": 100.0, "today": 20.0, "whenever": 0.0}
MAX_ITEMS = 100000
TIE_BAND = 1.25   # for `now`: lanes within this factor of the fastest count as tied; the cheaper wins
SPLIT_MIN_ITEMS = 8
SPLIT_MIN_GAIN = 1.25
MIN_LEDGER_ROWS = 5

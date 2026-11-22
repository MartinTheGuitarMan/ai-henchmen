"""route_options: advise which WORKER should take a step or a batch, where it runs, how long it takes, what it costs,
and how to split a batch. Advice only: nothing is started and no model is called. Everything is computed by plain
code from the roster (read, never edited), the run ledger, the privacy map and the numbers of the cloud-versus-local
trial (`route_priors.py`). The rules are fixed in docs/route-options-trial.md.

Vocabulary: WORKER is the umbrella. A MINION does one narrow step the caller chose (local or cloud models through the
tools, hosted Jev); an AGENT picks its own steps (Haiku, Sonnet, Opus subagents). Lane ids: `air`, `mini`, `local`,
`cloud:<model>`, `agent:<name>`.
"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from . import ledger, privacy
from . import route_priors as P
from .config import Roster
from .errors import BadInput

RANK = {"low": 0, "personal": 1, "restricted": 2}
WHERE = {"air": "Air", "mini": "Mini", "local": "local machine"}


# ---------- input checks ----------
def _check_inputs(kind, n_items, sensitive, urgency, hard, context, source_path, privacy_class) -> None:
    if kind not in P.KINDS:
        raise BadInput(f"kind must be one of {list(P.KINDS)}, got {kind!r}")
    if isinstance(n_items, bool) or not isinstance(n_items, int) or not 1 <= n_items <= P.MAX_ITEMS:
        raise BadInput(f"n_items must be a whole number from 1 to {P.MAX_ITEMS}, got {n_items!r}")
    for name, v in (("sensitive", sensitive), ("hard", hard)):
        if not isinstance(v, bool):
            raise BadInput(f"{name} must be true or false, got {v!r}")
    if urgency is not None and urgency not in P.URGENCIES:
        raise BadInput(f"urgency must be one of {list(P.URGENCIES)} or left out, got {urgency!r}")
    if context is not None and context not in P.CONTEXTS:
        raise BadInput(f"context must be one of {list(P.CONTEXTS)} or left out, got {context!r}")
    if privacy_class not in ("", None) and privacy_class not in RANK:
        raise BadInput(f"privacy_class must be one of {list(RANK)}, got {privacy_class!r}")
    if not isinstance(source_path, str):
        raise BadInput("source_path must be a string")


def effective_class(sensitive: bool, privacy_class: str = "", source_path: str = "") -> str:
    """The strictest of: the sensitive flag, an explicit class, and the privacy map's class of the source path. A
    missing or invalid map labels a source path `personal` (privacy.class_of), so a path can only tighten."""
    cls = "personal" if sensitive else "low"
    if privacy_class:
        cls = max(cls, privacy_class, key=RANK.get)
    if source_path.strip():
        cls = max(cls, privacy.class_of(source_path)["class"], key=RANK.get)
    return cls


def _machines(machines) -> dict:
    out = {}
    if machines is None:
        return out
    if not isinstance(machines, dict):
        raise BadInput("machines must be an object like {\"air\": {\"reachable\": true}}")
    for host, st in machines.items():
        if host not in P.HOSTS:
            raise BadInput(f"unknown machine {host!r}; known: {sorted(P.HOSTS)}")
        if not isinstance(st, dict) or not isinstance(st.get("reachable", True), bool) or not isinstance(st.get("busy", False), bool):
            raise BadInput(f"machine {host!r}: expected {{reachable: bool, busy: bool, loaded: [names]}}")
        out[host] = st
    return out


# ---------- ledger estimates ----------
def _pct(xs: list, q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, math.ceil(q * len(xs)) - 1))]


def ledger_latency(rows: list, what: str, worker: str, before: float | None = None) -> tuple | None:
    """(p50, p95, n) seconds per call (or per item for a noted subagent step) of successful rows of one tool on one
    worker, or None with fewer than MIN_LEDGER_ROWS rows. Call rows need a passed check; note rows (a subagent step
    recorded with `ledger note --worker agent:haiku --latency S --items N`) are divided by their item count."""
    xs = []
    for r in rows:
        if r.get("what") != what or r.get("worker") != worker or r.get("error") or not isinstance(r.get("latency_s"), (int, float)):
            continue
        if before is not None and r.get("ts", 0) >= before:
            continue
        if r.get("kind") == "call" and (r.get("check") or {}).get("passed"):
            xs.append(r["latency_s"])
        elif r.get("kind") == "note" and isinstance(r.get("n_items", 1), (int, float)) and r.get("n_items", 1) > 0:
            xs.append(r["latency_s"] / r.get("n_items", 1))
    return (_pct(xs, 0.5), _pct(xs, 0.95), len(xs)) if len(xs) >= P.MIN_LEDGER_ROWS else None


def mean_prompt_tokens(rows: list, worker: str) -> tuple | None:
    """(mean input tokens, n) of a worker's ledger call rows, or None with fewer than MIN_LEDGER_ROWS."""
    xs = [(r.get("tokens") or {}).get("prompt") for r in rows if r.get("kind") == "call" and r.get("worker") == worker]
    xs = [x for x in xs if isinstance(x, (int, float)) and x > 0]
    return (sum(xs) / len(xs), len(xs)) if len(xs) >= P.MIN_LEDGER_ROWS else None


def jev_cents_per_call(rows: list, worker: str, avg_chars: int) -> tuple:
    """(cents per call, token basis). Price per input token is fixed (owner); only the token count is estimated."""
    got = mean_prompt_tokens(rows, worker)
    tokens, basis = (got[0], f"tokens from ledger n={got[1]}") if got else (
        avg_chars / P.CHARS_PER_TOKEN, f"tokens estimate: about {P.CHARS_PER_TOKEN} characters per token, {avg_chars} characters per item")
    return tokens * P.JEV_USD_PER_MILLION_INPUT_TOKENS / 1_000_000 * 100, basis


def per_call_time(rows: list, kind: str, model: str, before: float | None = None) -> tuple | None:
    """(p50, p95, basis) for one model: ledger first, then the trial table, else None."""
    got = ledger_latency(rows, kind, model, before)
    if got:
        return got[0], got[1], f"ledger n={got[2]}"
    base = P.PRIOR_ALIAS.get(kind, kind)   # summarize_url borrows summarize's prior, as its route does
    if (model, base) in P.LATENCY:
        p50, p95 = P.LATENCY[(model, base)]
        if kind in P.FETCH_PRIOR:   # a fetching kind: page fetch time plus the borrowed model time (the ledger has no phase split)
            f50, f95 = P.FETCH_PRIOR[kind]
            return p50 + f50, p95 + f95, f"trial ({base}) + fetch prior, low confidence"
        return p50, p95, "trial" if base == kind else f"trial ({base})"
    return None


def _job_seconds(n: int, p50: float, p95: float, load: float, floor: float = 0.0) -> tuple:
    return (max(load + n * p50, floor), max(load + n * p50 + math.sqrt(n) * max(p95 - p50, 0.0), floor))


# ---------- lanes ----------
def _host_of(name: str) -> str:
    prefix = name.split("-")[0]
    return prefix if prefix in P.HOSTS else "local"


def _lane(id_, worker_kind, where, **kw) -> dict:
    return {"id": id_, "worker_kind": worker_kind, "where": where, "blocked": None, "adequate": False,
            "quality": None, "p50": None, "p95": None, "basis": "unmeasured", "load_s": 0.0, "cents_per": 0.0,
            "cost_note": None, "rpm": None, "model": None, "host": None, "par": 1, **kw}


def _local_lanes(roster: Roster, kind: str, rows: list, state: dict, night: bool, warnings: list) -> list:
    route = roster.routes.get(kind)
    if route is None:
        warnings.append(f"the roster has no route for {kind}; no local lane")
        return []
    seen, lanes = set(), []
    for m in (*route.fast, *route.fallback):
        if m.cloud or m.kind != "fast" or not m.serves(kind):
            continue
        host = _host_of(m.name)
        if host in seen:
            continue
        seen.add(host)
        spec = P.HOSTS.get(host, P.OTHER_HOST)
        lane = _lane(host, "minion", WHERE[host], model=m.name, host=host)
        t = per_call_time(rows, kind, m.name)
        basis_note = None
        if t is None and (P.REFERENCE_MODEL, kind) in P.LATENCY:
            ref = P.LATENCY[(P.REFERENCE_MODEL, kind)]
            t = (ref[0] * P.UNMEASURED_SLOWDOWN, ref[1] * P.UNMEASURED_SLOWDOWN, "assumption (1.5x air-qwen)")
        if t:
            lane["p50"], lane["p95"], lane["basis"] = t
        q = P.QUALITY.get((m.name, kind))
        lane["quality"] = q
        lane["adequate"] = q is not None and q >= P.ADEQUATE_QUALITY
        st = state.get(host)
        if st is not None and not st.get("reachable", True):
            lane["blocked"] = f"machine {host} is unreachable"
        else:
            mem = m.mem_gb or P.DEFAULT_MODEL_GB
            limit = spec["ram_gb"] * (P.NIGHT_MEMORY_SHARE if night else P.DAY_MEMORY_SHARE)
            if mem > limit:
                lane["blocked"] = (f"{m.name} needs about {mem:g} GB, over the {'night' if night else 'day'} memory "
                                   f"margin of {limit:g} GB on {host}")
        loaded = st is not None and m.name in (st.get("loaded") or []) and not st.get("busy", False)
        lane["load_s"] = 0.0 if loaded else spec["load_s"]
        lane["par"] = P.NIGHT_SPEEDUP if night else 1.0
        lane["cost_note"] = "free"
        lane["mem_gb"] = mem if m.mem_gb else P.DEFAULT_MODEL_GB
        lanes.append(lane)
        if st is None:
            warnings.append(f"machine state of {host} unknown: assumed not loaded, load time added")
    return lanes


def _cloud_lanes(roster: Roster, kind: str, rows: list, cls: str, n: int, avg_chars: int) -> list:
    lanes = []
    for name in P.CLOUD_LANES.get(kind, ()):
        m = roster.models.get(name)
        if m is None or not m.cloud or not m.serves(kind):
            continue
        lane = _lane(f"cloud:{name}", "minion", "cloud", model=name, host="cloud", rpm=m.rpm)
        t = per_call_time(rows, kind, name)
        if t:
            lane["p50"], lane["p95"], lane["basis"] = t
        lane["quality"] = P.QUALITY.get((name, kind))
        lane["adequate"] = lane["quality"] is not None and lane["quality"] >= P.ADEQUATE_QUALITY
        lane["cents_per"] = P.CLOUD_COST_CENTS.get(name, 0.0)
        lane["cost_note"] = P.CLOUD_LIST_PRICE_NOTE.get(name)
        if name == "typesafe-jev":
            lane["cents_per"], tok = jev_cents_per_call(rows, name, avg_chars)
            lane["cost_basis"] = f"price: {P.JEV_PRICE_SOURCE}; {tok}"
        if cls != "low":
            lane["blocked"] = "step is private: a cloud minion never gets it"
        elif name == "typesafe-jev" and n * lane["cents_per"] > P.JEV_CREDIT_CENTS:
            lane["blocked"] = "more calls than the hosted Jev credit covers"
        lanes.append(lane)
    return lanes


def _agent_lanes(kind: str, cls: str, hard: bool, n: int, rows: list) -> list:
    lanes = []
    for name, a in P.AGENTS.items():
        if name == "opus" and not hard:
            continue
        piece = kind in P.AGENT_KINDS
        p50, p95 = a["piece"] if piece else a["item"]
        lane = _lane(f"agent:{name}", "agent", "subagent", model=name, host="subagent", p50=p50, p95=p95,
                     basis="assumption", load_s=a["setup_s"], cents_per=a["piece_cents"] if piece else a["cents"])
        got = ledger_latency(rows, kind, f"agent:{name}")
        if got:
            lane["p50"], lane["p95"], lane["basis"] = got[0], got[1], f"ledger n={got[2]} (subagent)"
        lane["adequate"] = (name == "sonnet" or (name == "haiku" and not piece) or (name == "opus" and hard))
        lane["cost_note"] = None
        if cls == "restricted":
            lane["blocked"] = "restricted: nothing leaves this machine, so no subagent"
        lanes.append(lane)
    return lanes


def _estimate(lane: dict, n: int) -> None:
    if lane["p50"] is None:
        lane["wall50"] = lane["wall95"] = None
        lane["cents"] = None
        return
    floor = n / lane["rpm"] * 60.0 if lane["rpm"] else 0.0
    lane["wall50"], lane["wall95"] = _job_seconds(n, lane["p50"], lane["p95"], lane["load_s"], floor)
    lane["cents"] = round(n * lane["cents_per"], 5)


# ---------- picking ----------
def _allowed(lanes: list) -> list:
    return [l for l in lanes if not l["blocked"] and l["wall50"] is not None]


def _fits(lane: dict, urgency: str, p95: bool = False) -> bool:
    budget = P.BUDGET_S[urgency]
    wall = lane["wall95"] if p95 else lane["wall50"]
    return (budget is None or wall <= budget) and lane["cents"] <= P.COST_CAP_CENTS[urgency]


def _fastest(lanes: list) -> dict | None:
    return min(lanes, key=lambda l: l["wall50"]) if lanes else None


def _split(lanes: list, n: int, urgency: str, night: bool, cap: float) -> dict | None:
    """Divide n independent pieces over lanes in proportion to speed. Returns the plan or None."""
    if not lanes:
        return None
    rate = {}
    for l in lanes:
        r = l["par"] / l["p50"]
        if l["rpm"]:
            r = min(r, l["rpm"] / 60.0)
        rate[l["id"]] = r
    total = sum(rate.values())
    shares, left = {}, n
    for l in lanes[:-1]:
        s = min(left, round(n * rate[l["id"]] / total))
        shares[l["id"]], left = s, left - s
    shares[lanes[-1]["id"]] = left
    wall = max(l["load_s"] + shares[l["id"]] / rate[l["id"]] for l in lanes if shares[l["id"]] > 0)
    cents = round(sum(shares[l["id"]] * l["cents_per"] for l in lanes), 2)
    if cents > cap:
        return None
    return {"lanes": [{"lane": l["id"], "pieces": shares[l["id"]]} for l in lanes if shares[l["id"]] > 0],
            "wall_seconds": round(wall), "cost_cents": cents, "parallel_per_machine": P.NIGHT_PARALLEL if night else 1}


def _plan(allowed: list, pick: dict | None, n: int, urgency: str, night: bool, hard: bool) -> dict | None:
    if pick is None:
        return None
    if hard and n < P.SPLIT_MIN_ITEMS:   # one piece, two lanes, compared: for quality
        others = [l for l in allowed if l["id"] != pick["id"] and l["worker_kind"] == pick["worker_kind"] or
                  (l["id"] != pick["id"] and l["where"] == "subagent")]
        if not others:
            return None
        second = _fastest(others)
        return {"purpose": "quorum", "lanes": [{"lane": pick["id"], "pieces": n}, {"lane": second["id"], "pieces": n}],
                "wall_seconds": round(max(pick["wall50"], second["wall50"])),
                "cost_cents": round(pick["cents"] + second["cents"], 2),
                "note": "the same piece on two workers, compared: for quality, not speed"}
    if n < P.SPLIT_MIN_ITEMS:
        return None
    cap = P.COST_CAP_CENTS[urgency]
    cands = [l for l in allowed if l["where"] in WHERE.values()]
    best = None
    sets = [cands]
    if urgency == "now" or (urgency == "today" and pick["wall95"] > P.BUDGET_S["today"]):
        paid = [l for l in allowed if l["where"] in ("cloud", "subagent") and (l["adequate"] or l["where"] == "cloud")
                and l["id"] != "agent:opus" and l["id"] != "agent:sonnet"]
        sets.append(cands + paid)
    for s in sets:
        if len(s) < 2:
            continue
        p = _split(s, n, urgency, night, cap)
        if p and (best is None or p["wall_seconds"] < best["wall_seconds"]):
            best = p
    if best is None or best["wall_seconds"] * P.SPLIT_MIN_GAIN > pick["wall50"]:
        return None
    best["purpose"] = "fan-out"
    best["note"] = "independent pieces in parallel for speed"
    return best


def _choose(urgency: str, kind: str, cls: str, hard: bool, lanes: list, plan_fn) -> tuple:
    """-> (pick lane or None, why code). The rules of docs/route-options-trial.md."""
    allowed = _allowed(lanes)
    by = {l["id"]: l for l in allowed}
    local = [l for l in allowed if l["worker_kind"] == "minion" and l["where"] in WHERE.values()]
    agents = [l for l in allowed if l["worker_kind"] == "agent"]
    if not allowed:
        return None, "none_allowed"
    if len(allowed) == 1:
        return allowed[0], "only_allowed"
    if kind in P.AGENT_KINDS or hard:
        s = by.get("agent:sonnet")
        if s:
            return s, "fastest_adequate"
        best = min(local, key=lambda l: (not l["adequate"], l["wall50"])) if local else None   # measured quality first
        return best, "only_allowed" if best else "none_allowed"
    cloud = [by[i] for i in (f"cloud:{n}" for n in P.CLOUD_LANES.get(kind, ())) if i in by]
    if urgency == "now":   # the fastest adequate worker that fits the budget and the cost cap; a near tie goes to the cheaper
        pool = [l for l in allowed if l["adequate"]]
        fit = [l for l in pool if _fits(l, "now")]
        if fit:
            best = min(l["wall50"] for l in fit)
            return min((l for l in fit if l["wall50"] <= best * P.TIE_BAND), key=lambda l: (l["cents"], l["wall50"])), "fastest_adequate"
        return (_fastest(pool) or _fastest(allowed)), "fastest_adequate"
    if cloud and cls == "low":
        for l in cloud + local:
            if l["cents"] <= P.NEGLIGIBLE_CENTS and (urgency == "whenever" or _fits(l, "today", p95=True)):
                return l, "free_queue" if urgency == "whenever" else "cheapest_adequate"
    air = by.get("air")
    if urgency == "today":
        for l in ([air] if air else []) + [x for x in local if x is not air]:
            if l["wall95"] <= P.BUDGET_S["today"]:
                return l, "cheapest_adequate"
        first = ([air] if air else local[:1])
        if first and plan_fn(first[0]):
            return first[0], "cheapest_adequate"
        ok = sorted((l for l in agents if l["adequate"] and l["cents"] <= P.COST_CAP_CENTS["today"]), key=lambda l: l["wall50"])
        if ok:
            return ok[0], "cheapest_adequate"
        return _fastest(allowed), "fastest_adequate"
    if air:
        return air, "free_queue"
    if local:
        return local[0], "free_queue"
    return None, "none_allowed"


def _sec(s: float) -> str:
    return f"{s:.0f} s" if s < 90 else f"{math.ceil(s / 60)} min"


def _cost(l: dict) -> str:
    c = l["cents"]
    if l.get("cost_basis", "").startswith("price:"):   # a per-token price: small amounts shown with their digits
        return f"about {c:.2g} cents" if c < 10 else f"about {c:.0f} cents"
    if c == 0:
        return "nothing" if not l["cost_note"] or l["cost_note"] == "free" else "nothing, " + l["cost_note"]
    return f"about {c:.0f} cents" if c >= 1 else "under 1 cent"


NAMES = {"air": "Local minion on the Air", "mini": "Local minion on the Mini", "local": "Local minion",
         "agent:haiku": "Haiku", "agent:sonnet": "Sonnet", "agent:opus": "Opus",
         "cloud:typesafe-jev": "Hosted Jev", "cloud:groq-gptoss20b": "Groq gpt-oss 20B"}


def _view(l: dict) -> dict:
    t = None if l["wall50"] is None else {"p50_seconds": round(l["wall50"], 1), "p95_seconds": round(l["wall95"], 1),
                                          "per_call_p50": l["p50"], "per_call_p95": l["p95"], "basis": l["basis"],
                                          "load_seconds": l["load_s"]}
    return {"lane": l["id"], "name": NAMES.get(l["id"], l["id"]), "worker_kind": l["worker_kind"], "where": l["where"],
            "model": l["model"] if l["worker_kind"] == "minion" else None, "time": t,
            "cost": {"cents": l["cents"], "text": _cost(l), "basis": l.get("cost_basis", "free" if l["cents"] == 0 else "assumption")},
            "quality": l["quality"] if l["quality"] is not None else "unmeasured",
            "adequate": l["adequate"],
            "privacy": {"status": "blocked" if l["blocked"] else "allowed", "reason": l["blocked"]}}


def _line(pick: dict | None, others: list, urgency: str, cls: str, warnings: list) -> str:
    if pick is None:
        return "No worker is allowed for this step: ask the owner."
    s = f"{NAMES.get(pick['id'], pick['id'])} takes about {_sec(pick['wall50'])} and costs {_cost(pick)}"
    alt = next((o for o in others if o["id"] != pick["id"]), None)
    if alt:
        s += f"; {NAMES.get(alt['id'], alt['id'])} takes about {_sec(alt['wall50'])} and costs {_cost(alt)}"
    return s + "."


def probe_machines(roster: Roster, http_get=None, timeout: float = P.PROBE_TIMEOUT_S) -> dict:
    """Ask each machine's Ollama (`/api/ps` on the roster's own base_url; LM Studio is never probed) which roster
    models are resident. One short, read-only request per machine, in parallel. A machine that does not answer is
    left out (state unknown, the caller keeps its warning); it is never marked unreachable from one failed probe."""
    from . import lifecycle, manage
    get = http_get or (lambda url: lifecycle.http_get_json(url, timeout))
    roots: dict = {}
    for m in roster.models.values():
        if not m.cloud and m.backend == "ollama" and _host_of(m.name) in P.HOSTS:
            roots.setdefault(_host_of(m.name), lifecycle._ollama_root(m.base_url))

    def one(item):
        host, root = item
        data = get(root + "/api/ps")
        if data is None:
            return host, None
        resident = [r["name"] for r in lifecycle.parse_ollama_ps(data)]
        loaded = [m.name for m in roster.models.values() if _host_of(m.name) == host and m.backend == "ollama"
                  and any(manage._same(m.model, r) for r in resident)]
        return host, {"reachable": True, "busy": False, "loaded": loaded}
    if not roots:
        return {}
    with ThreadPoolExecutor(len(roots)) as ex:
        return {h: st for h, st in ex.map(one, roots.items()) if st is not None}


def route_options(roster, kind: str, n_items: int = 1, sensitive: bool = True, urgency: str | None = None,
                  hard: bool = False, context: str | None = None, source_path: str = "", privacy_class: str = "",
                  *, machines: dict | None = None, at: datetime | None = None, ledger_rows: list | None = None,
                  ledger_path: str | None = None, progress: list | None = None, record: bool = True, probe: bool = False, avg_chars: int = 0) -> dict:
    """Two or three ranked worker options, a pick, one plain line, a split plan for batches, and one ledger row."""
    _check_inputs(kind, n_items, sensitive, urgency, hard, context, source_path, privacy_class)
    roster = Roster.coerce(roster)
    if machines is None and probe:
        machines = probe_machines(roster)
    if isinstance(avg_chars, bool) or not isinstance(avg_chars, int) or not 0 <= avg_chars <= 10_000_000:
        raise BadInput(f"avg_chars must be a whole number of characters per item (0 = default), got {avg_chars!r}")
    state = _machines(machines)
    warnings: list = []
    if ledger_rows is None:
        if ledger_path is not None:
            from pathlib import Path
            if not Path(ledger_path).expanduser().is_file():
                raise BadInput(f"ledger_path {ledger_path!r} does not exist")
            ledger_rows = ledger.read(0.0, Path(ledger_path).expanduser())
        else:
            ledger_rows = ledger.read()
            if ledger.path() is None:
                warnings.append("no ledger configured: times come from the trial table and assumptions")
            elif not ledger_rows:
                warnings.append("the ledger is empty: times come from the trial table and assumptions")
    now = at or datetime.now()
    night = now.hour >= P.NIGHT_START_H or now.hour < P.NIGHT_END_H
    cls = effective_class(sensitive, privacy_class, source_path)

    lanes = []
    if kind in P.MINION_KINDS:
        lanes += _local_lanes(roster, kind, ledger_rows, state, night, warnings)
        lanes += _cloud_lanes(roster, kind, ledger_rows, cls, n_items, avg_chars or P.DEFAULT_ITEM_CHARS)
    lanes += _agent_lanes(kind, cls, hard, n_items, ledger_rows)
    for l in lanes:
        _estimate(l, n_items)
        if l["p50"] is None and not l["blocked"]:
            l["blocked"] = "no time estimate (unmeasured)"

    asked = urgency or (P.CONTEXTS[context] if context else None)
    ask_owner = None
    picks = {}
    plans = {}
    for u in P.URGENCIES:
        allowed = _allowed(lanes)
        plan_of = lambda p, u=u: _plan(allowed, p, n_items, u, night, hard)
        pick, why = _choose(u, kind, cls, hard, lanes, plan_of)
        picks[u] = (pick, why)
        plans[u] = plan_of(pick)
    if asked is None:
        ask_owner = "Urgency is unclear: ask the owner whether this is now, today or whenever."
        shown = "today"
    else:
        shown = asked
    pick, why = picks[shown]
    plan = plans[shown]

    allowed = _allowed(lanes)
    rest = [l for l in allowed if not pick or l["id"] != pick["id"]]
    key = ((lambda l: (not l["adequate"], l["wall50"])) if shown == "now" else
           (lambda l: (not l["adequate"], l["cents"], l["wall50"])))
    options = ([pick] if pick else []) + sorted(rest, key=key)
    options = options[:3]
    for c in [l for l in allowed if l["where"] == "cloud" and l not in options]:   # a trial-passing cloud lane is always shown
        options[-1:] = [c] if len(options) >= 3 and options[-1] is not pick else []
        if c not in options:
            options.append(c)
    options = options[:3]
    if cls == "restricted" and hard and pick is not None:
        warnings.append("hard step but restricted: only local workers are allowed, quality may fall short; ask the owner")
    if kind in P.AGENT_KINDS and pick is None:
        warnings.append("no allowed worker for this kind under this privacy class")
    if pick and pick["cents"] > P.COST_CAP_CENTS[shown]:
        warnings.append(f"over the {shown} cost cap of {P.COST_CAP_CENTS[shown]:g} cents: this pick costs up to "
                        f"{pick['cents']:g} cents; it is the fastest adequate worker, confirm before running it")
    if pick and plan and plan["purpose"] == "fan-out":
        warnings.append(f"a split is faster: about {_sec(plan['wall_seconds'])} for the whole batch")
    line = _line(pick, options[1:], shown, cls, warnings)
    if plan and plan["purpose"] == "fan-out":
        line += f" Split across {', '.join(p['lane'] for p in plan['lanes'])}: about {_sec(plan['wall_seconds'])}."
    if shown == "whenever" and not night and pick and pick["wall50"] > 600 and pick["where"] != "subagent":
        line += " Queue it for night (22:00 to 07:00)."

    advice = []
    for p in progress or []:
        lane = next((l for l in lanes if l["id"] == p.get("lane")), None)
        if lane is None or lane["p50"] is None:
            raise BadInput(f"progress names an unknown lane: {p.get('lane')!r}")
        done, el = p.get("done"), p.get("elapsed_s")
        if not isinstance(done, (int, float)) or not isinstance(el, (int, float)) or el <= 0 or done < 0:
            raise BadInput("progress entries need done >= 0 and elapsed_s > 0")
        if shown == "now" and done / el < 0.5 * lane["par"] / lane["p50"]:
            faster = _fastest([l for l in allowed if l["id"] != lane["id"]])
            if faster:
                advice.append(f"{lane['id']} lags (under half its expected rate): move its remaining pieces to {faster['id']}")

    offered = [l["id"] for l in options]
    row = ledger.row("decision", what=kind, sensitive=cls != "low", worker=pick["id"] if pick else None,
                     tried=offered or None, why=why, urgency=asked or "unknown", write=record)
    return {"decision_id": row["id"], "kind": kind, "n_items": n_items, "privacy_class": cls,
            "urgency": asked or "unknown", "ask_owner": ask_owner, "night": night,
            "pick": pick["id"] if pick else None, "line": line,
            "pick_by_urgency": {u: (picks[u][0]["id"] if picks[u][0] else None) for u in P.URGENCIES} if asked is None else None,
            "options": [_view(l) for l in options],
            "blocked": [{"lane": l["id"], "reason": l["blocked"]} for l in lanes if l["blocked"]],
            "split_plan": plan, "advice": advice, "warnings": list(dict.fromkeys(warnings)), "advice_only": True}

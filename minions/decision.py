"""System One decision models (for example TypeSafe's Jev): answer a typed question about a text with a
probability instead of generating text. Used for classify only, as a voter or as a confident first line."""
from __future__ import annotations

from . import backends, ratelimit, tokens
from .config import Config
from .errors import SchemaError


def ask_choice(cfg: Config, text: str, instructions: str, criteria: dict) -> tuple[str, float | None, dict]:
    """One pick-one question about a text. Returns (choice, confidence or None, probabilities).
    The choice is checked in code against the criteria keys."""
    labels = list(criteria)
    body = {"model": cfg.model, "state": text,
            "questions": {"label": {"type": "choice", "instructions": instructions, "criteria": criteria}}}
    raw = backends._post(cfg, f"{cfg.base_url}/systemone", body)
    u = raw.get("usage") if isinstance(raw, dict) else None
    u = u if isinstance(u, dict) else {}
    if u:
        ratelimit.add_usage(cfg, u.get("input_tokens"), u.get("output_tokens"))
    tokens.note(cfg, u.get("input_tokens"), u.get("output_tokens"))
    try:
        ans = raw["answers"]["label"]
        label = ans["choice"]
    except (KeyError, TypeError) as e:
        raise SchemaError(f"{cfg.name}: unexpected decision response: {str(raw)[:200]}", str(raw)) from e
    if label not in labels:
        raise SchemaError(f"{cfg.name}: decision model chose {label!r}, not one of the labels", str(label))
    conf = ans.get("confidence")
    probs = ans.get("probabilities") if isinstance(ans.get("probabilities"), dict) else {}
    return label, float(conf) if isinstance(conf, (int, float)) and 0 <= conf <= 1 else None, probs


class Decision(tuple):
    """(label, confidence) as before, so `label, conf = run(...)` keeps working, plus `.probabilities` (the model's
    distribution, `{}` if it gave none) and `.p_choice` (probability of the chosen label, or None if missing or
    not a number in 0..1). `confidence` says how concentrated the distribution is, not how likely the label is
    right; thresholds that mean "probably right" belong on `p_choice`."""
    probabilities: dict
    p_choice: float | None

    def __new__(cls, label, conf, probs):
        self = super().__new__(cls, (label, conf))
        self.probabilities = probs
        self.p_choice = p_of(label, probs)
        return self


def p_of(label: str, probs) -> float | None:
    """probabilities[label] if it is a real number in 0..1, else None (missing, malformed, out of range)."""
    p = probs.get(label) if isinstance(probs, dict) else None
    return float(p) if isinstance(p, (int, float)) and not isinstance(p, bool) and 0 <= p <= 1 else None


def run(cfg: Config, task: str, text: str, labels: list, descriptions: dict | None = None) -> Decision:
    """Classify: one pick-one question over the labels (with a one-line description each if given).
    Returns a Decision: unpacks as (label, confidence in 0..1 or None); also `.probabilities` and `.p_choice`."""
    criteria = {l: (descriptions or {}).get(l) or l for l in labels}
    label, conf, probs = ask_choice(cfg, text, task, criteria)
    return Decision(label, conf, probs)

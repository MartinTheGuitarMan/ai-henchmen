"""Analyse `eval.py --confidence --out FILE` output: fit a threshold on the dev split, judge it on test.

usage: jev_calibrate.py FILE [--model NAME] [--no-injection] [--md]
Rule (docs/jev-calibration.md): per metric (p_choice, confidence) take the LOWEST grid threshold whose dev
shortcut precision is >= 0.98, report its precision and coverage on test; then compare p_choice with
confidence at equal test coverage. Missing values count as not accepted."""
from __future__ import annotations

import argparse
import json

GRID = (0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.97, 0.98, 0.99, 0.995)
PRECISION, COVERAGE, MARGIN = 0.98, 0.20, 0.02


def stats(items: list, key: str, t: float) -> tuple[float, float, int]:
    """(coverage, precision or nan, accepted) when accepting items whose `key` value is >= t."""
    acc = [p for p in items if isinstance(p.get(key), (int, float)) and p[key] >= t]
    return (len(acc) / len(items) if items else 0.0, sum(p["correct"] for p in acc) / len(acc) if acc else float("nan"), len(acc))


def fit(dev: list, key: str) -> float | None:
    for t in GRID:
        _, prec, n = stats(dev, key, t)
        if n and prec >= PRECISION:
            return t
    return None


def matched_confidence(test: list, cov: float) -> tuple[float, float, float] | None:
    """The confidence threshold (any observed value) whose test coverage is closest to, and not below, `cov`."""
    vals = sorted({p["confidence"] for p in test if p.get("confidence") is not None}, reverse=True)
    best = None
    for t in vals:
        c, prec, _ = stats(test, "confidence", t)
        if c >= cov:
            best = (t, c, prec)
            break
    return best


def analyse(pairs: list, no_injection: bool = False) -> dict:
    if no_injection:
        pairs = [p for p in pairs if not str(p.get("tag", "")).startswith("injection")]
    dev = [p for p in pairs if p.get("split") == "dev"]
    test = [p for p in pairs if p.get("split") == "test"]
    out = {"n": len(pairs), "dev": len(dev), "test": len(test), "accuracy_test": sum(p["correct"] for p in test) / max(len(test), 1),
           "grid": {}, "fit": {}}
    for key in ("p_choice", "confidence"):
        out["grid"][key] = [{"t": t, "dev": stats(dev, key, t), "test": stats(test, key, t)} for t in GRID]
        t = fit(dev, key)
        out["fit"][key] = None if t is None else {"t": t, "test": stats(test, key, t), "dev": stats(dev, key, t)}
    f = out["fit"]["p_choice"]
    if f:
        cov, prec, _ = f["test"]
        m = matched_confidence(test, cov)
        out["compare"] = {"p_cov": cov, "p_prec": prec, "conf_t": m[0] if m else None, "conf_cov": m[1] if m else None,
                          "conf_prec": m[2] if m else None}
        out["crit1"] = bool(f["test"][2] and prec >= PRECISION and cov >= COVERAGE)
        out["crit2"] = bool(m is None or prec - m[2] >= MARGIN)
    else:
        out["crit1"] = out["crit2"] = False
    return out


def fmt(x: float) -> str:
    return "-" if x != x else f"{x:.3f}"


def render(name: str, label: str, r: dict) -> str:
    L = [f"#### {name}, {label} (dev {r['dev']}, test {r['test']}; test accuracy of the plain answer {r['accuracy_test']:.3f})", ""]
    for key in ("p_choice", "confidence"):
        L += [f"`{key}`", "", "| t | dev coverage | dev precision | test coverage | test precision |", "|---|---|---|---|---|"]
        for g in r["grid"][key]:
            L.append(f"| {g['t']} | {fmt(g['dev'][0])} | {fmt(g['dev'][1])} | {fmt(g['test'][0])} | {fmt(g['test'][1])} |")
        f = r["fit"][key]
        L += ["", "Fitted on dev (lowest t with dev precision >= 0.98): " +
              ("none exists" if f is None else f"t = {f['t']} -> test coverage {fmt(f['test'][0])}, test precision {fmt(f['test'][1])}"), ""]
    c = r.get("compare")
    if c:
        L.append(f"Equal coverage on test: p_choice {fmt(c['p_prec'])} at coverage {fmt(c['p_cov'])}; confidence "
                 + ("cannot reach that coverage" if c["conf_t"] is None else
                    f"{fmt(c['conf_prec'])} at coverage {fmt(c['conf_cov'])} (t = {c['conf_t']:.4f})"))
    L.append(f"Criterion 1 (precision >= 0.98 and coverage >= 20 % on test): **{'PASS' if r['crit1'] else 'FAIL'}**; "
             f"criterion 2 (p beats confidence by >= 2 points): **{'PASS' if r['crit1'] and r['crit2'] else 'FAIL'}**\n")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("file"), ap.add_argument("--model")
    a = ap.parse_args()
    data = json.load(open(a.file))
    for name, pairs in data.items():
        if a.model and name != a.model:
            continue
        for label, ni in (("all items", False), ("without injection items", True)):
            print(render(name, label, analyse(pairs, ni)))


if __name__ == "__main__":
    main()

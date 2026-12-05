#!/usr/bin/env python3
"""Partial rank correlations and percentile bands for the escalation hypercube.

Reads the Latin-hypercube samples that ``escalation/sim/lhs.py`` wrote to
``escalation/artifacts/sensitivity.json`` and writes
``ml/artifacts/sim_sensitivity.json``.  This half lives in ``ml/`` because it
needs numpy and scipy, which ``escalation/`` may not import.

For each scenario and output it reports:

* the partial rank correlation coefficient (PRCC) of every parameter that can
  affect the scenario, with a t-test p-value, ranked by magnitude.  PRCC is
  the correlation between the ranks of a parameter and of the output after
  the ranks of all other parameters have been regressed out, so it measures
  a monotone effect with the others held fixed;
* the 5th and 95th percentiles of the output over the hypercube, with the
  minimum and maximum.

No median or mean is reported on purpose: the hypercube is uniform over
ranges that are themselves illustrative, so its centre is not an estimate of
anything.  The ranking and the band are the result.

    python ml/scripts/sim_sensitivity.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
from scipy import stats

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "escalation" / "artifacts" / "sensitivity.json"
OUT = REPO / "ml" / "artifacts" / "sim_sensitivity.json"


def prcc(X: np.ndarray, y: np.ndarray) -> list[tuple[float, float]]:
    """(PRCC, two-sided p) for each column of X against y."""
    n, k = X.shape
    R = np.column_stack([stats.rankdata(c) for c in X.T])
    ry = stats.rankdata(y)
    out = []
    for j in range(k):
        Z = np.column_stack([np.ones(n), np.delete(R, j, axis=1)])
        a = R[:, j] - Z @ np.linalg.lstsq(Z, R[:, j], rcond=None)[0]
        b = ry - Z @ np.linalg.lstsq(Z, ry, rcond=None)[0]
        if a.std() == 0 or b.std() == 0:
            out.append((float("nan"), float("nan")))
            continue
        r = float(np.corrcoef(a, b)[0, 1])
        dof = n - 2 - (k - 1)
        t = r * np.sqrt(dof / max(1e-300, 1.0 - r * r))
        out.append((r, float(2.0 * stats.t.sf(abs(t), dof))))
    return out


def main() -> int:
    if not SRC.exists() or "lhs" not in json.loads(SRC.read_text()):
        print(f"{SRC} has no 'lhs' section; run `python -m escalation.sim.lhs` first", file=sys.stderr)
        return 1
    lhs = json.loads(SRC.read_text())["lhs"]
    samples = lhs["samples"]
    results = {}
    for scenario, params in lhs["scenario_parameters"].items():
        X = np.array([[s["x"][p] for p in params] for s in samples])
        outputs = list(samples[0]["y"][scenario])
        per_output = {}
        for name in outputs:
            y = np.array([s["y"][scenario][name] for s in samples], dtype=float)
            if not np.all(np.isfinite(y)):
                continue
            coefs = prcc(X, y)
            ranked = sorted(zip(params, coefs), key=lambda t: -abs(t[1][0]) if np.isfinite(t[1][0]) else 0.0)
            p5, p95 = np.percentile(y, [5, 95])
            per_output[name] = {
                "band_5_95": [float(p5), float(p95)],
                "min": float(y.min()),
                "max": float(y.max()),
                "prcc": {p: {"prcc": c, "p_value": pv} for p, (c, pv) in zip(params, coefs)},
                "ranking": [p for p, _ in ranked],
            }
        results[scenario] = {"parameters": params, "outputs": per_output}

    out = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "escalation/artifacts/sensitivity.json: lhs",
        "n_samples": len(samples),
        "episodes_per_sample": lhs["episodes_per_sample"],
        "method": "PRCC on ranks (other parameters' ranks regressed out), t-test with n - 2 - (k - 1) dof; "
                  "5-95% percentile band over the hypercube; no central value by design",
        "ranges": lhs["ranges"],
        "scenarios": results,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2) + "\n")

    for scenario in ("owner_incapacitated", "owner_asleep"):
        o = results.get(scenario, {}).get("outputs", {}).get("p_ack_within_300_given_detected")
        if o is None:
            continue
        print(f"{scenario}: P(ack<=300 s | detected) 5-95% band {o['band_5_95'][0]:.3f}-{o['band_5_95'][1]:.3f}")
        for p in o["ranking"]:
            print(f"    {p:26s} PRCC {o['prcc'][p]['prcc']:+.2f}")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

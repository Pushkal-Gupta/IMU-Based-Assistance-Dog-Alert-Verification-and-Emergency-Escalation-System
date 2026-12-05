#!/usr/bin/env python3
"""Global sensitivity: a Latin hypercube over every assumed response parameter.

The one-at-a-time analysis in ``run_sim.py`` moves one parameter from the
baseline and holds the others there, which hides interactions and says
nothing about how much of the plausible space gives a good outcome.  Here all
parameters move at once: a Latin hypercube (stratified on every axis) over a
documented range for each, every sample run through the real engine.

Each range carries a ``source``.  None of the human-response ranges comes
from a measurement or a published estimate for this population, so they are
labelled "illustrative" rather than given a citation they do not have; only
p_detect's range is measured (its cluster-bootstrap CI).  Samples are
uniform within each range.

This script writes the raw samples and outputs only; the partial rank
correlations and percentile bands are computed by
``ml/scripts/sim_sensitivity.py`` (numpy/scipy are not allowed here).  The
point of the analysis is the ranking and the band, not a central value: the
distribution over the hypercube is a statement about the chosen ranges, not
a probability of anything.

    python -m escalation.sim.lhs              # ~1-2 min
    python -m escalation.sim.lhs --samples 60 --episodes 500   # quick
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from escalation.sim.run_sim import detector_from_artifacts  # noqa: E402
from escalation.sim.scenario import SCENARIOS, Responder  # noqa: E402
from escalation.sim.sensitivity import analytic_p_ack_ever, conditional_ack  # noqa: E402
from escalation.sim.simulate import run_scenario  # noqa: E402

OUT = REPO / "escalation" / "artifacts" / "sensitivity.json"

ILLUSTRATIVE = "illustrative"

#: name -> (low, high, source, why).  p_detect's range is filled in at run
#: time from the measured confidence interval.
RANGES: dict[str, tuple[float, float, str, str]] = {
    "caregiver.p_responds": (0.40, 0.95, ILLUSTRATIVE,
                             "from a caregiver who is often unavailable to one who is almost always reachable"),
    "caregiver.median_s": (15.0, 180.0, ILLUSTRATIVE,
                           "phone in hand to a caregiver who notices the page minutes later"),
    "caregiver.sigma": (0.5, 1.2, ILLUSTRATIVE, "log-normal spread of human phone-response delays"),
    "emergency.p_responds": (0.80, 0.999, ILLUSTRATIVE,
                             "a monitoring centre that misses one page in five to one in a thousand"),
    "emergency.median_s": (15.0, 180.0, ILLUSTRATIVE, "answer time of a monitoring centre or dispatch line"),
    "emergency.sigma": (0.3, 1.0, ILLUSTRATIVE, "spread of a staffed service's answer time"),
    "p_page_lost": (0.0, 0.15, ILLUSTRATIVE, "SMS/push loss, phone off or out of coverage"),
    "owner_asleep.p_responds": (0.3, 0.9, ILLUSTRATIVE, "share of sleeping owners woken by one phone alert"),
    "owner_asleep.median_s": (20.0, 120.0, ILLUSTRATIVE, "time for a woken owner to answer"),
    "owner_asleep.sigma": (0.5, 1.2, ILLUSTRATIVE, "spread of a woken owner's response"),
}

#: Outputs per scenario, and the parameters that can affect each scenario (an
#: incapacitated owner never answers, so the owner's parameters are inert
#: there; they are sampled anyway and serve as a null control).
SCENARIO_PARAMETERS = {
    "owner_incapacitated": [
        "p_detect", "caregiver.p_responds", "caregiver.median_s", "caregiver.sigma",
        "emergency.p_responds", "emergency.median_s", "emergency.sigma", "p_page_lost",
    ],
    "owner_asleep": [
        "p_detect", "caregiver.p_responds", "caregiver.median_s", "caregiver.sigma",
        "emergency.p_responds", "emergency.median_s", "emergency.sigma", "p_page_lost",
        "owner_asleep.p_responds", "owner_asleep.median_s", "owner_asleep.sigma",
    ],
}


def latin_hypercube(n: int, d: int, rng: random.Random) -> list[list[float]]:
    """n points in [0, 1)^d, exactly one in each of the n strata of every axis."""
    columns = []
    for _ in range(d):
        strata = list(range(n))
        rng.shuffle(strata)
        columns.append([(s + rng.random()) / n for s in strata])
    return [[columns[j][i] for j in range(d)] for i in range(n)]


def scenario_for(name: str, x: dict[str, float], latencies: tuple[float, ...]):
    base = SCENARIOS[name]
    changes = dict(
        p_detect=x["p_detect"],
        latencies_s=latencies,
        caregiver=Responder(x["caregiver.p_responds"], x["caregiver.median_s"], x["caregiver.sigma"]),
        emergency=Responder(x["emergency.p_responds"], x["emergency.median_s"], x["emergency.sigma"]),
        p_page_lost=x["p_page_lost"],
    )
    if name == "owner_asleep":
        changes["owner"] = Responder(x["owner_asleep.p_responds"], x["owner_asleep.median_s"],
                                     x["owner_asleep.sigma"])
    return base.with_(**changes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=300, help="Latin-hypercube points")
    parser.add_argument("--episodes", type=int, default=2000, help="episodes per point and scenario")
    parser.add_argument("--seed", type=int, default=2025)
    args = parser.parse_args()
    logging.getLogger("escalation").setLevel(logging.CRITICAL)
    started = time.perf_counter()

    det = detector_from_artifacts()
    ci = det["p_detect_ci"]
    ranges = {
        "p_detect": (ci["low"], ci["high"], "measured: " + det["source"] + ".episode_sensitivity_ci_bootstrap",
                     "95% cluster-bootstrap interval of the deployed detector's episode sensitivity"),
        **RANGES,
    }
    names = list(ranges)
    unit = latin_hypercube(args.samples, len(names), random.Random(args.seed))

    samples = []
    for i, u in enumerate(unit):
        x = {k: ranges[k][0] + uj * (ranges[k][1] - ranges[k][0]) for k, uj in zip(names, u)}
        outputs = {}
        for scenario in SCENARIO_PARAMETERS:
            sc = scenario_for(scenario, x, det["latencies_s"])
            # The same seed at every point (common random numbers): differences
            # between points come from the parameters, not from sampling noise.
            r = conditional_ack(run_scenario(sc, args.episodes, args.seed), horizon_s=sc.horizon_s)
            outputs[scenario] = {
                "p_detected": r["p_detected"]["p"],
                **{f"p_ack_within_{c}_given_detected": v["p"]
                   for c, v in r["p_ack_within_given_detected"].items()},
                **{f"p_ack_within_{c}": v["p"] for c, v in r["p_ack_within"].items()},
            }
            if scenario == "owner_incapacitated":
                outputs[scenario]["analytic_p_ack_ever_given_detected"] = analytic_p_ack_ever(
                    sc.caregiver, sc.emergency, sc.p_page_lost)
        samples.append({"x": x, "y": outputs})
        if (i + 1) % 50 == 0:
            print(f"  {i + 1}/{args.samples} points, {time.perf_counter() - started:.0f} s")

    lhs = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "method": "Latin hypercube, uniform on each range, stdlib random; common random numbers across points",
        "n_samples": args.samples,
        "episodes_per_sample": args.episodes,
        "seed": args.seed,
        "endpoint": "a human acknowledges a page (not help arriving; travel and dispatch are not modelled)",
        "fixed": {"t1_s": 60.0, "t2_s": 120.0, "max_repeats": 0, "detect_icc": 0.0,
                  "n_latency_samples": len(det["latencies_s"])},
        "ranges": {k: {"low": v[0], "high": v[1], "source": v[2], "rationale": v[3]} for k, v in ranges.items()},
        "scenario_parameters": SCENARIO_PARAMETERS,
        "parameters": names,
        "samples": samples,
        "runtime_seconds": round(time.perf_counter() - started, 1),
    }
    existing = json.loads(OUT.read_text()) if OUT.exists() else {}
    existing["lhs"] = lhs
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(existing, indent=1) + "\n")
    print(f"wrote {OUT} ({args.samples} points) in {lhs['runtime_seconds']} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

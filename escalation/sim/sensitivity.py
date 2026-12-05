"""Sensitivity analyses of the simulated outcomes to the assumed parameters.

The incapacitated-owner result is close to a closed form: once the collar has
detected the alert, whether a human acknowledges within five minutes is set by
the caregiver and emergency-tier response parameters, which are assumptions.
Reporting it without varying those assumptions would restate them.  This
module varies them:

* :func:`oat_incapacitated` -- one at a time, with common random numbers,
  conditional on detection, with Monte-Carlo standard errors and the analytic
  ceiling next to each simulated value;
* :func:`requirement_grid` -- the false-alarm rate a detector must meet, over
  an assumption grid and a range of caregiver tolerances, instead of one point;
* :func:`repeat_correlation` -- the repeat-alert gain when repeats are not
  independent;
* :func:`second_order` -- the detector's own sampling uncertainty propagated
  through the ladder.

The global (Latin-hypercube) analysis is in :mod:`escalation.sim.lhs`.

The event counted everywhere is *a human acknowledging a page*.  It is not
help arriving: travel and dispatch times are not modelled.

Stdlib only, like the rest of ``escalation/``.
"""

from __future__ import annotations

import itertools
import math
import random
from typing import Iterable

from .scenario import CAREGIVER, EMERGENCY, OWNER_ASLEEP, OWNER_AWAKE, Responder, Scenario
from .simulate import EpisodeResult, _quantile, false_alarm_burden, run_scenario

#: 3, 5 and 11 min, measured from the dog's alert.
CONDITIONAL_CHECKPOINTS_S = (180, 300, 660)


# --------------------------------------------------------------------------- #
# outcome helpers
# --------------------------------------------------------------------------- #
def _share(k: int, n: int) -> dict:
    """A proportion with its binomial Monte-Carlo standard error."""
    if n == 0:
        return {"p": None, "se": None}
    p = k / n
    return {"p": p, "se": math.sqrt(p * (1.0 - p) / n)}


def conditional_ack(results: list[EpisodeResult], checkpoints: Iterable[int] = CONDITIONAL_CHECKPOINTS_S,
                    horizon_s: float | None = None) -> dict:
    """P(acknowledged <= t | detected) and the unconditional P(acknowledged <= t)."""
    n = len(results)
    detected = [r for r in results if r.detected]
    acked = [r.first_ack_s for r in detected if r.first_ack_s is not None]
    out = {
        "n": n,
        "n_detected": len(detected),
        "p_detected": _share(len(detected), n),
        "p_ack_within_given_detected": {str(c): _share(sum(1 for a in acked if a <= c), len(detected))
                                        for c in checkpoints},
        "p_ack_within": {str(c): _share(sum(1 for a in acked if a <= c), n) for c in checkpoints},
    }
    if horizon_s is not None:
        out["p_ack_by_horizon_given_detected"] = _share(len(acked), len(detected))
    return out


def analytic_p_ack_ever(caregiver: Responder, emergency: Responder, p_page_lost: float) -> float:
    """1 - (1 - p_c(1 - l))(1 - p_e(1 - l)), for an owner who cannot respond.

    The caregiver is always paged at T1, and the emergency tier is paged at
    T1 + T2 whenever the caregiver has not answered by then -- in particular
    whenever the caregiver never answers -- so the probability that *someone*
    eventually acknowledges is exactly this.  It has no time limit, so it is
    a ceiling on every P(acknowledged <= t | detected); the simulated value at
    the horizon falls short of it only by response delays beyond the horizon.
    """
    keep = 1.0 - p_page_lost
    return 1.0 - (1.0 - caregiver.p_responds * keep) * (1.0 - emergency.p_responds * keep)


# --------------------------------------------------------------------------- #
# one-at-a-time, incapacitated owner
# --------------------------------------------------------------------------- #
def _resp(base: Responder, **changes) -> Responder:
    return Responder(changes.get("p_responds", base.p_responds), changes.get("median_s", base.median_s),
                     changes.get("sigma", base.sigma))


def oat_arms(p_detect_ci: tuple[float, float] | None) -> dict[str, list[tuple[float, dict]]]:
    """Parameter -> [(shown value, Scenario changes)].  Baseline values included."""
    arms: dict[str, list[tuple[float, dict]]] = {
        "emergency.p_responds": [(v, {"emergency": _resp(EMERGENCY, p_responds=v)}) for v in (0.90, 0.95, 0.99)],
        "emergency.median_s": [(v, {"emergency": _resp(EMERGENCY, median_s=v)}) for v in (30.0, 60.0, 90.0, 120.0)],
        "emergency.sigma": [(v, {"emergency": _resp(EMERGENCY, sigma=v)}) for v in (0.5, 1.0)],
        "caregiver.p_responds": [(v, {"caregiver": _resp(CAREGIVER, p_responds=v)}) for v in (0.5, 0.65, 0.8, 0.95)],
        "caregiver.median_s": [(v, {"caregiver": _resp(CAREGIVER, median_s=v)}) for v in (20.0, 45.0, 90.0, 180.0)],
        "caregiver.sigma": [(v, {"caregiver": _resp(CAREGIVER, sigma=v)}) for v in (0.5, 0.8, 1.2)],
        "p_page_lost": [(v, {"p_page_lost": v}) for v in (0.0, 0.02, 0.05, 0.10)],
    }
    if p_detect_ci is not None:
        arms["p_detect"] = [(v, {"p_detect": v}) for v in p_detect_ci]
    return arms


def oat_incapacitated(base: Scenario, n: int, seed: int, p_detect_ci: tuple[float, float] | None) -> dict:
    """One-at-a-time sensitivity of the incapacitated-owner outcome.

    Every arm uses the same seed (common random numbers), so differences
    between arms are not inflated by independent sampling noise.  The
    standard errors given are each arm's own binomial Monte-Carlo SE.
    """
    def run(sc: Scenario) -> dict:
        row = conditional_ack(run_scenario(sc, n, seed), horizon_s=sc.horizon_s)
        row["analytic_p_ack_ever_given_detected"] = analytic_p_ack_ever(sc.caregiver, sc.emergency, sc.p_page_lost)
        return row

    baseline = run(base)
    rows = []
    for parameter, options in oat_arms(p_detect_ci).items():
        arms = []
        for value, changes in options:
            arms.append({"value": value, **run(base.with_(**changes))})
        p300 = [a["p_ack_within_given_detected"]["300"]["p"] for a in arms]
        rows.append({"parameter": parameter, "arms": arms,
                     "p_ack_within_300_given_detected_range": [min(p300), max(p300)]})
    return {
        "scenario": base.name,
        "n_per_arm": n,
        "seed": seed,
        "common_random_numbers": True,
        "endpoint": "a human acknowledges a page (not help arriving; travel and dispatch are not modelled)",
        "baseline": {
            "caregiver": vars(base.caregiver),
            "emergency": vars(base.emergency),
            "p_page_lost": base.p_page_lost,
            "p_detect": base.p_detect,
            **baseline,
        },
        "parameters": rows,
    }


# --------------------------------------------------------------------------- #
# false-alarm requirement over an assumption grid
# --------------------------------------------------------------------------- #
#: Caregiver pages caused by false alarms that a household tolerates, per day.
TOLERANCES_PER_DAY = {"1_per_week": 1.0 / 7.0, "2_per_week": 2.0 / 7.0, "0.5_per_day": 0.5, "1_per_day": 1.0}

#: Owner-response assumptions to vary (all illustrative; the shipped values
#: OWNER_AWAKE / OWNER_ASLEEP sit in the middle of each list).
REQUIREMENT_GRID = {
    "owner_asleep.p_responds": (0.3, 0.6, 0.9),
    "owner_asleep.median_s": (20.0, 40.0, 90.0),
    "owner_awake.p_responds": (0.8, 0.95, 0.99),
    "owner_awake.median_s": (10.0, 15.0, 30.0),
    "hours_awake_asleep": ((16.0, 8.0), (14.0, 10.0), (12.0, 12.0)),
}


def required_far(tolerance_per_day: float, t1_s: float = 60.0, t2_s: float = 120.0, **burden_kwargs) -> dict:
    """The false-alarm rate (per hour) at which caregiver pages meet the tolerance.

    Caregiver pages/day = 24 * lambda * P(owner has not dismissed by T1), so
    the requirement is tolerance / (24 * P(reaches caregiver)).  Every false
    alarm pages the owner first; at night that is an alarm that can wake a
    person with epilepsy, so owner alarms per night are reported beside it.
    """
    b = false_alarm_burden(1.0, t1_s, t2_s, **burden_kwargs)
    hours = burden_kwargs.get("hours_awake", 16.0) + burden_kwargs.get("hours_asleep", 8.0)
    lam = tolerance_per_day / (hours * b["p_reaches_caregiver"])
    return {
        "p_reaches_caregiver": b["p_reaches_caregiver"],
        "max_far_per_hour": lam,
        "owner_alarms_per_night_at_requirement": lam * burden_kwargs.get("hours_asleep", 8.0),
    }


def requirement_grid(measured_far_per_hour: float, t1_s: float = 60.0, t2_s: float = 120.0) -> dict:
    """Required FA/h over REQUIREMENT_GRID x TOLERANCES_PER_DAY: min, max and every cell."""
    g = REQUIREMENT_GRID
    cells = []
    for pa, ma, pw, mw, (ha, hs) in itertools.product(
        g["owner_asleep.p_responds"], g["owner_asleep.median_s"], g["owner_awake.p_responds"],
        g["owner_awake.median_s"], g["hours_awake_asleep"],
    ):
        for tol_name, tol in TOLERANCES_PER_DAY.items():
            r = required_far(
                tol, t1_s, t2_s,
                owner_asleep=Responder(pa, ma, OWNER_ASLEEP.sigma),
                owner_awake=Responder(pw, mw, OWNER_AWAKE.sigma),
                hours_awake=ha, hours_asleep=hs,
            )
            cells.append({
                "owner_asleep_p": pa, "owner_asleep_median_s": ma,
                "owner_awake_p": pw, "owner_awake_median_s": mw,
                "hours_awake": ha, "hours_asleep": hs,
                "tolerance": tol_name, "caregiver_pages_per_day": tol,
                **r,
                "required_reduction_factor": measured_far_per_hour / r["max_far_per_hour"],
            })

    def envelope(rows: list[dict]) -> dict:
        lam = [c["max_far_per_hour"] for c in rows]
        night = [c["owner_alarms_per_night_at_requirement"] for c in rows]
        return {
            "n_cells": len(rows),
            "max_far_per_hour": {"min": min(lam), "max": max(lam)},
            "required_reduction_factor": {"min": measured_far_per_hour / max(lam),
                                          "max": measured_far_per_hour / min(lam)},
            "owner_alarms_per_night_at_requirement": {"min": min(night), "max": max(night)},
        }

    shipped = {name: required_far(tol, t1_s, t2_s) for name, tol in TOLERANCES_PER_DAY.items()}
    hours_asleep = {hs for _, hs in g["hours_awake_asleep"]}
    return {
        "t1_s": t1_s,
        "t2_s": t2_s,
        "assumption_grid": {k: [list(v) if isinstance(v, tuple) else v for v in vals] for k, vals in g.items()},
        "tolerances_per_day": TOLERANCES_PER_DAY,
        "source": "illustrative assumption grid; tolerances span one caregiver page per week to one per day",
        "measured_far_per_hour": measured_far_per_hour,
        "owner_alarms_per_night_at_measured_far": {
            str(hs): measured_far_per_hour * hs for hs in sorted(hours_asleep)
        },
        "at_shipped_assumptions": shipped,
        "overall": envelope(cells),
        "by_tolerance": {name: envelope([c for c in cells if c["tolerance"] == name])
                         for name in TOLERANCES_PER_DAY},
        "grid": cells,
    }


# --------------------------------------------------------------------------- #
# correlated repeats
# --------------------------------------------------------------------------- #
def analytic_repeat_detection(p_detect: float, icc: float, attempts: int) -> float:
    """E[1 - (1 - p)^k] for p ~ Beta(mean p_detect, ICC); 1 - (1 - p)^k at ICC 0.

    E[(1 - p)^k] = prod_{j<k} (b + j) / (a + b + j) for Beta(a, b).
    """
    if icc <= 0:
        return 1.0 - (1.0 - p_detect) ** attempts
    if icc >= 1:
        return p_detect
    s = (1.0 - icc) / icc
    a, b = p_detect * s, (1.0 - p_detect) * s
    miss = 1.0
    for j in range(attempts):
        miss *= (b + j) / (a + b + j)
    return 1.0 - miss


def repeat_correlation(base: Scenario, n: int, seed: int, max_repeats: int = 3,
                       iccs: Iterable[float] = (0.0, 0.25, 0.5)) -> dict:
    """The dog-repeats gain at several intra-class correlations of detection."""
    rows = []
    for icc in iccs:
        sc = base.with_(max_repeats=max_repeats, detect_icc=icc)
        out = conditional_ack(run_scenario(sc, n, seed))
        rows.append({
            "icc": icc,
            "p_detected": out["p_detected"],
            "p_detected_analytic": analytic_repeat_detection(base.p_detect, icc, max_repeats + 1),
            "gain_over_single_attempt": out["p_detected"]["p"] - base.p_detect,
            "p_ack_within": out["p_ack_within"],
        })
    return {"scenario": base.name, "max_repeats": max_repeats, "p_detect_single": base.p_detect,
            "n": n, "seed": seed, "rows": rows}


# --------------------------------------------------------------------------- #
# second-order Monte Carlo over the detector's bootstrap draws
# --------------------------------------------------------------------------- #
def second_order(base: Scenario, draws: dict[str, list[float]], n_outer: int, n_inner: int, seed: int) -> dict:
    """Propagate each detector's bootstrap draws of p_detect through the ladder.

    Outer loop: up to ``n_outer`` bootstrap draws of p_detect (a deterministic
    subsample when there are more).  Inner loop: ``n_inner`` episodes, with the
    same seed for every outer draw so that the spread reflects p_detect rather
    than inner sampling noise.  The interval still contains some inner noise
    (binomial SE about 0.01 at n_inner = 2,000), so it is slightly wide.
    """
    out = {}
    pick = random.Random(seed)
    for name, values in sorted(draws.items()):
        values = [float(v) for v in values if v is not None and math.isfinite(float(v))]
        if not values:
            out[name] = {"skipped": "no finite draws"}
            continue
        if len(values) > n_outer:
            values = pick.sample(values, n_outer)
        p300 = []
        for p in values:
            res = run_scenario(base.with_(p_detect=min(max(p, 0.0), 1.0)), n_inner, seed)
            p300.append(sum(1 for r in res if r.first_ack_s is not None and r.first_ack_s <= 300) / n_inner)
        out[name] = {
            "n_outer": len(values),
            "n_inner": n_inner,
            "p_detect_interval_95": [_quantile(values, 0.025), _quantile(values, 0.975)],
            "p_ack_within_300": {
                "mean": sum(p300) / len(p300),
                "interval_95": [_quantile(p300, 0.025), _quantile(p300, 0.975)],
            },
        }
    return {"scenario": base.name, "endpoint": "unconditional P(acknowledged <= 300 s)", "detectors": out}

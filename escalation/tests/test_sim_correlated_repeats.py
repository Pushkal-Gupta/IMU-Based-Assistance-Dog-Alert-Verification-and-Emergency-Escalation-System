"""Correlated repeats: a dog that is missed once tends to be missed again."""

from __future__ import annotations

import logging
import random

import pytest

from escalation.sim import SCENARIOS, run_scenario
from escalation.sim.sensitivity import analytic_repeat_detection
from escalation.sim.simulate import episode_p_detect

logging.getLogger("escalation").setLevel(logging.CRITICAL)

P = 0.64


def _p_detected(icc: float, repeats: int, n: int = 3000, seed: int = 4) -> float:
    sc = SCENARIOS["owner_awake"].with_(p_detect=P, latencies_s=(4.0,), max_repeats=repeats, detect_icc=icc)
    results = run_scenario(sc, n, seed)
    return sum(r.detected for r in results) / n


def test_correlated_repeats_never_exceed_independent_gain():
    # Independent repeats are the optimistic case; with any positive ICC the
    # chance that at least one of four performances is caught must be lower,
    # and must fall as the correlation grows.
    independent = 1.0 - (1.0 - P) ** 4
    previous = independent
    for icc in (0.1, 0.25, 0.5, 0.9):
        analytic = analytic_repeat_detection(P, icc, 4)
        assert analytic < previous
        previous = analytic
        assert _p_detected(icc, 3) <= independent + 0.01
        assert _p_detected(icc, 3) == pytest.approx(analytic, abs=0.03)
    assert _p_detected(0.5, 3) < independent - 0.08


def test_correlation_leaves_a_single_attempt_detection_rate_unchanged():
    # The Beta draw preserves the mean, so only the repeat gain may move.
    for icc in (0.25, 0.5):
        assert _p_detected(icc, 0) == pytest.approx(P, abs=0.03)


def test_zero_icc_draws_no_extra_random_number():
    # Published scenarios use detect_icc = 0; the feature must not consume a
    # random number for them, or every published figure would shift.  With
    # one attempt, detection must be decided by the stream's very first draw.
    for seed in range(40):
        u = random.Random(seed).random()
        sc = SCENARIOS["owner_awake"].with_(p_detect=P, latencies_s=(4.0,), detect_icc=0.0)
        assert run_scenario(sc, 1, seed)[0].detected == (u < P)
    assert episode_p_detect(P, 0.0, random.Random(1)) == P

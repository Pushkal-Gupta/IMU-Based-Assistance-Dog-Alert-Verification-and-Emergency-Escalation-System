"""Helpers of ml/scripts/run_end_to_end.py, each named after the failure it prevents."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from run_end_to_end import (  # noqa: E402
    ack_within,
    describe,
    episode_seed,
    episode_timing,
    simulate_after_detection,
    spin_phase,
    time_to_net_turn,
)

from canine_alert.streaming import Stream, score_alerts  # noqa: E402
from escalation.sim import SCENARIOS  # noqa: E402

FS = 51.2
WINDOW = 2.6


def _stream(spins, seconds=200.0):
    n = int(seconds * FS)
    labels = np.zeros(n, dtype=bool)
    for a, b in spins:
        labels[int(round(a * FS)):int(round(b * FS))] = True
    return Stream("s", "g", "sess", "dev", FS, np.zeros((n, 6)), labels)


def test_latency_disagreeing_with_the_scorer_is_caught():
    # Two spins merged into one episode, a second episode, a false alarm and a
    # duplicate: the latencies must be exactly those score_alerts counts.
    st = _stream([(10.0, 12.5), (18.0, 20.0), (120.0, 122.0)])
    spins = st.spins_s()
    alerts = [5.0, 13.1, 19.0, 123.5]
    mine = [r["latency_s"] for r in episode_timing(spins, alerts, WINDOW) if r["latency_s"] is not None]
    assert mine == pytest.approx(score_alerts(st, alerts, WINDOW).latencies_s)


def test_alert_before_onset_is_not_a_negative_latency():
    recs = episode_timing([(10.0, 12.0)], [9.5], WINDOW)
    assert recs[0]["alert_s"] is None and recs[0]["latency_s"] is None


def test_alert_after_the_span_does_not_count_as_a_slow_detection():
    recs = episode_timing([(10.0, 12.0)], [12.0 + WINDOW + 0.1], WINDOW)
    assert recs[0]["latency_s"] is None


def test_alert_during_first_spin_is_not_attributed_to_the_double_spin():
    members = [(10.0, 12.5), (18.0, 20.0)]
    assert spin_phase(members, 11.0, WINDOW) == "spin1"
    assert spin_phase(members, 13.0, WINDOW) == "spin1_window"
    assert spin_phase(members, 16.0, WINDOW) == "gap"
    assert spin_phase(members, 19.0, WINDOW) == "spin2"
    rec = episode_timing(members, [11.0], WINDOW)[0]
    assert rec["after_first_spin_end_s"] < 0 and rec["n_spins"] == 2


def test_time_to_one_revolution_is_measured_from_onset_not_stream_start():
    rate = np.zeros(int(30 * FS))
    rate[int(10 * FS):int(14 * FS)] = 180.0            # 360 deg takes 2 s
    t = time_to_net_turn(rate, FS, 10.0, 360.0, 10.0)
    assert t == pytest.approx(2.0, abs=1.5 / FS)
    assert time_to_net_turn(rate, FS, 10.0, 1000.0, 10.0) is None


def test_turning_back_does_not_count_as_net_turn():
    rate = np.zeros(int(10 * FS))
    rate[:int(1 * FS)] = 300.0
    rate[int(1 * FS):int(2 * FS)] = -300.0
    assert time_to_net_turn(rate, FS, 0.0, 360.0, 10.0) is None


def test_missed_episodes_are_not_dropped_from_the_unconditional_rate():
    per_episode = [[10.0, 50.0], [200.0, None], None, None]   # two detected, two missed
    out = ack_within(per_episode, checkpoints=(60, 300))
    assert out["p_ack_within_given_detected"]["60"] == pytest.approx((1.0 + 0.0) / 2)
    assert out["p_ack_within_unconditional"]["60"] == pytest.approx(1.0 / 4)
    assert out["p_ack_within_given_detected"]["300"] == pytest.approx((1.0 + 0.5) / 2)
    assert out["p_ack_within_unconditional"]["300"] == pytest.approx(1.5 / 4)


def test_never_acknowledged_replicates_are_not_ignored():
    out = ack_within([[None, None, 5.0, None]], checkpoints=(60,))
    assert out["p_ack_within_given_detected"]["60"] == pytest.approx(0.25)


def test_describe_ignores_missing_latencies_instead_of_crashing():
    d = describe([1.0, None, float("nan"), 3.0])
    assert d["n"] == 2 and d["median"] == pytest.approx(2.0)
    assert describe([]) == {"n": 0}


def test_ack_time_is_counted_from_spin_onset_not_from_the_alert():
    # Incapacitated owner: nobody can answer before the caregiver is paged at
    # T1 after the alert, so the earliest ack is later than latency + T1.
    sc = SCENARIOS["owner_incapacitated"]
    acks = [a for a in simulate_after_detection(sc, 30.0, 200, seed=1) if a is not None]
    assert acks and min(acks) >= 30.0 + sc.t1_s


def test_detectors_are_compared_on_the_same_simulated_humans():
    a = simulate_after_detection(SCENARIOS["owner_awake"], 2.0, 50, episode_seed("x", 0, "owner_awake"))
    b = simulate_after_detection(SCENARIOS["owner_awake"], 4.0, 50, episode_seed("x", 0, "owner_awake"))
    diffs = [y - x for x, y in zip(a, b) if x is not None and y is not None]
    assert diffs and all(d == pytest.approx(2.0) for d in diffs)

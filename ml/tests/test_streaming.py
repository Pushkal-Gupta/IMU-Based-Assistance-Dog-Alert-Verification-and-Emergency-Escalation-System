"""Continuous-stream scoring: any-overlap matching, exposure and episodes."""

from __future__ import annotations

import numpy as np
import pytest

from canine_alert.streaming import (
    GatePolicy,
    Stream,
    alert_times,
    merge_episodes,
    score_alerts,
    summarise_outcomes,
)

FS = 10.0


def _stream(duration_s=100.0, spins=((20.0, 22.0), (60.0, 62.0))):
    n = int(duration_s * FS)
    labels = np.zeros(n, dtype=np.int8)
    for on, off in spins:
        labels[int(on * FS) : int(off * FS)] = 1
    return Stream("s", "g", "sess", "dev", FS, np.zeros((n, 6)), labels)


def test_alert_inside_the_overlap_span_is_a_detection_not_a_false_alarm():
    stream = _stream()
    # spin 20-22 s, window 2.6 s: legitimate span is [20, 24.6]
    out = score_alerts(stream, [24.0], window_s=2.6, episode_gap_s=0.0)
    assert out.spins_detected == 1 and out.false_alarms == 0


def test_alert_before_onset_or_after_the_span_is_a_false_alarm():
    stream = _stream()
    out = score_alerts(stream, [19.5, 25.0], window_s=2.6, episode_gap_s=0.0)
    assert out.spins_detected == 0 and out.false_alarms == 2


def test_tolerance_extends_the_span_and_shrinks_exposure():
    stream = _stream()
    strict = score_alerts(stream, [27.0], window_s=2.6, episode_gap_s=0.0)
    lenient = score_alerts(stream, [27.0], window_s=2.6, episode_gap_s=0.0, tolerance_after_s=5.0)
    assert strict.false_alarms == 1 and lenient.false_alarms == 0
    assert lenient.exposure_s == pytest.approx(strict.exposure_s - 2 * 5.0)


def test_exposure_excludes_each_target_span_once():
    stream = _stream()
    out = score_alerts(stream, [], window_s=2.6, episode_gap_s=0.0)
    assert out.exposure_s == pytest.approx(100.0 - 2 * 4.6)


def test_spins_closer_than_the_gap_merge_into_one_episode():
    assert merge_episodes([(20, 22), (60, 62)], gap_s=60.0) == [(20, 62, 2)]
    assert merge_episodes([(20, 22), (60, 62)], gap_s=10.0) == [(20, 22, 1), (60, 62, 1)]


def test_episode_latency_is_measured_from_the_first_spin_onset():
    stream = _stream()
    out = score_alerts(stream, [21.5, 61.0], window_s=2.6, episode_gap_s=60.0)
    assert out.n_episodes == 1 and out.episodes_detected == 1
    assert out.latencies_s == [pytest.approx(1.5)]


def test_refractory_period_suppresses_repeat_alerts():
    probs = np.ones(20)
    ends = 2.6 + np.arange(20) * 1.3
    assert len(alert_times(probs, ends, GatePolicy(0.5, 1, 1, 0.0))) == 20
    assert len(alert_times(probs, ends, GatePolicy(0.5, 1, 1, 60.0))) == 1


def test_summary_normalises_false_alarms_by_exposure():
    stream = _stream(duration_s=3600.0, spins=())
    out = score_alerts(stream, [100.0, 200.0, 300.0], window_s=2.6, episode_gap_s=60.0)
    s = summarise_outcomes([out])
    assert s["false_alarms_per_hour"] == pytest.approx(3.0)


def test_alert_between_spins_of_one_episode_is_not_both_false_alarm_and_detection():
    # spins 20-22 s and 60-62 s merge into one episode spanning [20, 64.6];
    # an alert at 40 s is inside it, so it is a detection, never a false alarm.
    stream = _stream()
    out = score_alerts(stream, [40.0], window_s=2.6, episode_gap_s=60.0)
    assert out.episodes_detected == 1
    assert out.false_alarms == 0


def test_exposure_excludes_interspin_gap():
    # The gap between two spins of one episode is not time in which an alert
    # could only be false, so it must not count as false-alarm exposure.
    stream = _stream()
    out = score_alerts(stream, [], window_s=2.6, episode_gap_s=60.0)
    assert out.exposure_s == pytest.approx(100.0 - (64.6 - 20.0))


def test_second_alert_in_an_episode_is_a_duplicate_not_a_false_alarm():
    stream = _stream()
    out = score_alerts(stream, [21.0, 61.0], window_s=2.6, episode_gap_s=60.0)
    assert (out.episodes_detected, out.duplicate_alerts, out.false_alarms) == (1, 1, 0)


def test_pre_onset_tolerance_moves_early_alert_to_detection():
    stream = _stream()
    strict = score_alerts(stream, [19.0], window_s=2.6, episode_gap_s=0.0)
    lenient = score_alerts(stream, [19.0], window_s=2.6, episode_gap_s=0.0, tolerance_before_s=2.0)
    assert strict.false_alarms == 1 and strict.spins_detected == 0
    assert lenient.false_alarms == 0 and lenient.spins_detected == 1


def test_false_alarm_offset_is_signed_distance_to_nearest_span():
    stream = _stream()
    out = score_alerts(stream, [18.0, 30.0], window_s=2.6, episode_gap_s=0.0)
    assert out.false_alarm_offsets_s == [pytest.approx(-2.0), pytest.approx(30.0 - 24.6)]

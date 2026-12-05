"""Turn-angle detector: rotation invariance, causality and the physics."""

from __future__ import annotations

import numpy as np
import pytest

from canine_alert.robustness import random_rotations
from canine_alert.turn_angle import (
    TurnAngleDetector,
    gravity_direction,
    tilt_deg,
    trailing_turn,
    unmasked_exposure_s,
    vector_turn,
    vertical_rate,
)

FS = 51.2


def _spinning_stream(seconds=12.0, turns=2.0, spin_from=4.0, spin_for=2.5, seed=0):
    """Upright sensor (gravity on +z), spinning ``turns`` times about it."""
    rng = np.random.default_rng(seed)
    n = int(seconds * FS)
    t = np.arange(n) / FS
    sig = np.zeros((n, 6))
    sig[:, 2] = 9.81
    sig[:, 0:3] += rng.normal(0, 0.3, (n, 3))
    sig[:, 3:6] += rng.normal(0, 2.0, (n, 3))
    on = (t >= spin_from) & (t < spin_from + spin_for)
    sig[on, 5] += -360.0 * turns / spin_for       # clockwise seen from above
    return sig


def test_turn_angle_invariant_to_sensor_rotation():
    sig = _spinning_stream()
    ends = np.arange(2.6, 12.0, 1.3)
    base = trailing_turn(vertical_rate(sig, FS), FS, ends, 3.0)
    for R in random_rotations(5, np.random.default_rng(1)):
        rot = sig.copy()
        rot[:, 0:3] = sig[:, 0:3] @ R.T
        rot[:, 3:6] = sig[:, 3:6] @ R.T
        assert np.allclose(trailing_turn(vertical_rate(rot, FS), FS, ends, 3.0), base, atol=1e-9)


def test_gravity_estimate_is_causal():
    sig = _spinning_stream()
    g = gravity_direction(sig[:, 0:3], FS)
    perturbed = sig.copy()
    perturbed[300:, 0:3] += 50.0
    g2 = gravity_direction(perturbed[:, 0:3], FS)
    assert np.array_equal(g[:300], g2[:300])


def test_two_synthetic_revolutions_integrate_to_720_degrees():
    sig = _spinning_stream(turns=2.0)
    psi = trailing_turn(vertical_rate(sig, FS), FS, np.array([7.5]), 4.0)
    assert psi[0] == pytest.approx(-720.0, abs=15.0)


def test_shaking_back_and_forth_does_not_integrate_to_a_turn():
    n = int(10 * FS)
    t = np.arange(n) / FS
    sig = np.zeros((n, 6))
    sig[:, 2] = 9.81
    sig[:, 5] = 600.0 * np.sin(2 * np.pi * 4.0 * t)   # vigorous 4 Hz head shake
    psi = trailing_turn(vertical_rate(sig, FS), FS, np.arange(3.0, 10.0, 1.3), 3.0)
    assert np.max(np.abs(psi)) < 90.0


def test_detector_fires_once_per_spin_with_refractory():
    sig = _spinning_stream()
    ends = np.arange(2.6, 12.0, 1.3)
    psi = {3.0: trailing_turn(vertical_rate(sig, FS), FS, ends, 3.0)}
    alerts = TurnAngleDetector(3.0, 360.0).alerts(psi, ends, refractory_s=60.0)
    assert len(alerts) == 1 and 4.0 <= alerts[0] <= 4.0 + 2.5 + 2.6


def test_signed_variant_ignores_the_other_direction():
    sig = _spinning_stream()
    sig[:, 3:6] *= -1.0                                 # counter-clockwise
    ends = np.arange(2.6, 12.0, 1.3)
    psi = {3.0: trailing_turn(vertical_rate(sig, FS), FS, ends, 3.0)}
    assert TurnAngleDetector(3.0, 360.0, signed=True).alerts(psi, ends) == []
    assert len(TurnAngleDetector(3.0, 360.0).alerts(psi, ends)) == 1


# --------------------------------------------------------------------------- #
# helpers for the post-hoc revision analyses
# --------------------------------------------------------------------------- #
def test_vector_turn_cancels_a_back_and_forth_shake():
    n = int(10 * FS)
    t = np.arange(n) / FS
    gyro = np.zeros((n, 3))
    gyro[:, 0] = 600.0 * np.sin(2 * np.pi * 4.0 * t)
    gyro[:, 2] = 400.0 * np.sin(2 * np.pi * 3.0 * t)
    ends = np.arange(3.0, 10.0, 1.3)
    assert np.max(vector_turn(gyro, FS, ends, 3.0)) < 90.0
    # ...whereas a per-sample norm (total rotation) would not cancel.
    assert np.min(trailing_turn(np.linalg.norm(gyro, axis=1), FS, ends, 3.0)) > 1000.0


def test_vector_turn_matches_net_vertical_turn_for_an_upright_spin():
    sig = _spinning_stream(turns=2.0)
    ends = np.array([7.5])
    net = abs(trailing_turn(vertical_rate(sig, FS), FS, ends, 4.0)[0])
    assert vector_turn(sig[:, 3:6], FS, ends, 4.0)[0] == pytest.approx(net, rel=0.05)


def test_vector_turn_invariant_to_sensor_rotation():
    sig = _spinning_stream()
    ends = np.arange(2.6, 12.0, 1.3)
    base = vector_turn(sig[:, 3:6], FS, ends, 3.0)
    for R in random_rotations(3, np.random.default_rng(2)):
        assert np.allclose(vector_turn(sig[:, 3:6] @ R.T, FS, ends, 3.0), base, atol=1e-9)


def test_unmasked_exposure_does_not_subtract_overlapping_masks_twice():
    # 100 s stream, one span [40, 50]; alerts at 10 and 20 with R = 30 mask
    # [10, 50] as one union, which overlaps the span: 100 - 40 = 60 s left.
    assert unmasked_exposure_s(100.0, [(40.0, 50.0)], [10.0, 20.0], 30.0) == pytest.approx(60.0)


def test_unmasked_exposure_clips_a_mask_that_runs_past_the_stream_end():
    assert unmasked_exposure_s(100.0, [], [90.0], 60.0) == pytest.approx(90.0)
    assert unmasked_exposure_s(100.0, [(0.0, 10.0)], [], 60.0) == pytest.approx(90.0)


def test_tilt_is_zero_for_the_reference_and_ninety_for_a_perpendicular():
    g = np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 0.0]])
    assert np.allclose(tilt_deg(g, np.array([0.0, 0.0, 9.81])), [0.0, 90.0])

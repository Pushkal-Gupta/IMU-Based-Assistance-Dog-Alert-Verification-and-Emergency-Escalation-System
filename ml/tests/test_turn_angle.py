"""Turn-angle detector: rotation invariance, causality and the physics."""

from __future__ import annotations

import numpy as np
import pytest

from canine_alert.robustness import random_rotations
from canine_alert.turn_angle import (
    TurnAngleDetector,
    gravity_direction,
    trailing_turn,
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

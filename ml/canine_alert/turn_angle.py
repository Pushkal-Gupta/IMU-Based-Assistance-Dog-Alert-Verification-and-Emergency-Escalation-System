"""Turn-angle detection: how far the dog has turned about the vertical.

The trained alert is a spin -- the dog turns on the spot, typically twice.  The
window classifiers describe it indirectly, through how *vigorous* the motion
is (spread and range of the acceleration and angular-rate magnitudes).  Vigour
is also what a shake, a play bow or a burst of trotting produces, which is why
a one-statistic gyroscope-magnitude rule matches a 20-feature forest: both are
measuring the same thing.

What distinguishes a spin physically is *net* rotation about the vertical.
Shaking rotates the head back and forth and integrates to little; a spin keeps
turning the same way and integrates to hundreds of degrees.  This module
measures exactly that:

    g_hat(t) = unit vector of the accelerometer's trailing 1 s mean
               (the gravity direction in the sensor frame)
    w_v(t)   = w(t) . g_hat(t)           angular rate about the vertical, deg/s
    Psi_T(t) = integral of w_v over the trailing T seconds   (deg)

and fires when |Psi_T| >= Theta.  Two parameters, no learned weights.

**Why it is invariant to how the collar sits.**  If the sensor is mounted
rotated by any fixed R relative to the collar, both measured vectors rotate
together: w' = R w and a' = R a.  Then g_hat' = R g_hat and
w' . g_hat' = (R w) . (R g_hat) = w . g_hat, because rotations preserve dot
products.  Psi is therefore *exactly* unchanged, which the tests check to
numerical precision.  A window classifier on per-axis features has no such
guarantee -- collar rotation was its dominant transfer risk.

**Why the gravity estimate is causal.**  The collar has only the past.  A
centred average would use up to half a second of the future and flatter the
detector; the trailing mean is what firmware can compute.  The 1 s span is a
fixed design choice (long enough to average out the spin's own centripetal
acceleration, short enough to follow posture changes), not a tuned parameter.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .config import DEFAULT_CONFIG
from .verification import VerificationGate

#: Seconds of accelerometer history behind the gravity estimate.  Fixed in the
#: pre-registered analysis plan (docs/12-analysis-plan.md); not tuned.
GRAVITY_SPAN_S = 1.0


def gravity_direction(acc: np.ndarray, fs_hz: float, span_s: float = GRAVITY_SPAN_S) -> np.ndarray:
    """Unit gravity direction per sample from a causal trailing mean of ``acc``.

    Sample ``i`` uses samples ``max(0, i-k+1) .. i`` only, so perturbing the
    future never changes the past.
    """
    acc = np.asarray(acc, dtype=float)
    k = max(1, int(round(span_s * fs_hz)))
    c = np.vstack([np.zeros((1, 3)), np.cumsum(acc, axis=0)])
    idx = np.arange(acc.shape[0])
    lo = np.maximum(0, idx + 1 - k)
    mean = (c[idx + 1] - c[lo]) / (idx + 1 - lo)[:, None]
    norm = np.linalg.norm(mean, axis=1, keepdims=True)
    return mean / np.maximum(norm, 1e-9)


def vertical_rate(signals: np.ndarray, fs_hz: float, span_s: float = GRAVITY_SPAN_S) -> np.ndarray:
    """Angular rate about the gravity direction, deg/s, per sample.

    ``signals`` is ``(n, 6)``: accelerometer x, y, z then gyroscope x, y, z.
    """
    g_hat = gravity_direction(signals[:, 0:3], fs_hz, span_s)
    return np.einsum("ij,ij->i", signals[:, 3:6], g_hat)


def trailing_turn(rate: np.ndarray, fs_hz: float, ends_s: np.ndarray, turn_s: float) -> np.ndarray:
    """Integral of ``rate`` over the ``turn_s`` seconds ending at each time.

    ``ends_s`` are window end times (seconds from stream start); the integral
    covers samples ``[end - T, end)``, the same samples a window ending there
    has seen.
    """
    c = np.concatenate(([0.0], np.cumsum(rate)))
    end = np.clip(np.round(np.asarray(ends_s) * fs_hz).astype(int), 0, rate.shape[0])
    start = np.maximum(0, end - int(round(turn_s * fs_hz)))
    return (c[end] - c[start]) / fs_hz


def total_turn(rate: np.ndarray, fs_hz: float, ends_s: np.ndarray, turn_s: float) -> np.ndarray:
    """Integral of ``|rate|``: total rotation, regardless of direction."""
    return trailing_turn(np.abs(rate), fs_hz, ends_s, turn_s)


@dataclass(frozen=True)
class TurnAngleDetector:
    """Fire when the net turn over the trailing ``turn_s`` reaches ``theta_deg``.

    ``signed=True`` fires only on one direction (negative Psi: clockwise seen
    from above, with g_hat pointing up as the accelerometer's specific force
    does).  It is a secondary, post-hoc variant; the primary is unsigned.
    """

    turn_s: float
    theta_deg: float
    signed: bool = False

    def indicator(self, psi: np.ndarray) -> np.ndarray:
        value = -psi if self.signed else np.abs(psi)
        return (value >= self.theta_deg).astype(float)

    def alerts(
        self,
        psi_by_turn: dict[float, np.ndarray],
        ends_s: np.ndarray,
        refractory_s: float = DEFAULT_CONFIG.refractory_seconds,
    ) -> list[float]:
        """Alert times, using the shipped gate as a 1-of-1 vote.

        Reusing ``VerificationGate`` keeps the refractory and buffer-reset rules
        identical to the learned detectors', so differences come from the
        evidence, not the alerting logic.
        """
        gate = VerificationGate(k=1, n=1, probability_threshold=0.5, refractory_seconds=refractory_s,
                                stride_seconds=DEFAULT_CONFIG.stride_seconds)
        return [a.timestamp_s for a in gate.run(self.indicator(psi_by_turn[self.turn_s]), ends_s)]

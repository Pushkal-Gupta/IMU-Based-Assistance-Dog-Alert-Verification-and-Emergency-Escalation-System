#!/usr/bin/env python3
"""Export the turn-angle reference for the C parity test.

For every recording: the raw samples (float32, as the collar holds them), the
window-end sample indices, Psi_T from ``canine_alert.turn_angle`` (float64, on
the original float64 samples), the alert times through the 1-of-1 gate with
the 60 s refractory, the scorer's spin and episode spans, and the scorer's
outcome counts.  ``firmware/test/test_ta.c`` runs ``ca_turn_angle.c`` on the
same samples and compares.

Operating point: the pre-specified fixed point T = 3 s, Theta = 360 deg.

    python ml/scripts/export_ta_vectors.py      # -> firmware/test/ta_vectors.bin

Layout (little-endian):
    header : b"CATA" u32 version u32 n_records f64 turn_s f64 theta_deg
             f64 gravity_span_s f64 refractory_s
    record : u32 id_len, id bytes, f64 fs_hz, u32 window_n, u32 stride_n,
             u32 turn_n, u32 gravity_n,
             u32 n_samples, f32 samples[n_samples * 6],
             u32 n_windows, u32 end_index[n_windows], f64 psi_deg[n_windows],
             u32 n_alerts, f64 alert_s[n_alerts],
             u32 n_spins, f64 spin_span[2 * n_spins],
             u32 n_episodes, f64 episode_span[2 * n_episodes],
             i32 spins_detected, i32 episodes_detected, i32 false_alarms,
             i32 duplicate_alerts
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from canine_alert.config import DEFAULT_CONFIG
from canine_alert.dataset import load_recordings
from canine_alert.streaming import EPISODE_GAP_S, merge_episodes, recording_streams, score_alerts, stream_windows
from canine_alert.turn_angle import GRAVITY_SPAN_S, TurnAngleDetector, trailing_turn, vertical_rate

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "firmware" / "test" / "ta_vectors.bin"
TURN_S, THETA_DEG, REFRACTORY_S = 3.0, 360.0, 60.0
VERSION = 1


def main() -> int:
    streams = recording_streams(load_recordings())
    detector = TurnAngleDetector(TURN_S, THETA_DEG)
    window_s = DEFAULT_CONFIG.window_seconds
    chunks = [b"CATA", struct.pack("<II4d", VERSION, len(streams), TURN_S, THETA_DEG, GRAVITY_SPAN_S, REFRACTORY_S)]
    totals = dict(alerts=0, spins_detected=0, episodes=0, episodes_detected=0, false_alarms=0, duplicates=0)
    for s in streams:
        fs = s.fs_hz
        _, ends = stream_windows(s)
        end_idx = np.round(ends * fs).astype(np.int64)
        rate = vertical_rate(s.signals, fs)
        psi = trailing_turn(rate, fs, ends, TURN_S)
        alerts = detector.alerts({TURN_S: psi}, ends, REFRACTORY_S)
        out = score_alerts(s, alerts, window_s, EPISODE_GAP_S)
        spins = s.spins_s()
        spin_spans = [(on, off + window_s) for on, off in spins]
        ep_spans = [(on, off + window_s) for on, off, _ in merge_episodes(spins, EPISODE_GAP_S)]
        assert len(ep_spans) == out.n_episodes

        sid = s.source_id.encode()
        chunks += [
            struct.pack("<I", len(sid)), sid,
            struct.pack("<d4I", fs, DEFAULT_CONFIG.window_samples(fs), DEFAULT_CONFIG.stride_samples(fs),
                        int(round(TURN_S * fs)), max(1, int(round(GRAVITY_SPAN_S * fs)))),
            struct.pack("<I", s.signals.shape[0]), s.signals.astype("<f4").tobytes(),
            struct.pack("<I", len(ends)), end_idx.astype("<u4").tobytes(), psi.astype("<f8").tobytes(),
            struct.pack("<I", len(alerts)), np.asarray(alerts, dtype="<f8").tobytes(),
            struct.pack("<I", len(spin_spans)), np.asarray(spin_spans, dtype="<f8").reshape(-1).tobytes(),
            struct.pack("<I", len(ep_spans)), np.asarray(ep_spans, dtype="<f8").reshape(-1).tobytes(),
            struct.pack("<4i", out.spins_detected, out.episodes_detected, out.false_alarms, out.duplicate_alerts),
        ]
        totals["alerts"] += len(alerts)
        totals["spins_detected"] += out.spins_detected
        totals["episodes"] += out.n_episodes
        totals["episodes_detected"] += out.episodes_detected
        totals["false_alarms"] += out.false_alarms
        totals["duplicates"] += out.duplicate_alerts
    OUT.write_bytes(b"".join(chunks))
    print(f"wrote {OUT.relative_to(REPO)}: {len(streams)} recordings, {totals}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

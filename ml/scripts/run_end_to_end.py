#!/usr/bin/env python3
"""Measured end-to-end timing: spin onset -> collar alert -> first human acknowledgement.

Added analysis (not part of ``docs/12-analysis-plan.md``).  Two legs:

1. **Detection latency, measured.**  The alert maps of the turn-angle analysis
   (``run_turn_angle.py``: its ``Cache``, nested selection and alert maps,
   imported, not copied) are replayed over the 78 continuous recordings for
   three detectors: turn angle (TA) at its nested L = 10 FA/h selection, TA at
   the fixed point T = 3 s / Theta = 360 deg, and the stream-selected forest at
   L = 10.  For every episode the scorer detects, latency is the first alert
   in the scorer's span minus the episode's first spin onset -- the same
   number ``score_alerts`` reports -- and is also given relative to the end of
   the first spin and of the whole episode.

2. **Alert -> acknowledgement, simulated.**  Every detected episode is fed,
   at its measured latency, into the real ``EscalationEngine`` through
   ``escalation.sim.simulate_episode`` (injected clock, one-second ticks, the
   simulation's human and page-loss models).  Time zero is the spin onset, so
   the result is the time from the dog's spin to the first human
   acknowledgement.  Human response times are the *assumptions* in
   ``escalation/sim/scenario.py``, not measurements.  Missed episodes count as
   never acknowledged in the unconditional figures.

Writes ``ml/artifacts/end_to_end.json``.

    python ml/scripts/run_end_to_end.py            # ~1-2 min
    python ml/scripts/run_end_to_end.py --reps 200 # quick
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import random
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Sequence

import numpy as np

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "ml"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from canine_alert import stats  # noqa: E402
from canine_alert.config import DEFAULT_ARTIFACT_DIR, DEFAULT_CONFIG, DEFAULT_DATASET_DIR  # noqa: E402
from canine_alert.dataset import load_recordings  # noqa: E402
from canine_alert.evaluate import prepare  # noqa: E402
from canine_alert.streaming import EPISODE_GAP_S, merge_episodes, recording_streams  # noqa: E402
from canine_alert.turn_angle import vertical_rate  # noqa: E402
from run_experiments import to_jsonable  # noqa: E402
from run_turn_angle import (  # noqa: E402
    FIXED_POINT,
    FOREST,
    PRIMARY_L,
    Cache,
    gate_alert_map,
    nested_gate,
    nested_turn_angle,
    outcomes_for,
    ta_alert_map,
)

from escalation.sim import SCENARIOS, simulate_episode  # noqa: E402
from escalation.sim import scenario as sim_scenario  # noqa: E402
from escalation.sim.simulate import run_scenario, summarise as summarise_sim  # noqa: E402

LABEL = "added analysis"
CHECKPOINTS_S = (60, 180, 300)
#: Human-response scenarios combined with the measured detection latency.
RESPONSE_SCENARIOS = ("owner_awake", "owner_incapacitated")
#: Existing fault-injection scenarios of escalation/sim, re-run with measured
#: TA latencies only to confirm the pipeline runs end to end under faults.
FAULT_SCENARIOS = (
    "incapacitated_relay_dies", "incapacitated_partition", "awake_partition",
    "awake_relay_dies", "incapacitated_relay_restarts",
)
REPLAY_EXPECTED = {
    "responsive": "ACKNOWLEDGED_BY_OWNER",
    "asleep": "ESCALATED_EMERGENCY",
    "delayed": "ACKNOWLEDGED_BY_OWNER",
    "false-alarm": "DISMISSED_FALSE_POSITIVE",
}
REVOLUTION_DEG = 360.0
SEED = 0
N_BOOT = 2000


# --------------------------------------------------------------------------- #
# pure helpers (tested in ml/tests/test_end_to_end.py)
# --------------------------------------------------------------------------- #
def episode_timing(spins: Sequence[tuple[float, float]], alerts: Sequence[float],
                   window_s: float = DEFAULT_CONFIG.window_seconds,
                   gap_s: float = EPISODE_GAP_S) -> list[dict]:
    """Per-episode timing on exactly the scorer's spans.

    Must agree with ``streaming.score_alerts``: an episode's span runs from its
    first onset to its last offset plus one window, and its detection is the
    first alert in that span.  Computing latency on any other span (per spin,
    or from the alert back to the nearest onset) would report a different
    number from the one the sensitivity tables count.
    """
    spins = sorted(spins)
    out = []
    for onset, offset, n in merge_episodes(spins, gap_s):
        members = [(a, b) for a, b in spins if onset <= a and b <= offset]
        hits = sorted(t for t in alerts if onset <= t <= offset + window_s)
        alert = hits[0] if hits else None
        rec = {
            "onset_s": onset, "offset_s": offset, "n_spins": n,
            "first_spin_offset_s": members[0][1],
            "spin_durations_s": [b - a for a, b in members],
            "alert_s": alert,
            "latency_s": None if alert is None else alert - onset,
            "after_first_spin_end_s": None if alert is None else alert - members[0][1],
            "after_episode_end_s": None if alert is None else alert - offset,
            "alert_spin": None,
        }
        if alert is not None:
            rec["alert_spin"] = spin_phase(members, alert, window_s)
        out.append(rec)
    return out


def spin_phase(members: Sequence[tuple[float, float]], t: float, window_s: float) -> str:
    """Where in the episode an alert landed: during spin k, its trailing window, or a gap.

    ``spin1`` means the alert was raised before the first spin ended: the dog
    had not yet finished even one annotated spin.
    """
    for k, (a, b) in enumerate(members, 1):
        if a <= t <= b:
            return f"spin{k}"
        if b < t <= b + window_s and (k == len(members) or t < members[k][0]):
            return f"spin{k}_window"
    return "gap"


def time_to_net_turn(rate: np.ndarray, fs_hz: float, onset_s: float, theta_deg: float,
                     horizon_s: float) -> float | None:
    """Seconds after ``onset_s`` until |net turn since onset| first reaches ``theta_deg``.

    This is the physical floor for a Theta-degree turn detector: no causal
    detector of net rotation can fire before the dog has turned that far.
    """
    i0 = max(0, int(round(onset_s * fs_hz)))
    i1 = min(rate.size, int(round((onset_s + horizon_s) * fs_hz)))
    if i1 <= i0:
        return None
    net = np.abs(np.cumsum(rate[i0:i1]) / fs_hz)
    hit = np.flatnonzero(net >= theta_deg)
    return None if hit.size == 0 else float((hit[0] + 1) / fs_hz)


def describe(values: Sequence[float]) -> dict:
    """Distribution summary used for every latency in the report."""
    v = np.asarray([x for x in values if x is not None and math.isfinite(x)], dtype=float)
    if v.size == 0:
        return {"n": 0}
    q = np.percentile(v, [25, 50, 75, 95])
    return {"n": int(v.size), "min": float(v.min()), "q25": float(q[0]), "median": float(q[1]),
            "q75": float(q[2]), "iqr": float(q[2] - q[0]), "p95": float(q[3]), "max": float(v.max()),
            "mean": float(v.mean())}


def ack_within(per_episode: Sequence[Sequence[float | None] | None], checkpoints=CHECKPOINTS_S) -> dict:
    """P(first human ack within c s of spin onset), conditional and unconditional.

    ``per_episode`` holds, for every episode, the simulated first-ack times of
    its replicates (``None`` = nobody acknowledged), or ``None`` if the
    detector missed the episode.  A missed episode is *never* acknowledged: it
    is excluded from the conditional figure and counts as zero in the
    unconditional one -- dropping it from the denominator would credit the
    escalation ladder with the detector's misses.
    """
    detected = [r for r in per_episode if r is not None]
    n_all = len(per_episode)

    def p(reps, c):
        return sum(1 for a in reps if a is not None and a <= c) / len(reps) if reps else 0.0

    cond, uncond = {}, {}
    for c in checkpoints:
        ps = [p(r, c) for r in detected]
        cond[str(c)] = float(np.mean(ps)) if ps else None
        uncond[str(c)] = float(sum(ps) / n_all) if n_all else None
    return {"n_episodes": n_all, "n_detected": len(detected),
            "p_ack_within_given_detected": cond, "p_ack_within_unconditional": uncond}


def simulate_after_detection(sc, latency_s: float, reps: int, seed: int) -> list[float | None]:
    """First-ack times (s from spin onset) for one detected episode, ``reps`` draws.

    Detection is certain and its latency fixed at the measured value; only the
    humans, page delivery and infrastructure are sampled.
    """
    scen = sc.with_(p_detect=1.0, latencies_s=(float(latency_s),), max_repeats=0)
    rng = random.Random(seed)
    return [simulate_episode(scen, rng, sequence=i).first_ack_s for i in range(reps)]


def episode_seed(source_id: str, k: int, scenario: str) -> int:
    """Common random numbers: the same humans answer the same episode for every detector."""
    return zlib.crc32(f"{source_id}#{k}#{scenario}".encode()) ^ SEED


# --------------------------------------------------------------------------- #
# analysis
# --------------------------------------------------------------------------- #
def detector_timing(cache, alert_map: dict, rates: dict) -> list[dict]:
    rows = []
    for s in cache.streams:
        for k, rec in enumerate(episode_timing(s.spins_s(), alert_map[s.source_id])):
            rec.update({"source_id": s.source_id, "group": s.group, "episode": k})
            rec["time_to_360_s"] = time_to_net_turn(
                rates[s.source_id], s.fs_hz, rec["onset_s"], REVOLUTION_DEG,
                rec["offset_s"] - rec["onset_s"] + DEFAULT_CONFIG.window_seconds)
            rows.append(rec)
    return rows


def latency_report(rows: list[dict], stride_s: float) -> dict:
    det = [r for r in rows if r["alert_s"] is not None]
    lat = [r["latency_s"] for r in det]
    phases: dict[str, int] = {}
    for r in det:
        phases[r["alert_spin"]] = phases.get(r["alert_spin"], 0) + 1
    multi = [r for r in det if r["n_spins"] >= 2]
    rev = [r for r in det if r["time_to_360_s"] is not None]
    return {
        "episodes": len(rows), "detected": len(det),
        "latency_from_onset_s": describe(lat),
        "latency_after_first_spin_end_s": describe([r["after_first_spin_end_s"] for r in det]),
        "latency_after_episode_end_s": describe([r["after_episode_end_s"] for r in det]),
        "alert_phase_counts": dict(sorted(phases.items())),
        "share_before_first_spin_end": sum(r["after_first_spin_end_s"] <= 0 for r in det) / len(det) if det else None,
        "share_by_first_spin_window": (sum(r["alert_spin"] in ("spin1", "spin1_window") for r in det) / len(det)
                                       if det else None),
        "multi_spin_episodes_detected": len(multi),
        "multi_spin_share_during_first_spin_or_window": (
            sum(r["alert_spin"] in ("spin1", "spin1_window") for r in multi) / len(multi) if multi else None),
        "single_spin_episodes_detected": len(det) - len(multi),
        "latency_by_spins": {
            "single": describe([r["latency_s"] for r in det if r["n_spins"] == 1]),
            "multi": describe([r["latency_s"] for r in multi])},
        "time_to_360deg_s": describe([r["time_to_360_s"] for r in rev]),
        "alert_minus_time_to_360deg_s": describe([r["latency_s"] - r["time_to_360_s"] for r in rev]),
        "n_detected_never_reaching_360deg_in_span": len(det) - len(rev),
        "stride_quantisation": {
            "stride_s": stride_s,
            "expected_added_delay_s": stride_s / 2.0,
            "note": "alerts are raised only at window ends, every stride_s; the dog's turn completes at "
                    "an arbitrary phase of that grid, so quantisation adds ~U(0, stride_s) to every "
                    "latency. For TA, alert_minus_time_to_360deg_s measures it directly (negative "
                    "values: the trailing turn window also counts rotation just before the annotated "
                    "onset, or the fold selected Theta = 270 deg).",
        },
    }


def end_to_end(rows: list[dict], reps: int, groups_by_ep: list[str]) -> dict:
    out = {}
    for name in RESPONSE_SCENARIOS:
        sc = SCENARIOS[name]
        per_episode = []
        for r in rows:
            if r["alert_s"] is None:
                per_episode.append(None)
            else:
                per_episode.append(simulate_after_detection(
                    sc, r["latency_s"], reps, episode_seed(r["source_id"], r["episode"], name)))
        res = ack_within(per_episode)
        acks = [a for e in per_episode if e is not None for a in e if a is not None]
        res["time_to_first_ack_given_detected_s"] = describe(acks)
        res["share_never_acked_given_detected"] = (
            sum(a is None for e in per_episode if e is not None for a in e)
            / max(1, sum(len(e) for e in per_episode if e is not None)))
        # Cluster bootstrap over dogs/sessions (groups) for the unconditional figure.
        g = np.array(groups_by_ep, dtype=object)
        ci = {}
        for c in CHECKPOINTS_S:
            pe = np.array([0.0 if e is None else sum(1 for a in e if a is not None and a <= c) / len(e)
                           for e in per_episode])
            iv, _ = stats.cluster_bootstrap(g, lambda i: float(pe[i].mean()), n_boot=N_BOOT, seed=SEED)
            ci[str(c)] = iv.as_dict()
        res["p_ack_within_unconditional_ci_bootstrap"] = ci
        out[name] = res
    return out


def fault_injection(ta_rows: list[dict], n: int) -> dict:
    det = [r["latency_s"] for r in ta_rows if r["alert_s"] is not None]
    p = len(det) / len(ta_rows)
    out = {}
    for name in FAULT_SCENARIOS:
        sc = SCENARIOS[name].with_(p_detect=p, latencies_s=tuple(det))
        try:
            s = summarise_sim(run_scenario(sc, n, seed=SEED))
            ok = s["n"] == n
            out[name] = {"status": "pass" if ok else "fail", "n": n,
                         **{k: s[k] for k in ("p_detected", "p_human_within", "p_detected_but_lost",
                                              "p_duplicate_emergency", "p_caregiver_skipped")}}
        except Exception as exc:  # noqa: BLE001 -- recorded, not hidden
            out[name] = {"status": "fail", "error": repr(exc)}
    return out


def replay_checks() -> dict:
    out = {}
    for name, want in REPLAY_EXPECTED.items():
        proc = subprocess.run([sys.executable, str(REPO / "gateway" / "replay.py"), "--scenario", name, "--json"],
                              capture_output=True, text=True, cwd=REPO)
        states = []
        if proc.returncode == 0:
            try:
                states = [a["state"] for a in json.loads(proc.stdout)["alerts"]]
            except (ValueError, KeyError):
                pass
        out[name] = {"returncode": proc.returncode, "final_states": states, "expected": want,
                     "status": "pass" if proc.returncode == 0 and states and states[0] == want else "fail"}
    return out


def assumptions() -> dict:
    def r(x):
        return {"p_responds": x.p_responds, "median_s": x.median_s, "sigma_log": x.sigma}
    base = SCENARIOS["owner_awake"]
    return {
        "note": "human behaviour is assumed, not measured (escalation/sim/scenario.py)",
        "owner_awake": r(sim_scenario.OWNER_AWAKE),
        "owner_incapacitated": r(sim_scenario.OWNER_INCAPACITATED),
        "caregiver": r(sim_scenario.CAREGIVER),
        "emergency": r(sim_scenario.EMERGENCY),
        "p_page_lost": base.p_page_lost, "t1_s": base.t1_s, "t2_s": base.t2_s,
        "max_repeats": 0, "horizon_s": base.horizon_s,
        "faults": "none in the response scenarios (p_relay_dies = p_partition = 0)",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--jobs", type=int, default=-1)
    parser.add_argument("--reps", type=int, default=2000, help="simulated responses per detected episode")
    parser.add_argument("--fault-n", type=int, default=2000, help="episodes per fault scenario")
    args = parser.parse_args()
    started = time.time()
    logging.getLogger("escalation").setLevel(logging.CRITICAL)

    print("[1/5] loading streams and nested selections (run_turn_angle machinery) ...", flush=True)
    data = prepare(args.dataset_dir, DEFAULT_CONFIG)
    cache = Cache(recording_streams(load_recordings(args.dataset_dir)))
    ta_chosen = nested_turn_angle(cache)[PRIMARY_L]
    forest_chosen, forest_probs, _, _ = nested_gate(FOREST, data, cache, args.jobs)
    maps = {
        "turn_angle_L10": ta_alert_map(cache, ta_chosen),
        "turn_angle_fixed_3s_360deg": ta_alert_map(cache, {g: FIXED_POINT for g in cache.groups}),
        "forest_L10": gate_alert_map(cache, forest_chosen[PRIMARY_L], forest_probs),
    }
    rates = {s.source_id: vertical_rate(s.signals, s.fs_hz) for s in cache.streams}
    fs = cache.streams[0].fs_hz
    stride_s = DEFAULT_CONFIG.stride_samples(fs) / fs

    print("[2/5] detection latency ...", flush=True)
    rows, detection, consistency = {}, {}, {}
    for name, amap in maps.items():
        rows[name] = detector_timing(cache, amap, rates)
        detection[name] = latency_report(rows[name], stride_s)
        outs = outcomes_for(cache, amap)
        scorer_lat = sorted(x for o in outs for x in o.latencies_s)
        mine = sorted(r["latency_s"] for r in rows[name] if r["alert_s"] is not None)
        consistency[name] = {
            "episodes_detected_scorer": sum(o.episodes_detected for o in outs),
            "n_episodes_scorer": sum(o.n_episodes for o in outs),
            "false_alarms_scorer": sum(o.false_alarms for o in outs),
            "latencies_match_scorer": bool(np.allclose(scorer_lat, mine)) and len(scorer_lat) == len(mine),
        }
        d = detection[name]["latency_from_onset_s"]
        print(f"      {name:28s} {detection[name]['detected']}/{detection[name]['episodes']}  "
              f"median {d.get('median', float('nan')):.2f} s  p95 {d.get('p95', float('nan')):.2f} s", flush=True)

    spins_all = [(s, a, b) for s in cache.streams for a, b in s.spins_s()]
    spin_turns = [abs(rates[s.source_id][int(round(a * s.fs_hz)):int(round(b * s.fs_hz))].sum() / s.fs_hz)
                  for s, a, b in spins_all]
    first_spin_turns = []
    for s in cache.streams:
        for a, b, _ in merge_episodes(s.spins_s(), EPISODE_GAP_S):
            fa, fb = next((x, y) for x, y in s.spins_s() if x >= a)
            first_spin_turns.append(abs(rates[s.source_id][int(round(fa * s.fs_hz)):int(round(fb * s.fs_hz))].sum()
                                        / s.fs_hz))
    n_spins = [r["n_spins"] for r in rows["turn_angle_L10"]]
    behaviour = {
        "n_episodes": len(n_spins),
        "spins_per_episode_counts": {str(k): n_spins.count(k) for k in sorted(set(n_spins))},
        "spin_duration_s": describe([b - a for _, a, b in spins_all]),
        "net_turn_per_annotated_spin_deg": describe(spin_turns),
        "share_spins_reaching_360deg": float(np.mean(np.array(spin_turns) >= REVOLUTION_DEG)),
        "first_spin_net_turn_deg": describe(first_spin_turns),
        "share_first_spins_reaching_360deg": float(np.mean(np.array(first_spin_turns) >= REVOLUTION_DEG)),
        "time_to_360deg_from_onset_s_all_episodes": describe(
            [r["time_to_360_s"] for r in rows["turn_angle_L10"] if r["time_to_360_s"] is not None]),
        "episodes_never_reaching_360deg": sum(r["time_to_360_s"] is None for r in rows["turn_angle_L10"]),
    }

    print("[3/5] alert -> acknowledgement through the escalation engine ...", flush=True)
    e2e = {}
    for name in maps:
        groups = [r["group"] for r in rows[name]]
        e2e[name] = end_to_end(rows[name], args.reps, groups)
        for sc, v in e2e[name].items():
            print(f"      {name:28s} {sc:20s} cond {v['p_ack_within_given_detected']}  "
                  f"uncond {v['p_ack_within_unconditional']}", flush=True)

    print("[4/5] fault-injection scenarios ...", flush=True)
    faults = fault_injection(rows["turn_angle_L10"], args.fault_n)

    print("[5/5] gateway replay ...", flush=True)
    replay = replay_checks()
    for k, v in {**faults, **replay}.items():
        print(f"      {k:30s} {v['status']}", flush=True)

    result = {
        "label": LABEL,
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "design": {
            "detectors": {
                "turn_angle_L10": "TA, nested leave-one-group-out selection on streams at L = 10 FA/h",
                "turn_angle_fixed_3s_360deg": "TA at the fixed point T = 3 s, Theta = 360 deg (no selection)",
                "forest_L10": f"{FOREST}, stream-selected gate policy at L = 10 FA/h, outer-fold models",
            },
            "source": "alert maps from ml/scripts/run_turn_angle.py (Cache, nested_turn_angle, nested_gate)",
            "latency_definition": "first alert in the scorer's episode span minus the episode's first spin onset",
            "time_zero": "first annotated spin onset of the episode",
            "window_s": DEFAULT_CONFIG.window_seconds, "stride_s_effective": stride_s, "fs_hz": fs,
            "episode_gap_s": EPISODE_GAP_S, "refractory_s": DEFAULT_CONFIG.refractory_seconds,
            "reps_per_episode": args.reps, "checkpoints_s": CHECKPOINTS_S,
            "common_random_numbers": "the same simulated humans answer a given episode for every detector",
            "selected_ta_params_L10": {str(k): sum(1 for v in ta_chosen.values() if v == k)
                                       for k in sorted(set(ta_chosen.values()))},
        },
        "assumptions": assumptions(),
        "consistency_with_scorer": consistency,
        "spin_behaviour": behaviour,
        "detection_latency": detection,
        "end_to_end": e2e,
        "pipeline_checks": {"fault_injection_sim": faults, "gateway_replay": replay},
        "per_episode": {name: [{k: r[k] for k in ("source_id", "episode", "n_spins", "onset_s", "alert_s",
                                                  "latency_s", "after_first_spin_end_s", "alert_spin",
                                                  "time_to_360_s")} for r in rows[name]] for name in rows},
        "runtime_seconds": None,
    }
    result["runtime_seconds"] = round(time.time() - started, 1)
    out = args.artifact_dir / "end_to_end.json"
    out.write_text(json.dumps(to_jsonable(result), indent=1) + "\n")
    print(f"wrote {out} in {result['runtime_seconds']} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

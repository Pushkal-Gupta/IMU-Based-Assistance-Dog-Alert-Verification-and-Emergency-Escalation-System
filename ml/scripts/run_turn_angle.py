#!/usr/bin/env python3
"""Pre-specified continuous-recording evaluation of the turn-angle detector.

Implements ``docs/12-analysis-plan.md`` (tag ``analysis-plan-v1``) exactly:

* scorer S*: episode spans, duplicates separate, exposure outside spans;
* turn-angle detector (TA): causal 1 s gravity, |net turn over T s| >= Theta;
* nested leave-one-group-out selection *on streams* for TA and, so that the
  comparison is fair, for the published forest pipeline and the
  gyroscope-magnitude heuristic as well (their gate policy is chosen on inner
  stream FA/h, not on curated clips);
* fronts at L = 20, 10, 5 FA/h; primary point L = 10;
* the one confirmatory test: paired cluster-bootstrap difference, TA - forest;
* every secondary listed in the plan, labelled descriptive.

Writes ``ml/artifacts/turn_angle.json``.

    python ml/scripts/run_turn_angle.py
"""

from __future__ import annotations

import argparse
import itertools
import json
import subprocess
import sys
import time
import warnings
from pathlib import Path

import numpy as np
from joblib import Parallel, delayed

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from canine_alert import stats
from canine_alert.config import DEFAULT_ARTIFACT_DIR, DEFAULT_CONFIG, DEFAULT_DATASET_DIR
from canine_alert.dataset import load_recordings
from canine_alert.evaluate import prepare
from canine_alert.features import extract_features, gyro_magnitude_mean
from canine_alert.models import EMBEDDED_MODEL, GyroMagnitudeBaseline, build_model, predict_scores
from canine_alert.robustness import axis_rotation, random_rotations
from canine_alert.streaming import (
    EPISODE_GAP_S,
    GatePolicy,
    alert_times,
    merge_episodes,
    recording_streams,
    score_alerts,
    stream_windows,
    summarise_outcomes,
)
from canine_alert.turn_angle import TurnAngleDetector, total_turn, trailing_turn, vertical_rate
from canine_alert.verification import SWEEP_POLICIES

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_experiments import to_jsonable  # noqa: E402

warnings.filterwarnings("ignore", category=FutureWarning)

PLAN_TAG = "analysis-plan-v1"
TURN_GRID_S = (2.0, 3.0, 4.0, 5.0)
THETA_GRID_DEG = (180.0, 270.0, 360.0, 450.0, 540.0)
LIMITS_FAH = (20.0, 10.0, 5.0)
PRIMARY_L = 10.0
REFRACTORY_S = 60.0
FOREST = EMBEDDED_MODEL
HEURISTIC = "gyro_magnitude_heuristic"
#: Widened from the curated sweep (0.25-0.50): 19 of 32 nested folds picked its
#: lowest value, so the grid, not the data, was deciding.
FOREST_THRESHOLDS = tuple(round(t, 2) for t in np.arange(0.10, 0.801, 0.05))
HEURISTIC_THRESHOLDS = tuple(round(t, 2) for t in np.arange(0.10, 0.951, 0.05))
FIXED_POINT = (3.0, 360.0)
N_BOOT = 2000
SEED = 0
DESCRIPTIVE_TURN_S = 3.0


# --------------------------------------------------------------------------- #
# per-stream caches
# --------------------------------------------------------------------------- #
class Cache:
    def __init__(self, streams):
        self.streams = streams
        self.by_id = {s.source_id: s for s in streams}
        self.windows, self.ends, self.features, self.gstat, self.psi, self.total = {}, {}, {}, {}, {}, {}
        self.exposure_s, self.episodes = {}, {}
        for s in streams:
            w, e = stream_windows(s)
            self.windows[s.source_id], self.ends[s.source_id] = w, e
            self.features[s.source_id] = extract_features(w, s.fs_hz)
            self.gstat[s.source_id] = gyro_magnitude_mean(w)
            rate = vertical_rate(s.signals, s.fs_hz)
            self.psi[s.source_id] = {T: trailing_turn(rate, s.fs_hz, e, T) for T in TURN_GRID_S}
            self.total[s.source_id] = {T: total_turn(rate, s.fs_hz, e, T) for T in TURN_GRID_S}
            base = score_alerts(s, [])
            self.exposure_s[s.source_id] = base.exposure_s
            self.episodes[s.source_id] = base.n_episodes
        self.groups = sorted({s.group for s in streams})
        self.members = {g: [s.source_id for s in streams if s.group == g] for g in self.groups}


def _fit_forest(data, keep):
    rows = np.flatnonzero(keep)
    model = build_model(FOREST, data.feature_names, data.config)
    model.set_params(clf__n_jobs=1)
    return model.fit(data.features[rows], data.y[rows])


def _fit_heuristic(data, keep):
    rows = np.flatnonzero(keep)
    return GyroMagnitudeBaseline().fit(data.gyro_statistic[rows], data.y[rows])


def _score(kind, model, cache, sid):
    if kind == FOREST:
        return predict_scores(model, cache.features[sid])
    return model.predict_proba(cache.gstat[sid])[:, 1]


def _excluding(kind, data, cache, excluded, score_groups):
    """Fit without ``excluded`` groups; score the streams of ``score_groups``."""
    keep = ~np.isin(data.groups, list(excluded))
    model = (_fit_forest if kind == FOREST else _fit_heuristic)(data, keep)
    return {sid: _score(kind, model, cache, sid) for g in score_groups for sid in cache.members[g]}, model


# --------------------------------------------------------------------------- #
# scoring helpers
# --------------------------------------------------------------------------- #
def outcome(cache, sid, alerts, pre=0.0, post=0.0):
    return score_alerts(cache.by_id[sid], alerts, DEFAULT_CONFIG.window_seconds, EPISODE_GAP_S,
                        tolerance_after_s=post, tolerance_before_s=pre)


def gate_alerts(probs, ends, policy, refractory=REFRACTORY_S):
    thr, k, n = policy
    return alert_times(probs, ends, GatePolicy(thr, k, n, refractory))


def counts(cache, sid, alerts):
    o = outcome(cache, sid, alerts)
    return o.episodes_detected, o.false_alarms


def select(rows, limit, tiebreak):
    """Max inner episode sensitivity s.t. inner FA/h <= limit (plan rule)."""
    feasible = [r for r in rows if r["fah"] <= limit]
    pool = feasible or rows
    if feasible:
        return max(pool, key=lambda r: (r["sens"], -r["fa"], *tiebreak(r["params"])))
    return max(pool, key=lambda r: (-r["fa"], *tiebreak(r["params"])))


def ta_tiebreak(p):
    T, theta = p[0], p[1]
    return (theta, -T)


def gate_tiebreak(p):
    thr, k, n = p
    return (thr, k, -n)


def pooled_row(params, per_stream, sids, cache):
    det = sum(per_stream[s][0] for s in sids)
    fa = sum(per_stream[s][1] for s in sids)
    eps = sum(cache.episodes[s] for s in sids)
    exp_h = sum(cache.exposure_s[s] for s in sids) / 3600.0
    return {"params": params, "sens": det / eps if eps else 0.0, "fa": fa, "fah": fa / exp_h if exp_h else 0.0}


# --------------------------------------------------------------------------- #
# nested selection
# --------------------------------------------------------------------------- #
def ta_alerts(cache, sid, T, theta, signed=False, refractory=REFRACTORY_S, psi=None):
    det = TurnAngleDetector(T, theta, signed)
    return det.alerts(psi or cache.psi[sid], cache.ends[sid], refractory)


def nested_turn_angle(cache, signed=False):
    grid = list(itertools.product(TURN_GRID_S, THETA_GRID_DEG))
    per = {p: {sid: counts(cache, sid, ta_alerts(cache, sid, *p, signed)) for sid in cache.by_id} for p in grid}
    chosen = {L: {} for L in LIMITS_FAH}
    for g in cache.groups:
        inner = [sid for h in cache.groups if h != g for sid in cache.members[h]]
        rows = [pooled_row(p, per[p], inner, cache) for p in grid]
        for L in LIMITS_FAH:
            chosen[L][g] = select(rows, L, ta_tiebreak)["params"]
    return chosen


def _inner_gate_rows(kind, cache, inner_probs, inner_sids, grid):
    per = {}
    for p in grid:
        per[p] = {sid: counts(cache, sid, gate_alerts(inner_probs[sid], cache.ends[sid], p)) for sid in inner_sids}
    return [pooled_row(p, per[p], inner_sids, cache) for p in grid]


def nested_gate(kind, data, cache, n_jobs):
    """Stream-level nested selection for a learned detector.

    For outer group g and inner group h the inner scores come from a model
    fitted without g *and* h.  That model is the same for (g, h) and (h, g), so
    each unordered pair is fitted once and scores both groups' streams.
    """
    groups = cache.groups
    pairs = list(itertools.combinations(groups, 2))
    pair_scores = Parallel(n_jobs=n_jobs)(
        delayed(_excluding)(kind, data, cache, (a, b), (a, b)) for a, b in pairs
    )
    by_pair = {}
    for (a, b), (scores, _) in zip(pairs, pair_scores):
        by_pair[(a, b)] = by_pair[(b, a)] = scores
    outer = Parallel(n_jobs=n_jobs)(delayed(_excluding)(kind, data, cache, (g,), (g,)) for g in groups)
    outer_probs = {sid: p for scores, _ in outer for sid, p in scores.items()}
    outer_models = {g: m for g, (_, m) in zip(groups, outer)}

    thresholds = FOREST_THRESHOLDS if kind == FOREST else HEURISTIC_THRESHOLDS
    grid = [(t, k, n) for t in thresholds for k, n in SWEEP_POLICIES]

    def one(g):
        inner_sids = [sid for h in groups if h != g for sid in cache.members[h]]
        inner_probs = {sid: by_pair[(g, cache.by_id[sid].group)][sid] for sid in inner_sids}
        rows = _inner_gate_rows(kind, cache, inner_probs, inner_sids, grid)
        return g, {L: select(rows, L, gate_tiebreak)["params"] for L in LIMITS_FAH}, inner_probs

    results = Parallel(n_jobs=n_jobs)(delayed(one)(g) for g in groups)
    chosen = {L: {g: sel[L] for g, sel, _ in results} for L in LIMITS_FAH}
    inner_probs = {g: ip for g, _, ip in results}
    return chosen, outer_probs, outer_models, inner_probs


# --------------------------------------------------------------------------- #
# reporting
# --------------------------------------------------------------------------- #
def summarise(cache, outcomes, n_boot=N_BOOT):
    pooled = summarise_outcomes(outcomes)
    groups = np.array([o.group for o in outcomes], dtype=object)

    def ratio(num, den, scale=1.0):
        return lambda i: scale * sum(getattr(outcomes[j], num) for j in i) / max(
            1e-12, sum(getattr(outcomes[j], den) for j in i))

    fah, _ = stats.cluster_bootstrap(groups, ratio("false_alarms", "exposure_s", 3600.0), n_boot=n_boot, seed=SEED)
    sens, draws = stats.cluster_bootstrap(groups, ratio("episodes_detected", "n_episodes"), n_boot=n_boot, seed=SEED)
    fa = [o.false_alarms for o in outcomes]
    ex = [o.exposure_s / 3600.0 for o in outcomes]
    pooled.update({
        "false_alarms_per_hour_ci_bootstrap": fah.as_dict(),
        "false_alarms_per_hour_ci_exact": stats.poisson_rate_interval(sum(fa), sum(ex)).as_dict(),
        "false_alarms_per_hour_ci_negbin": stats.negbin_rate_interval(fa, ex).as_dict(),
        "dispersion_phi_recordings": stats.dispersion(fa, ex),
        "episode_sensitivity_ci_bootstrap": sens.as_dict(),
        "episode_sensitivity_ci_wilson": stats.wilson_interval(
            pooled["episodes_detected"], pooled["n_episodes"]).as_dict(),
        "per_group_beta_binomial": stats.beta_binomial(
            *zip(*[(sum(o.episodes_detected for o in outcomes if o.group == g),
                    sum(o.n_episodes for o in outcomes if o.group == g)) for g in sorted(set(groups.tolist()))])),
        "false_alarm_offsets_s": [x for o in outcomes for x in o.false_alarm_offsets_s],
    })
    pooled.pop("latencies_s", None)
    return pooled, draws


def outcomes_for(cache, alerts_by_sid, pre=0.0, post=0.0):
    return [outcome(cache, sid, alerts_by_sid[sid], pre, post) for sid in cache.by_id]


def ta_alert_map(cache, chosen, signed=False, refractory=REFRACTORY_S, psi_by_sid=None):
    out = {}
    for s in cache.streams:
        T, theta = chosen[s.group]
        psi = None if psi_by_sid is None else psi_by_sid[s.source_id]
        out[s.source_id] = ta_alerts(cache, s.source_id, T, theta, signed, refractory, psi)
    return out


def gate_alert_map(cache, chosen, probs, refractory=REFRACTORY_S, veto=None):
    out = {}
    for s in cache.streams:
        p = probs[s.source_id]
        if veto is not None:
            T, theta = veto[s.group]
            p = p * (np.abs(cache.psi[s.source_id][T]) >= theta)
        out[s.source_id] = gate_alerts(p, cache.ends[s.source_id], chosen[s.group], refractory)
    return out


def paired_difference(cache, a_out, b_out):
    groups = np.array([o.group for o in a_out], dtype=object)
    exp = np.array([o.exposure_s for o in a_out])
    fa_a = np.array([o.false_alarms for o in a_out])
    fa_b = np.array([o.false_alarms for o in b_out])
    det_a = np.array([o.episodes_detected for o in a_out])
    det_b = np.array([o.episodes_detected for o in b_out])
    eps = np.array([o.n_episodes for o in a_out])
    d_fah, _ = stats.cluster_bootstrap(
        groups, lambda i: 3600.0 * (fa_a[i].sum() - fa_b[i].sum()) / max(1e-12, exp[i].sum()), n_boot=N_BOOT, seed=SEED)
    d_sens, _ = stats.cluster_bootstrap(
        groups, lambda i: (det_a[i].sum() - det_b[i].sum()) / max(1, eps[i].sum()), n_boot=N_BOOT, seed=SEED)
    fewer = d_fah.high < 0 and d_sens.low > -0.10
    worse = d_fah.estimate > 0 and d_sens.estimate < 0
    return {
        "delta_false_alarms_per_hour": d_fah.as_dict(),
        "delta_episode_sensitivity": d_sens.as_dict(),
        "decision": "fewer_false_alarms" if fewer else ("worse_on_both" if worse else "comparable"),
        "rule": "fewer if FA/h-difference CI < 0 and sensitivity-difference lower bound > -0.10",
    }


def rotation_alerts(cache, sid, R, chosen_ta, kind_models, chosen_gate, kind):
    """Rotate one whole stream; return TA psi and learned-detector alerts."""
    s = cache.by_id[sid]
    rot = s.signals.copy()
    rot[:, 0:3] = s.signals[:, 0:3] @ R.T
    rot[:, 3:6] = s.signals[:, 3:6] @ R.T
    rate = vertical_rate(rot, s.fs_hz)
    psi = {T: trailing_turn(rate, s.fs_hz, cache.ends[sid], T) for T in TURN_GRID_S}
    w = cache.windows[sid]
    wr = np.empty_like(w)
    wr[:, :, 0:3] = w[:, :, 0:3] @ R.T
    wr[:, :, 3:6] = w[:, :, 3:6] @ R.T
    model = kind_models[s.group]
    probs = predict_scores(model, extract_features(wr, s.fs_hz)) if kind == FOREST else \
        model.predict_proba(gyro_magnitude_mean(wr))[:, 1]
    return psi, gate_alerts(probs, cache.ends[sid], chosen_gate[s.group])


def clip_properties(cache):
    durations = np.array([s.duration_s for s in cache.streams])
    exposure_total = sum(cache.exposure_s.values())
    near = {}
    for d in (5.0, 10.0):
        covered = 0.0
        for s in cache.streams:
            eps = merge_episodes(s.spins_s(), EPISODE_GAP_S)
            spans = [(a - d, b + DEFAULT_CONFIG.window_seconds + d) for a, b, _ in eps]
            inner = [(a, b + DEFAULT_CONFIG.window_seconds) for a, b, _ in eps]
            t = np.arange(0.0, s.duration_s, 0.05)
            in_exp = ~np.any([(t >= a) & (t <= b) for a, b in inner], axis=0) if inner else np.ones_like(t, bool)
            in_near = np.any([(t >= a) & (t <= b) for a, b in spans], axis=0) if spans else np.zeros_like(t, bool)
            covered += np.sum(in_exp & in_near) * 0.05
        near[f"within_{int(d)}s"] = covered / exposure_total if exposure_total else float("nan")
    onsets = [s.spins_s()[0][0] for s in cache.streams if s.spins_s()]
    return {
        "n_clips": int(durations.size),
        "duration_quantiles_s": {q: float(np.quantile(durations, q / 100)) for q in (0, 25, 50, 75, 100)},
        "n_under_refractory": int(np.sum(durations < REFRACTORY_S)),
        "n_over_refractory": int(np.sum(durations >= REFRACTORY_S)),
        "episodes_per_clip": sorted({cache.episodes[s] for s in cache.by_id}),
        "exposure_hours": exposure_total / 3600.0,
        "exposure_share_near_spin": near,
        "median_first_onset_s": float(np.median(onsets)),
        "resolution_floor_fah": stats.zero_event_upper_bound(exposure_total / 3600.0),
    }


def anatomy(cache, alerts_by_sid, label):
    """Net and total rotation at each alert, split by true detection / false alarm."""
    rows = []
    for s in cache.streams:
        sid = s.source_id
        eps = merge_episodes(s.spins_s(), EPISODE_GAP_S)
        spans = [(a, b + DEFAULT_CONFIG.window_seconds) for a, b, _ in eps]
        for t in alerts_by_sid[sid]:
            i = int(np.argmin(np.abs(cache.ends[sid] - t)))
            true = any(a <= t <= b for a, b in spans)
            rows.append({"true": true, "net": float(abs(cache.psi[sid][DESCRIPTIVE_TURN_S][i])),
                         "total": float(cache.total[sid][DESCRIPTIVE_TURN_S][i])})
    out = {"detector": label, "alerts": rows}
    for key in ("net", "total"):
        for flag, name in ((True, "true"), (False, "false")):
            vals = [r[key] for r in rows if r["true"] is flag]
            out[f"median_{key}_{name}"] = float(np.median(vals)) if vals else float("nan")
    return out


def aligned_traces(cache):
    """|Psi_3| and total rotation around each episode onset, for the figure."""
    traces = []
    for s in cache.streams:
        sp = s.spins_s()
        if not sp:
            continue
        onset = sp[0][0]
        ends = cache.ends[s.source_id]
        traces.append({
            "t": [round(float(x - onset), 2) for x in ends],
            "net": [round(float(abs(v)), 1) for v in cache.psi[s.source_id][DESCRIPTIVE_TURN_S]],
            "total": [round(float(v), 1) for v in cache.total[s.source_id][DESCRIPTIVE_TURN_S]],
        })
    return traces


def git_commit_of(tag):
    try:
        return subprocess.check_output(["git", "rev-list", "-n", "1", tag], text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- #
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--jobs", type=int, default=-1)
    args = parser.parse_args()
    started = time.time()

    print("[1/7] loading and caching streams ...", flush=True)
    data = prepare(args.dataset_dir, DEFAULT_CONFIG)
    cache = Cache(recording_streams(load_recordings(args.dataset_dir)))

    print("[2/7] nested selection: turn angle ...", flush=True)
    ta_chosen = nested_turn_angle(cache)
    ta_signed_chosen = nested_turn_angle(cache, signed=True)

    print("[3/7] nested stream selection: forest and heuristic (pairwise fits) ...", flush=True)
    forest_chosen, forest_probs, forest_models, forest_inner = nested_gate(FOREST, data, cache, args.jobs)
    heur_chosen, heur_probs, heur_models, heur_inner = nested_gate(HEURISTIC, data, cache, args.jobs)

    print("[4/7] fronts and the primary comparison ...", flush=True)
    fronts, outs, draws = {}, {}, {}
    for name, alert_map in (
        ("turn_angle", lambda L: ta_alert_map(cache, ta_chosen[L])),
        ("turn_angle_signed", lambda L: ta_alert_map(cache, ta_signed_chosen[L], signed=True)),
        (FOREST, lambda L: gate_alert_map(cache, forest_chosen[L], forest_probs)),
        (HEURISTIC, lambda L: gate_alert_map(cache, heur_chosen[L], heur_probs)),
    ):
        fronts[name] = {}
        for L in LIMITS_FAH:
            o = outcomes_for(cache, alert_map(L))
            fronts[name][str(L)], d = summarise(cache, o)
            if L == PRIMARY_L:
                outs[name], draws[name] = o, d
        v = fronts[name][str(PRIMARY_L)]
        print(f"      {name:26s} L=10: episodes {v['episodes_detected']}/{v['n_episodes']} "
              f"FA {v['false_alarms']} ({v['false_alarms_per_hour']:.1f}/h)", flush=True)
    primary = paired_difference(cache, outs["turn_angle"], outs[FOREST])
    print(f"      primary: dFA/h {primary['delta_false_alarms_per_hour']} -> {primary['decision']}", flush=True)
    vs_heuristic = paired_difference(cache, outs["turn_angle"], outs[HEURISTIC])

    def policy_counts(chosen):
        c = {}
        for p in chosen.values():
            key = "/".join(str(x) for x in p)
            c[key] = c.get(key, 0) + 1
        return dict(sorted(c.items(), key=lambda kv: -kv[1]))

    print("[5/7] secondary analyses ...", flush=True)
    secondary = {}
    fixed = {g: FIXED_POINT for g in cache.groups}
    secondary["fixed_point_3s_360deg"], _ = summarise(cache, outcomes_for(cache, ta_alert_map(cache, fixed)))
    secondary["fixed_point_3s_360deg_signed"], _ = summarise(
        cache, outcomes_for(cache, ta_alert_map(cache, fixed, signed=True)))

    # TA as a veto on the learned detectors, veto (T, Theta) chosen in the inner folds.
    for name, chosen, probs, inner in ((FOREST, forest_chosen[PRIMARY_L], forest_probs, forest_inner),
                                       (HEURISTIC, heur_chosen[PRIMARY_L], heur_probs, heur_inner)):
        veto = {}
        for g in cache.groups:
            inner_sids = [sid for h in cache.groups if h != g for sid in cache.members[h]]
            rows = []
            for p in itertools.product(TURN_GRID_S, THETA_GRID_DEG):
                per = {}
                for sid in inner_sids:
                    pr = inner[g][sid] * (np.abs(cache.psi[sid][p[0]]) >= p[1])
                    per[sid] = counts(cache, sid, gate_alerts(pr, cache.ends[sid], chosen[g]))
                rows.append(pooled_row(p, per, inner_sids, cache))
            veto[g] = select(rows, PRIMARY_L, ta_tiebreak)["params"]
        secondary[f"veto_on_{name}"], _ = summarise(
            cache, outcomes_for(cache, gate_alert_map(cache, chosen, probs, veto=veto)))
        secondary[f"veto_on_{name}"]["veto_choices"] = policy_counts(veto)

    secondary["refractory"] = {}
    for R in (0.0, 10.0, 30.0, 60.0):
        secondary["refractory"][str(int(R))] = {
            "turn_angle": summarise(cache, outcomes_for(cache, ta_alert_map(cache, ta_chosen[PRIMARY_L], refractory=R)), 200)[0],
            FOREST: summarise(cache, outcomes_for(cache, gate_alert_map(cache, forest_chosen[PRIMARY_L], forest_probs, R)), 200)[0],
        }

    secondary["tolerance"] = {}
    ta_map = ta_alert_map(cache, ta_chosen[PRIMARY_L])
    forest_map = gate_alert_map(cache, forest_chosen[PRIMARY_L], forest_probs)
    for pre, post in itertools.product((0.0, 2.0, 5.0), (0.0, 2.6, 5.0)):
        key = f"pre{pre:g}_post{post:g}"
        secondary["tolerance"][key] = {
            name: {k: v for k, v in summarise_outcomes(outcomes_for(cache, amap, pre, post)).items()
                   if k != "latencies_s"}
            for name, amap in (("turn_angle", ta_map), (FOREST, forest_map))
        }

    # Leave-one-session-out: sessions are the outer unit, groups never cross.
    sessions = sorted({g.split("/")[0] for g in cache.groups})
    loso = {"turn_angle": [], FOREST: []}
    grid = list(itertools.product(TURN_GRID_S, THETA_GRID_DEG))
    per_ta = {p: {sid: counts(cache, sid, ta_alerts(cache, sid, *p)) for sid in cache.by_id} for p in grid}
    for sess in sessions:
        test_sids = [s.source_id for s in cache.streams if s.group.startswith(sess + "/")]
        inner_sids = [sid for sid in cache.by_id if sid not in test_sids]
        p = select([pooled_row(q, per_ta[q], inner_sids, cache) for q in grid], PRIMARY_L, ta_tiebreak)["params"]
        o = [outcome(cache, sid, ta_alerts(cache, sid, *p)) for sid in test_sids]
        loso["turn_angle"].append({"session": sess, "params": p, **{k: v for k, v in summarise_outcomes(o).items()
                                                                     if k != "latencies_s"}})
        # forest: outer model without this session; policy from inner leave-one-session-out
        test_groups = [g for g in cache.groups if g.startswith(sess + "/")]
        others = [x for x in sessions if x != sess]
        inner_probs = {}
        for h in others:
            hg = [g for g in cache.groups if g.startswith(h + "/")]
            scores, _ = _excluding(FOREST, data, cache, tuple(test_groups + hg), hg)
            inner_probs.update(scores)
        gate_grid = [(t, k, n) for t in FOREST_THRESHOLDS for k, n in SWEEP_POLICIES]
        pol = select(_inner_gate_rows(FOREST, cache, inner_probs, inner_sids, gate_grid), PRIMARY_L,
                     gate_tiebreak)["params"]
        scores, _ = _excluding(FOREST, data, cache, tuple(test_groups), test_groups)
        o = [outcome(cache, sid, gate_alerts(scores[sid], cache.ends[sid], pol)) for sid in test_sids]
        loso[FOREST].append({"session": sess, "params": list(pol), **{k: v for k, v in summarise_outcomes(o).items()
                                                                       if k != "latencies_s"}})
    secondary["leave_one_session_out"] = loso

    print("[6/7] rotation and sensor-range robustness on streams ...", flush=True)
    rotations = {"x90": axis_rotation(0, np.array([np.pi / 2]))[0],
                 "y90": axis_rotation(1, np.array([np.pi / 2]))[0],
                 "z90": axis_rotation(2, np.array([np.pi / 2]))[0]}
    for i, R in enumerate(random_rotations(20, np.random.default_rng(SEED))):
        rotations[f"random{i:02d}"] = R
    rot = {}
    max_psi_change = 0.0
    for label, R in rotations.items():
        ta_m, fo_m, he_m = {}, {}, {}
        for s in cache.streams:
            psi, fo_m[s.source_id] = rotation_alerts(cache, s.source_id, R, ta_chosen[PRIMARY_L],
                                                     forest_models, forest_chosen[PRIMARY_L], FOREST)
            _, he_m[s.source_id] = rotation_alerts(cache, s.source_id, R, ta_chosen[PRIMARY_L],
                                                   heur_models, heur_chosen[PRIMARY_L], HEURISTIC)
            for T in TURN_GRID_S:
                max_psi_change = max(max_psi_change, float(np.max(np.abs(psi[T] - cache.psi[s.source_id][T]),
                                                                  initial=0.0)))
            T, theta = ta_chosen[PRIMARY_L][s.group]
            ta_m[s.source_id] = TurnAngleDetector(T, theta).alerts(psi, cache.ends[s.source_id])
        rot[label] = {name: {k: v for k, v in summarise_outcomes(outcomes_for(cache, m)).items() if k != "latencies_s"}
                      for name, m in (("turn_angle", ta_m), (FOREST, fo_m), (HEURISTIC, he_m))}
    secondary["rotation"] = {"by_rotation": rot, "max_abs_psi_change_deg": max_psi_change}

    clip250 = {}
    psi250 = {}
    for s in cache.streams:
        sig = s.signals.copy()
        sig[:, 3:6] = np.clip(sig[:, 3:6], -250.0, 250.0)
        rate = vertical_rate(sig, s.fs_hz)
        psi250[s.source_id] = {T: trailing_turn(rate, s.fs_hz, cache.ends[s.source_id], T) for T in TURN_GRID_S}
        w = cache.windows[s.source_id].copy()
        w[:, :, 3:6] = np.clip(w[:, :, 3:6], -250.0, 250.0)
        p = predict_scores(forest_models[s.group], extract_features(w, s.fs_hz))
        clip250[s.source_id] = gate_alerts(p, cache.ends[s.source_id], forest_chosen[PRIMARY_L][s.group])
    secondary["gyro_clip_250dps"] = {
        "turn_angle": {k: v for k, v in summarise_outcomes(outcomes_for(
            cache, ta_alert_map(cache, ta_chosen[PRIMARY_L], psi_by_sid=psi250))).items() if k != "latencies_s"},
        FOREST: {k: v for k, v in summarise_outcomes(outcomes_for(cache, clip250)).items() if k != "latencies_s"},
    }

    print("[7/7] anatomy, clip properties and writing ...", flush=True)
    sessions_rate = {}
    for name, o in (("turn_angle", outs["turn_angle"]), (FOREST, outs[FOREST])):
        sessions_rate[name] = {}
        for sess in sessions:
            sel = [x for x in o if x.group.startswith(sess + "/")]
            fa = sum(x.false_alarms for x in sel)
            ex = sum(x.exposure_s for x in sel) / 3600.0
            sessions_rate[name][sess] = {"false_alarms": fa, "exposure_hours": ex,
                                         "false_alarms_per_hour": fa / ex if ex else float("nan")}

    rng = np.random.default_rng(SEED)
    keep = lambda d: [float(x) for x in rng.choice(d[np.isfinite(d)], size=500, replace=False)]  # noqa: E731
    result = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "analysis_plan": {"tag": PLAN_TAG, "commit": git_commit_of(PLAN_TAG), "doc": "docs/12-analysis-plan.md"},
        "design": {
            "turn_grid_s": TURN_GRID_S, "theta_grid_deg": THETA_GRID_DEG, "limits_fah": LIMITS_FAH,
            "primary_limit_fah": PRIMARY_L, "refractory_s": REFRACTORY_S, "episode_gap_s": EPISODE_GAP_S,
            "gravity_span_s": 1.0, "forest_thresholds": FOREST_THRESHOLDS,
            "heuristic_thresholds": HEURISTIC_THRESHOLDS, "policies": SWEEP_POLICIES, "n_boot": N_BOOT,
            "seed": SEED, "forest_model": FOREST,
        },
        "fronts": fronts,
        "selections": {
            "turn_angle": {str(L): policy_counts(ta_chosen[L]) for L in LIMITS_FAH},
            "turn_angle_signed": {str(L): policy_counts(ta_signed_chosen[L]) for L in LIMITS_FAH},
            FOREST: {str(L): policy_counts(forest_chosen[L]) for L in LIMITS_FAH},
            HEURISTIC: {str(L): policy_counts(heur_chosen[L]) for L in LIMITS_FAH},
        },
        "primary_comparison": primary,
        "turn_angle_vs_heuristic": vs_heuristic,
        "secondary": secondary,
        "per_session_rates": sessions_rate,
        "clips": clip_properties(cache),
        "anatomy": {name: anatomy(cache, amap, name) for name, amap in (
            ("turn_angle", ta_map), (FOREST, forest_map),
            (HEURISTIC, gate_alert_map(cache, heur_chosen[PRIMARY_L], heur_probs)))},
        "aligned_traces": aligned_traces(cache),
        "bootstrap": {"p_detect_draws": {"turn_angle": keep(draws["turn_angle"]), "forest": keep(draws[FOREST])},
                      "note": "500 of the 2,000 cluster-bootstrap draws of episode sensitivity at L = 10"},
        "runtime_seconds": round(time.time() - started, 1),
    }
    out = args.artifact_dir / "turn_angle.json"
    out.write_text(json.dumps(to_jsonable(result), indent=1) + "\n")
    print(f"wrote {out} in {result['runtime_seconds']} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

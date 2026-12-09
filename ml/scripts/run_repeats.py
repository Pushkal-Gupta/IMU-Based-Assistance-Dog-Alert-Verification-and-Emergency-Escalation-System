#!/usr/bin/env python3
"""Post hoc repeatability of the turn-angle vs forest comparison.

The pre-specified analysis (``run_turn_angle.py`` -> ``turn_angle.json``) is
run once, with the forest trained at ``config.random_state = 42`` and the
cluster bootstrap at seed 0.  The turn-angle detector is deterministic, so the
only sources of run-to-run variation are those two seeds.  This script
re-runs each of them and reports *every* run; it does not change the primary
result, and nothing here is confirmatory.

1. Forest training seed: for each seed the full nested pairwise-excluded
   stream selection for the forest is re-fitted (32 pair models plus the
   outer models), the fronts at L = 20, 10, 5 FA/h are re-scored, and the
   primary paired comparison TA - forest at L = 10 is recomputed with the
   plan's bootstrap (2,000 resamples, seed 0) and decision rule.
2. Bootstrap seed: the published comparison (forest seed 42) with bootstrap
   seeds 0..19, to show how far the CI bounds move with the resampling alone.

Before either, seed 42 is re-run and checked against ``turn_angle.json``, so
a drift in the pipeline cannot pass as seed variation.

Writes ``ml/artifacts/repeats.json``.

    python ml/scripts/run_repeats.py
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
import warnings
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from canine_alert import stats  # noqa: E402
from canine_alert.config import DEFAULT_ARTIFACT_DIR, DEFAULT_CONFIG, DEFAULT_DATASET_DIR  # noqa: E402
from canine_alert.dataset import load_recordings  # noqa: E402
from canine_alert.evaluate import prepare  # noqa: E402
from canine_alert.streaming import recording_streams, summarise_outcomes  # noqa: E402

import run_turn_angle as rt  # noqa: E402
from run_experiments import to_jsonable  # noqa: E402

warnings.filterwarnings("ignore", category=FutureWarning)

LABEL = "post hoc repeatability analysis"
#: Declared before running; seed 42 (the published one) is the reproduction
#: check, not one of the repeats.
FOREST_SEEDS = tuple(range(10))
BOOTSTRAP_SEEDS = tuple(range(20))
PUBLISHED_FOREST_SEED = DEFAULT_CONFIG.random_state


def paired_ci(a_out, b_out, seed):
    """``rt.paired_difference`` with the bootstrap seed as a parameter.

    Same statistics, same resampling, same decision rule; at seed = rt.SEED it
    must equal ``rt.paired_difference`` exactly (checked in ``main``).
    """
    groups = np.array([o.group for o in a_out], dtype=object)
    exp = np.array([o.exposure_s for o in a_out])
    fa_a, fa_b = (np.array([o.false_alarms for o in x]) for x in (a_out, b_out))
    det_a, det_b = (np.array([o.episodes_detected for o in x]) for x in (a_out, b_out))
    eps = np.array([o.n_episodes for o in a_out])
    d_fah, _ = stats.cluster_bootstrap(
        groups, lambda i: 3600.0 * (fa_a[i].sum() - fa_b[i].sum()) / max(1e-12, exp[i].sum()),
        n_boot=rt.N_BOOT, seed=seed)
    d_sens, _ = stats.cluster_bootstrap(
        groups, lambda i: (det_a[i].sum() - det_b[i].sum()) / max(1, eps[i].sum()), n_boot=rt.N_BOOT, seed=seed)
    fewer = d_fah.high < 0 and d_sens.low > -0.10
    worse = d_fah.estimate > 0 and d_sens.estimate < 0
    return {
        "delta_false_alarms_per_hour": d_fah.as_dict(),
        "delta_episode_sensitivity": d_sens.as_dict(),
        "decision": "fewer_false_alarms" if fewer else ("worse_on_both" if worse else "comparable"),
    }


def forest_run(data, cache, seed, ta_out, jobs):
    """Full nested forest selection at one training seed, its fronts and the primary comparison."""
    d = dataclasses.replace(data, config=dataclasses.replace(data.config, random_state=seed))
    t0 = time.time()
    chosen, probs, _, _ = rt.nested_gate(rt.FOREST, d, cache, jobs)
    fronts, primary_out = {}, None
    for L in rt.LIMITS_FAH:
        o = rt.outcomes_for(cache, rt.gate_alert_map(cache, chosen[L], probs))
        v = summarise_outcomes(o)
        fronts[str(L)] = {k: v[k] for k in ("episodes_detected", "n_episodes", "episode_sensitivity",
                                            "false_alarms", "false_alarms_per_hour", "exposure_hours")}
        fronts[str(L)]["selections"] = rt._counts_by(chosen[L])
        if L == rt.PRIMARY_L:
            primary_out = o
    return {"forest_seed": seed, "fronts": fronts, "primary_comparison": paired_ci(ta_out, primary_out, rt.SEED),
            "seconds": round(time.time() - t0, 1)}, primary_out


def spread(values):
    a = np.asarray(values, dtype=float)
    return {"min": float(a.min()), "median": float(np.median(a)), "max": float(a.max()),
            "mean": float(a.mean()), "sd": float(a.std(ddof=1)) if a.size > 1 else 0.0, "n": int(a.size)}


def decision_counts(runs):
    out = {"fewer_false_alarms": 0, "comparable": 0, "worse_on_both": 0}
    for r in runs:
        out[r["decision"]] += 1
    return out


def comparison_summary(comparisons):
    out = {}
    for key in ("delta_false_alarms_per_hour", "delta_episode_sensitivity"):
        out[key] = {b: spread([c[key][b] for c in comparisons]) for b in ("estimate", "low", "high")}
    out["decisions"] = decision_counts(comparisons)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--jobs", type=int, default=-1)
    parser.add_argument("--forest-seeds", type=int, nargs="*", default=list(FOREST_SEEDS))
    args = parser.parse_args()
    started = time.time()

    print("[1/4] loading and caching streams ...", flush=True)
    data = prepare(args.dataset_dir, DEFAULT_CONFIG)
    cache = rt.Cache(recording_streams(load_recordings(args.dataset_dir)))
    ta_chosen = rt.nested_turn_angle(cache)
    ta_out = rt.outcomes_for(cache, rt.ta_alert_map(cache, ta_chosen[rt.PRIMARY_L]))

    print(f"[2/4] reproduction check: forest seed {PUBLISHED_FOREST_SEED} ...", flush=True)
    published = json.loads((args.artifact_dir / "turn_angle.json").read_text())
    ref, ref_out = forest_run(data, cache, PUBLISHED_FOREST_SEED, ta_out, args.jobs)
    ref_primary_plan = rt.paired_difference(cache, ta_out, ref_out)
    keys = ("episodes_detected", "false_alarms")
    fronts_match = all(ref["fronts"][L][k] == published["fronts"][rt.FOREST][L][k]
                       for L in ref["fronts"] for k in keys)
    primary_match = all(
        np.isclose(ref["primary_comparison"][m][b], published["primary_comparison"][m][b])
        for m in ("delta_false_alarms_per_hour", "delta_episode_sensitivity") for b in ("estimate", "low", "high")
    ) and ref["primary_comparison"]["decision"] == published["primary_comparison"]["decision"]
    helper_matches_plan = all(
        ref["primary_comparison"][m] == ref_primary_plan[m]
        for m in ("delta_false_alarms_per_hour", "delta_episode_sensitivity", "decision"))
    print(f"      fronts match: {fronts_match}  primary match: {primary_match}  "
          f"helper == plan: {helper_matches_plan}  ({ref['seconds']} s)", flush=True)
    if not (fronts_match and primary_match and helper_matches_plan):
        raise SystemExit("seed 42 does not reproduce turn_angle.json; not reporting repeats over a drifted pipeline")

    print(f"[3/4] forest training seeds {args.forest_seeds} ...", flush=True)
    runs = []
    for seed in args.forest_seeds:
        r, _ = forest_run(data, cache, seed, ta_out, args.jobs)
        runs.append(r)
        f = r["fronts"]
        c = r["primary_comparison"]
        print(f"      seed {seed:3d}: " + "  ".join(
            f"L={L}: {f[L]['episodes_detected']}/{f[L]['false_alarms']}FA" for L in f)
            + f"  dFA/h {c['delta_false_alarms_per_hour']['estimate']:+.2f} "
              f"[{c['delta_false_alarms_per_hour']['low']:+.2f}, {c['delta_false_alarms_per_hour']['high']:+.2f}]"
              f"  dSens {c['delta_episode_sensitivity']['estimate']:+.3f} "
              f"[{c['delta_episode_sensitivity']['low']:+.3f}, {c['delta_episode_sensitivity']['high']:+.3f}]"
              f"  {c['decision']}  ({r['seconds']} s)", flush=True)

    print(f"[4/4] bootstrap seeds {BOOTSTRAP_SEEDS[0]}..{BOOTSTRAP_SEEDS[-1]} on the published comparison ...",
          flush=True)
    boots = [dict(paired_ci(ta_out, ref_out, s), bootstrap_seed=s) for s in BOOTSTRAP_SEEDS]

    ta_fronts = {}
    for L in rt.LIMITS_FAH:
        v = summarise_outcomes(rt.outcomes_for(cache, rt.ta_alert_map(cache, ta_chosen[L])))
        ta_fronts[str(L)] = {k: v[k] for k in ("episodes_detected", "n_episodes", "false_alarms",
                                               "false_alarms_per_hour")}

    result = {
        "label": LABEL,
        "note": ("Added after the pre-specified analysis; turn_angle.json and its primary result are unchanged. "
                 "Every seed run is reported; none is selected or dropped. Seeds were fixed before running."),
        "design": {
            "label": LABEL,
            "forest_model": rt.FOREST,
            "forest_seeds": list(args.forest_seeds),
            "published_forest_seed": PUBLISHED_FOREST_SEED,
            "bootstrap_seeds": list(BOOTSTRAP_SEEDS),
            "primary_bootstrap_seed": rt.SEED,
            "n_boot": rt.N_BOOT,
            "limits_fah": rt.LIMITS_FAH,
            "primary_limit_fah": rt.PRIMARY_L,
            "what_varies": ("forest block: RandomForestClassifier random_state for every pair and outer model of "
                            "the nested stream selection (TA and bootstrap seed fixed); bootstrap block: cluster-"
                            "bootstrap seed only (forest seed 42, TA fixed)"),
            "decision_rule": "fewer if FA/h-difference CI < 0 and sensitivity-difference lower bound > -0.10; "
                             "worse_on_both if both point estimates favour the forest; else comparable",
        },
        "reproduction_check": {
            "label": LABEL, "forest_seed": PUBLISHED_FOREST_SEED, "fronts_match_turn_angle_json": fronts_match,
            "primary_match_turn_angle_json": primary_match, "seeded_helper_equals_plan_function": helper_matches_plan,
            "run": ref,
        },
        "turn_angle_fronts": {"label": LABEL, "note": "deterministic; identical in every run", "fronts": ta_fronts},
        "forest_seed_repeats": {
            "label": LABEL,
            "runs": runs,
            "summary": {
                "fronts": {L: {k: spread([r["fronts"][L][k] for r in runs])
                               for k in ("episodes_detected", "false_alarms", "false_alarms_per_hour")}
                           for L in map(str, rt.LIMITS_FAH)},
                "primary_comparison": comparison_summary([r["primary_comparison"] for r in runs]),
            },
        },
        "bootstrap_seed_repeats": {
            "label": LABEL,
            "forest_seed": PUBLISHED_FOREST_SEED,
            "runs": boots,
            "summary": comparison_summary(boots),
        },
        "runtime_seconds": None,
    }
    result["runtime_seconds"] = round(time.time() - started, 1)
    out = args.artifact_dir / "repeats.json"
    out.write_text(json.dumps(to_jsonable(result), indent=1) + "\n")
    s = result["forest_seed_repeats"]["summary"]["primary_comparison"]["decisions"]
    b = result["bootstrap_seed_repeats"]["summary"]["decisions"]
    print(f"      forest-seed decisions {s}; bootstrap-seed decisions {b}")
    print(f"wrote {out} in {result['runtime_seconds']} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

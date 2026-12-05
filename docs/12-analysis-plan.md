# 12 — Pre-specified analysis plan: turn-angle detector (v1)

This plan was written, committed and tagged `analysis-plan-v1` **before** the
evaluation code for the turn-angle detector was run on the dataset. The paper
cites the tag. Anything not listed under "Primary" is descriptive.

## Disclosure of prior looks at the data

During review, an exploratory probe scanned a rotation-about-gravity rule on
all 78 recordings:

- windows T in {3, 4, 6} s and thresholds Θ in {0, …, 630}°;
- a non-causal (centred) gravity estimate;
- the old stream scorer.

The probe's best point (T = 3 s, Θ = 360°) is therefore post hoc. It appears
below only as a labelled descriptive secondary, never as the primary result.
The signed (clockwise-only) variant was also seen in that probe and is
secondary for the same reason.

## Primary scorer (S*)

Spins are merged into alert episodes with a **fixed 60 s gap**, independent of
the refractory period R. Each episode's span is

    [first_onset − τ_pre, last_offset + W + τ_post],

with W the window length (2.6 s) and, for the primary result,
τ_pre = τ_post = 0.

- The first alert inside a span is a **detection**.
- Later alerts in the same span are **duplicates**, reported separately and
  not counted as false alarms.
- Alerts outside every span are **false alarms**.
- **Exposure** is the recording duration minus the union of spans.

False alarms, detections and exposure are all judged against the same spans.

## Turn-angle detector (TA)

- ĝ(t): the normalised **causal trailing 1.0 s mean** of the accelerometer.
  The 1.0 s span is fixed and is not tuned.
- ω_v(t) = **ω**(t) · ĝ(t), with the gyroscope in °/s as recorded (the
  source sensor clips at ±500 °/s).
- Ψ_T(t) = ∫ ω_v over the trailing T seconds, evaluated at each stride end
  (every 67 samples, as for the window classifiers).
- The detector fires when |Ψ_T| ≥ Θ. It then holds a refractory period
  R = 60 s, with the same gate semantics as the shipped K-of-N gate run as a
  1-of-1 vote.

## Primary estimate

Nested leave-one-group-out over the recording groups. For each outer group,
choose (T, Θ) from the grid

    T ∈ {2, 3, 4, 5} s  ×  Θ ∈ {180, 270, 360, 450, 540}°

to maximise inner episode sensitivity, subject to inner stream FA/h ≤ L.

- Ties go to fewer inner false alarms, then larger Θ, then shorter T.
- If no grid point meets L, take the point with the fewest inner false alarms
  (same tie-breaks).

The front is reported for L ∈ {20, 10, 5} FA/h. **The primary point is
L = 10 FA/h.**

## Primary comparison (the only confirmatory test)

TA against the published random-forest pipeline, both nested at L = 10. The
forest's gate policy (θ, K, N) is selected on inner-fold **stream** FA/h
under the same rule.

The endpoint is the paired **cluster-bootstrap** difference (2,000 resamples
of recording groups, seed 0) in:

1. FA/h (TA − forest);
2. episode sensitivity (TA − forest).

## Decision rule for the wording

- The paper may say TA has **"fewer false alarms"** only if both hold: the 95%
  CI of the FA/h difference lies entirely below 0, and the lower 95% bound of
  the sensitivity difference is above −0.10.
- Otherwise it says "comparable sensitivity and false-alarm rate, with no
  learned weights and rotation invariance by construction".
- If TA is worse than the forest on both axes, the paper reports this as a
  negative finding and uses the fallback title.

## Secondary analyses (descriptive, no hypothesis tests)

- The fixed physical point T = 3 s, Θ = 360° ("one full revolution"; disclosed
  as seen in the probe).
- The signed (clockwise) variant.
- TA used as a veto on the forest and on the gyroscope-magnitude heuristic.
- The refractory period R ∈ {0, 10, 30} s.
- Tolerance grid τ_pre ∈ {0, 2, 5} s × τ_post ∈ {0, 2.6, 5} s.
- Leave-one-session-out (3 folds; per-fold values, no pooled CI).
- Rotation invariance: whole streams rotated 90° about x, y and z, plus 20
  random rotations (seed 0).
- A gyroscope clip at ±250 °/s (the MPU default full-scale scenario).
- The curated-selected forest, as published.

## Statistics reported alongside

- Cluster-bootstrap and negative-binomial intervals for FA/h, Pearson
  dispersion φ, and per-session rates.
- The **resolution floor**: the one-sided 95% upper bound for zero observed
  false alarms, 3 / exposure-hours.
- The exposure needed to demonstrate a rate r at zero observed false alarms:
  3 / r hours.

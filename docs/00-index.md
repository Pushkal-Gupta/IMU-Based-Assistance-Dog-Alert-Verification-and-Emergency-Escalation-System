# Documentation index

## Reading order

**If you have five minutes** — the [root README](../README.md), then
[§3 Results](07-evaluation.md#3-results-at-a-glance).

**If you want to run or modify the code** — start at
[10-developer-guide.md](10-developer-guide.md) and go nowhere else until
something in it sends you elsewhere.

**If you are reviewing the research** — read the manuscript
(`paper/build/main.pdf`, built by `make paper`) and
[11-research.md](11-research.md); the paper supersedes the single-level
numbers in 07 where they differ.

**If you are reviewing the work** — read in this order:

1. [01-project-report.md](01-project-report.md) — the full report: problem,
   related work, method, results, discussion, conclusion.
2. [09-limitations.md](09-limitations.md) — read this *before* the results, not
   after. It says what the numbers do not support.
3. [07-evaluation.md](07-evaluation.md) — every measurement, with its protocol.
4. [08-literature.md](08-literature.md) — related work and the precise scope of
   the novelty claim.

**If you are building on the design** —
[02-architecture.md](02-architecture.md) →
[03-detection-pipeline.md](03-detection-pipeline.md) →
[04-escalation-protocol.md](04-escalation-protocol.md) →
[05-hardware.md](05-hardware.md) → [06-api.md](06-api.md).

## Document map

| # | Document | Answers |
|---|---|---|
| 01 | [Technical report](01-project-report.md) | What was built and why, end to end |
| 02 | [Architecture](02-architecture.md) | Why the escalation runs on the phone; how the three nodes divide the work; extension points |
| 03 | [Detection pipeline](03-detection-pipeline.md) | Windowing, the 159 features, selection, the four models, the verification gate |
| 04 | [Escalation protocol](04-escalation-protocol.md) | The state machine, its timers, and every failure mode it handles |
| 05 | [Hardware](05-hardware.md) | Components, wiring, pin map, power budget, cost |
| 06 | [REST API](06-api.md) | The contract between relay, backend and dashboard |
| 07 | [Evaluation](07-evaluation.md) | Protocols, results, the external benchmark, and where we deviate from the source study |
| 08 | [Related work](08-literature.md) | Five research areas, an annotated bibliography, and the precise novelty claim |
| 09 | [Limitations](09-limitations.md) | What is not validated, and what would have to change |
| 10 | [Developer guide](10-developer-guide.md) | Setup, repository tour, recipes, extension points, testing, debugging, performance |
| 11 | [Research programme](11-research.md) | The paper in `paper/`: what each analysis is, how to regenerate it, what it changed |
| 13 | [Hazards](13-hazards.md) | ISO 14971-style hazard table: what can hurt someone, what controls it, what is still open ([CSV](hazards.csv)) |

## Where the numbers come from

No figure in this documentation is transcribed by hand. Everything traces to a
generated artifact:

| Artifact | Produced by | Consumed by |
|---|---|---|
| `ml/artifacts/results.json` | `ml/scripts/run_experiments.py` | docs 01, 03, 07 |
| `ml/artifacts/dataset_summary.json` | same | docs 03, 07 |
| `ml/artifacts/firmware_export.json` | `ml/scripts/export_firmware_model.py` | docs 03, 05 |
| `docs/figures/*.png` | `ml/scripts/make_figures.py` | docs 01, 07 |
| `firmware/collar/src/model.h` | `ml/scripts/export_firmware_model.py` | the firmware itself |
| `firmware/test/esp32_cycles.json` | `tools/esp32_cycle_estimate.py` (estimate, not a measurement) | doc 05 |

To regenerate everything:

```bash
make artifacts
```

## Conventions

- **"the paper"** always means Brady et al., *Animals* 2025, 15, 3081.
- **"the dataset"** always means the figshare release accompanying it.
- **"ours"** marks a contribution not present in that work.
- Time values in the escalation layer are **monotonic seconds**, not wall-clock;
  see [04-escalation-protocol.md §2](04-escalation-protocol.md#2-time).

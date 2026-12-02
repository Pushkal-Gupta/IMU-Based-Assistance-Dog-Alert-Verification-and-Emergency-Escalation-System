# AGENTS.md

## Project

Research prototype: an ESP32 collar detects a seizure-alert dog's spin from IMU data, a
K-of-N gate verifies it, and a relay on the owner's phone escalates owner → caregiver →
emergency contact. The escalation ladder is the safety path and the core contribution;
it is formally modelled in TLA⁺. Not a medical device.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate   # the Makefile prefers .venv/bin/python
pip install -r requirements.txt                       # requirements-lock.txt pins exact versions
```

Also needed for some targets: a C99 compiler (firmware tests), Java 11+ (`make formal`),
Maven + JDK 17 (`backend/`), Node.js 20.19+ (`frontend/`).

## Commands

```bash
make test               # test-ml + test-escalation + test-gateway + test-firmware
make test-escalation    # python -m pytest escalation/tests -q
make test-ml            # python -m pytest ml/tests -q (slowest suite)
make test-gateway       # python -m pytest gateway/tests -q
make test-firmware      # make -C firmware/test run (C vs Python on real windows)
make properties         # HYPOTHESIS_PROFILE=thorough pytest escalation/tests/test_properties.py
make formal             # TLC over formal/Escalation.tla -> formal/results.json (downloads jar)
make artifacts          # experiments -> export model.h -> vectors -> figures, in order
make replay             # python gateway/replay.py --scenario asleep
make demo               # tools/devserver.py + seed_demo.py on port 8080
python -m pytest escalation/tests -q -k ack           # focused run
mvn -f backend/pom.xml package                        # Java backend, not built by make
cd frontend && npm install && npm run build           # React/Vite console
```

## Layout

- `escalation/`: state machine (`engine.py`, `model.py`, `notify.py`); stdlib only, no I/O.
- `escalation/tests/`: one test per failure mode; `test_properties.py` checks TLA⁺ invariants.
- `escalation/sim/`: Monte-Carlo simulation -> `escalation/artifacts/simulation.json`.
- `formal/`: `Escalation.tla` and `run_tlc.py`; `results.json` is generated.
- `gateway/`: relay (`relay.py`), replay harness (`replay.py`), backend client. Stdlib only.
- `ml/canine_alert/`: dataset, features, models, gate (`verification.py`), export; `config.py` holds every tunable.
- `ml/scripts/`: experiments, export, vectors, figures, research analyses.
- `firmware/collar/src/`: portable C core; `model.h` is generated.
- `firmware/test/`: host tests and benchmarks of the C core.
- `backend/`: Jakarta EE backend and `EscalationWatchdog.java`.
- `tools/`: stdlib dev server (same REST contract as `backend/`) and demo seeder.
- `dashboard/`, `frontend/`: static console and its React/Vite version.
- `paper/`: MDPI Sensors manuscript; `generated/` and `supplementary/` are generated.
- `docs/`: start at `00-index.md`; `10-developer-guide.md` is the full guide.
- `spinning_dataset/`: figshare dataset, 78 `.pkl` files.

## Conventions

- Python >= 3.10 (`X | None` syntax). Python is `snake_case`; C is `ca_`-prefixed; Java
  mirrors the Python domain types field for field. Rename a domain concept in all three.
- Comments and docstrings explain why, especially where the obvious implementation is wrong.
- Tests are named after the failure they prevent.
- Third-party packages only in the ML layer. `escalation/`, `gateway/`, `tools/` are stdlib only.

## Rules / don't

- Do not change escalation behaviour without an issue. If you do change it, keep
  `engine.py`, its tests, `test_properties.py`, `formal/Escalation.tla`,
  `EscalationWatchdog.java` and `docs/04-escalation-protocol.md` consistent, then run
  `make test`, `make properties` and `make formal`.
- Never call `time.time()` in `escalation/`; timers use the injected monotonic clock.
- Alert ids derive from the episode, not arrival time. Notification is at most once per
  channel per alert. Failure escalates, it does not stall.
- The relay owns the ladder; the backend only records it. Do not add an endpoint that
  acknowledges, escalates or resolves an alert.
- `ml/canine_alert/features.py` and `firmware/collar/src/ca_features.c` must agree; use
  two-pass moments in C.
- Fit feature selection inside each CV fold, never on the full dataset.
- Never hand-edit `firmware/collar/src/model.h`, `ml/artifacts/*.json`, `docs/figures/`,
  `formal/results.json`, `paper/generated/` or `paper/supplementary/`. Regenerate them.
- `make test-firmware` rewrites `firmware/test/parity.log` (committed, read by the paper).
  Only commit it if the parity result changed, and say so.
- API changes go into `tools/devserver.py`, `backend/.../AlertResource.java` and
  `docs/06-api.md` together.
- Never commit `gateway/relay_config.json` (real phone numbers). Do not edit `spinning_dataset/` or `paper/`.

## Before you finish

```bash
make test
make properties     # if escalation/ changed
make formal         # if escalation behaviour or formal/ changed (needs Java)
python gateway/replay.py --scenario asleep
git status          # no relay_config.json, no stray parity.log or artifact churn
```

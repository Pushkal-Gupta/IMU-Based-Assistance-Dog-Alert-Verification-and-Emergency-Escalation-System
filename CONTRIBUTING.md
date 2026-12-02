# Contributing

This repo is a research prototype of a collar for seizure-alert assistance dogs: it detects
the dog's trained alert from IMU data, verifies it, and escalates from owner to caregiver
to emergency contact if the owner cannot respond. It is not a medical device, and nothing
in a contribution should suggest it can be relied on as one.

## What is welcome

- **Bug fixes**, each with a test named after the failure it prevents
  (`test_unreachable_caregiver_still_escalates`, not `test_engine_3`).
- **Notification channels**: implement `Notifier.send()` in `escalation/notify.py`.
- **Firmware**: fixes to the portable C core in `firmware/collar/src/`, and reports from
  running it on real ESP32 hardware (see `LOCAL_HARDWARE_SETUP.md`).
- **Backend**: `backend/` (Jakarta EE) has never been built in this repo. A report of
  `mvn -f backend/pom.xml package` succeeding or failing is useful on its own.
- **Dashboard and frontend** fixes in `dashboard/` and `frontend/`.
- **Documentation** where a doc disagrees with the code or with a generated artifact.

## Open an issue first for

- **Any change to the escalation protocol**: states, transitions, timers, who gets paged
  when, the relay ladder or the backend watchdog. This is the safety path. See
  "Changing escalation" below.
- **The REST contract**, which `tools/devserver.py`, `backend/` and `docs/06-api.md`
  must all implement identically.
- Anything that changes a reported number: `ml/artifacts/*.json`,
  `escalation/artifacts/simulation.json`, `formal/results.json`,
  `firmware/test/parity.log`.
- Anything under `paper/` (the manuscript, its generated numbers and supplementary files).
- A new third-party dependency, and large refactors.

## Setup

You need Python 3.10 or newer. A C99 compiler is needed for the firmware tests, Java 11+
for model checking, Maven and JDK 17 for `backend/`, and Node.js 20.19+ for `frontend/`.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt          # or requirements-lock.txt for the exact versions
```

`spinning_dataset/` holds the figshare release (78 `.pkl` files). If your checkout lacks
it, download [figshare 30022441](https://doi.org/10.6084/m9.figshare.30022441) and unpack
it there. Tests that need it skip when it is absent.

## Checks

```bash
make test                     # ML, escalation and relay pytest suites, plus C/Python firmware parity
make properties               # 10k-example property tests of the engine against the TLA+ invariants
make formal                   # TLC model checking; downloads formal/tla2tools.jar, needs Java
python gateway/replay.py --scenario asleep   # end to end on a real recording
make demo                     # dev backend + seeded history at http://localhost:8080/
```

Single suites: `make test-ml`, `make test-escalation`, `make test-gateway`,
`make test-firmware`. For the frontend, `npm install` and `npm run build` in `frontend/`.
`make help` lists every target.

## Changing escalation

The escalation logic exists in several places that must agree:

- `escalation/engine.py` and `escalation/tests/`. The README for that package says the
  suite is the specification.
- `formal/Escalation.tla`, the TLA⁺ model of the ladder and the backend watchdog.
- `escalation/tests/test_properties.py`, which checks the engine against the TLA⁺
  invariants. A counterexample there means the code and the model disagree.
- `backend/.../EscalationWatchdog.java`, which mirrors the Python transitions.
- `docs/04-escalation-protocol.md`, which is written from the tests.

If you change the ladder's behaviour, update all of these in the same pull request, run
`make test`, `make properties` and `make formal`, and include the TLC result in the PR.
Do not edit `formal/results.json` or `paper/supplementary/FileS1_Escalation.tla` by
hand: `make formal` and `make paper` regenerate them.

## Making a change

1. Fork the repo and create a branch from `main`.
2. Keep the pull request small and focused on one thing.
3. In the description, say what changed, which commands you ran and what they printed,
   and link the issue.

Rules specific to this repo:

- **`escalation/`, `gateway/` and `tools/` use the standard library only.** Do not add a
  third-party import there.
- **`escalation/` performs no I/O and never calls `time.time()`.** The clock and notifier
  are constructor arguments.
- **`features.py` and `firmware/collar/src/ca_features.c` must compute the same thing.**
  Change both, then run `make test-firmware`.
- **Generated files are regenerated, not edited.** `make artifacts` rebuilds
  `ml/artifacts/results.json`, `firmware/collar/src/model.h` and `docs/figures/` in the
  right order. Never hand-edit `model.h`, and never type a number into the docs.
- **Two backends, one contract.** A change to `tools/devserver.py` that alters the API
  needs the same change in `backend/` and `docs/06-api.md`.
- **Never commit `gateway/relay_config.json`.** It holds real phone numbers. Copy it from
  `relay_config.example.json` for local use.
- Do not modify or add files in `spinning_dataset/`.

## Reporting bugs

Open an issue with your OS, Python version (and compiler, JDK or Node version if relevant),
the exact command, and the full output. For an escalation bug, include the
`gateway/replay.py` scenario or the sequence of events that triggers it.

## License

By contributing, you agree that your contributions will be licensed under the same license as
this project (see [LICENSE](LICENSE)).

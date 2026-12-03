# Caregiver backend

Jakarta EE 10 Core Profile + MicroProfile 6.1 on Open Liberty.

## What it is and is not for

The escalation ladder runs **on the owner's phone**, not here. This service is:

- the durable audit log of every alert;
- the caregiver dashboard's data source;
- the watchdog that escalates when a relay stops heartbeating with an alert open.

There is deliberately **no** endpoint to acknowledge, escalate or resolve an
alert. That would create a second authority over the same state machine and a
race between them, where the losing writer is a page that does or does not go
out. The watchdog is the single exception, and it only moves alerts forwards.

## Build and run

```bash
mvn -f backend/pom.xml package
mvn -f backend/pom.xml liberty:dev      # http://localhost:8080
```

## Status: built and tested; not yet run against a live relay

`make backend-test` (or `mvn -f backend/pom.xml test`) compiles the service and
runs 26 tests:

- `EscalationWatchdogTest` covers the watchdog's behaviour case by case. It
  includes the ladder-aware takeover, orphaned alerts after a relay restart,
  concurrent alerts, the ceiling, and relay updates after a takeover.
- `WatchdogConformanceTest` drives the real repository and watchdog with a
  stand-in relay under 12,000 random fault schedules. At every step it checks the
  properties model-checked in `formal/Escalation.tla`. Breaking the watchdog on
  purpose (direct mode, or no orphan check) makes it fail on the property the
  model predicts.

The service has not yet been deployed on Open Liberty or exercised against a
real relay over a network. For a backend you can run today without Java, use
`tools/devserver.py`, which implements the same REST contract on the Python
standard library. Any behavioural difference between the two is a bug in one of
them.

### The watchdog

An open alert is *abandoned* in either of two cases:
- its relay has been silent for longer than
  `escalation.watchdog.relay.timeout.seconds`;
- the relay's latest heartbeat, received after the alert's latest update, no
  longer lists it in `open_alert_ids`. This catches a phone that restarted and
  forgot the alert, since the relay keeps alerts in memory.

In `ladder` mode (the default), the backend then continues the ladder on the
relay's behalf. It pages the caregiver once T1 has elapsed since the alert first
arrived, and the emergency contact once T1 + T2 has. `direct` mode pages the
emergency contact at once. That is how the watchdog was first built, and model
checking showed it skips the caregiver. Separately, no alert stays open beyond
the 600 s ceiling.

A relay update never reopens an alert the backend has closed. The backend also
keeps the alert's first-arrival time and its own pages across relay updates.

## Layout

| Package | Contents |
|---|---|
| `domain` | `AlertRecord`, `AlertState`, `Location`, `Transition`, `NotificationAttempt`, `RelayHeartbeat` — mirroring `escalation/model.py` field for field |
| `service` | `AlertRepository`, `EscalationWatchdog`, `WatchdogScheduler`, `NotificationGateway` |
| `rest` | `AlertResource` (the API), `BackendHealth` (MicroProfile readiness) |
| `config` | JAX-RS application root |

## Known gaps

- **`AlertRepository` is in-memory.** Alert history does not survive a restart.
  An audit log for a safety system must be durable; this is the first thing to
  change. The append-only JSONL store in `tools/devserver.py` is the shape it
  should take.
- **`NotificationGateway.send()` logs.** A real deployment needs an SMS provider
  with delivery receipts.
- Authentication is a single shared static API key.

See [../docs/09-limitations.md](../docs/09-limitations.md) §4.

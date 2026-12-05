# Hazards

An illustrative hazard analysis in ISO 14971 vocabulary: hazard → cause
(sequence of events) → effect (hazardous situation and harm) → risk control →
verification evidence → status. **It is not a regulatory risk management file.**
Severity and probability are not scored. The system is a research prototype and
not a medical device ([09-limitations.md](09-limitations.md)). A machine-readable
copy with the same rows is in [hazards.csv](hazards.csv).

Status means:

- **Mitigated in code**: a risk control is implemented and covered by a host
  test, where one is possible.
- **Untested on hardware**: the firmware part was compiled for the ESP32
  (Arduino-ESP32 3.3.7) but never run. The bench board was returned before these
  changes were made ([05-hardware.md §7](05-hardware.md#7-what-is-estimated-and-what-is-measured)).
- **Open**: no adequate control exists yet.

**Model boundary.** The TLA⁺ model (`formal/Escalation.tla`) and the backend
watchdog cover the relay ↔ backend half of the path only. The collar → relay BLE
hop (H3, H4, H8), the phone OS (H5) and the collar's own behaviour (H6, H7) are
outside it, so "verified" claims apply to H11 alone.

| ID | Hazard | Cause (sequence of events) | Effect (hazardous situation → harm) | Existing risk control | Verification evidence | Status |
|---|---|---|---|---|---|---|
| H1 | Detector misses the dog's trained alert | Classifier and K-of-N gate fail to recognise the spin: dog or behaviour unlike the training set, collar rotated relative to the training orientation, sensor response different from the Shimmer3 | Seizure with no one notified; harm to the person through delayed assistance | Shipped 3-of-3 gate at p ≥ 0.25 chosen for sensitivity under a false-alarm cap; the dog may repeat the alert | Episode sensitivity on continuous recordings and the sensor-transfer simulation (paper); no field data | Open: dominant risk |
| H2 | False alerts at a high rate | Ordinary training-session motion crosses the gate; measured continuous-stream rate is orders of magnitude above the derived requirement | Alarm fatigue: caregiver disengages and a genuine alert is ignored or acknowledged without action | Owner-acknowledgement stage before any caregiver page; 60 s refractory on the collar | Continuous-stream false-alarm rate and the derived false-alarm requirement (paper); Monte-Carlo simulation | Open |
| H3 | Collar-to-relay BLE link down when the gate fires (silent loss) | Dog in a different room from the phone, or body shadowing; earlier firmware counted retransmits while disconnected and abandoned the alert after ~30 s without ever sending it | Alert never leaves the collar while the relay heartbeats normally with no open alert, so neither the ladder nor the backend watchdog can act | Retransmits now counted only when sent over a live link; the alert stays outstanding while disconnected and is sent on reconnection; the buzzer repeats every 10 s after 30 s without an ACK; the relay reconnects with backoff | collar.ino service_outstanding_alert(), compiled for ESP32; gateway/tests/test_collar_link.py (reconnect, ladder keeps running while disconnected); not in the TLA+ model | Mitigated in code; untested on hardware |
| H4 | No supervision of the collar (loss of monitoring is not annunciated) | Collar flat, switched off, detached, out of range, or its IMU has failed at run time (I2C fault leaves stale windows) | Dead collar is indistinguishable from 'no seizure'; the owner believes they are monitored | Relay subscribes to the 15 s collar status notification and records last-seen time and battery voltage for logging only; no technical alarm | gateway/tests/test_collar_link.py (status updates last-seen without alerting) | Open: technical alarm changes relay behaviour and needs an issue first |
| H5 | Phone OS suspends or defers the relay | Android Doze / app standby / background BLE limits, iOS background-execution limits, app killed, notification permission or do-not-disturb | Ladder stalls or pages late; heartbeat stops or is delayed | Backend ladder-aware watchdog takes over when heartbeats stop (as for relay death) | Abstracted as 'relay dies' in the TLA+ model; no phone app exists: the relay is a Python prototype on a laptop | Open |
| H6 | Refractory period masks a real alert after a false alarm | Collar suppresses any alert for 60 s after the previous one; the owner dismisses a false alarm and the dog alerts for real inside that window | Genuine alert never raised (up to 60 s, then needs fresh votes); at the continuous-stream false-alarm rate a large fraction of alerts are preceded by a false alarm within 60 s (about 1 - exp(-rate × 60 s), ~0.38 at 28.6/h) | None in deployment; the stream evaluation captures suppression within recordings | Analytical estimate only | Open: mitigation needs a relay-to-collar terminal-state message |
| H7 | On-device feature distribution differs from training (gyro range, accelerometer filter) | ±2000 deg/s gyro reports peaks the 500 deg/s Shimmer3 training data never contained; on the MPU-6500 the CONFIG DLPF does not filter the accelerometer, so it was sampled at 51.2 Hz without an anti-alias filter | Features shift off the model's operating point; recall loss or spurious detections | Gyro clamped to ±500 deg/s in mpu_read_sample(); ACCEL_CONFIG2 = 0x04 (20 Hz accel DLPF) written for WHO_AM_I 0x70/0x71 | Compiled for ESP32; C core parity unchanged (make test-firmware); sensor-transfer simulation (partial) | Mitigated in code; untested on hardware |
| H8 | BLE payload truncated by the default ATT MTU | Alert JSON is ~130-160 bytes; default ATT MTU 23 allows 20-byte notifications; a central that does not negotiate (e.g. Android without requestMtu) receives truncated JSON | Relay cannot decode, never ACKs, alert lost | Collar requests a 185-byte MTU (BLEDevice::setMTU); relay logs the negotiated MTU on connect | Compiled for ESP32; bench runs used a desktop host that negotiates a large MTU itself | Mitigated in code; untested on hardware (the central must also agree) |
| H9 | Bench test hooks page real contacts | TEST_ALERT or the gyro-threshold trigger enabled in the shipped firmware; they bypass the classifier with a fixed 0.95 confidence | Spurious caregiver or emergency page | ENABLE_SERIAL_TEST_ALERTS = 0 by default; test alerts carry a -bench-test-alert / -bench-threshold-test firmware string; relay rejects them unless started with --test-mode | gateway/tests/test_collar_link.py (bench alerts do not page; test mode accepts; classifier alerts unaffected) | Mitigated in code |
| H10 | Battery and Li-Po cell worn by the animal | Li-Po damage, overcharge or short in an enclosure on a dog's neck; chewing | Burn, ingestion or chemical injury to the dog | Design note only: fuse the cell, keep it away from the skin; no enclosure built | None | Open: out of scope for this prototype; welfare review needed before any wear |
| H11 | Escalation-protocol failures between relay and backend | Relay dies mid-ladder, restarts and forgets an open alert, or the backend watchdog skips the caregiver tier | Caregiver tier skipped, or an alert orphaned with no one acting | Ladder-aware backend watchdog with orphan detection from alert ids in the relay heartbeat (EscalationWatchdog.java); relay owns the ladder, backend records it | TLC: NoPrematureEmergency and BoundedResponseWithWatchdog hold for the ladder watchdog with orphan check (formal/results.json); Java conformance test against the model | Mitigated (relay-backend only; the collar hop is outside the model boundary) |
| H12 | Alert lost or duplicated at the relay-backend boundary | Relay dies before its first backend sync; or a network partition makes relay and backend both page | Silent loss of an alert, or a duplicate emergency page | None beyond the watchdog; a second path from the collar and idempotent paging at the provider are proposed | TLC counterexamples: NoSilentLoss (relay death) and AtMostOneEmergencyPage (partition) are violated (formal/results.json) | Open |

## Notes

- **H3** was an implementation defect, not a design choice: the collar's
  retransmit counter advanced on every 3 s tick whether or not a phone was
  connected. The fix and the repeating buzzer are in
  `firmware/collar/collar.ino` (`service_outstanding_alert()`,
  `service_local_alarm()`). After 10 transmissions over a live link without an
  ACK the collar still stops retransmitting, because the relay is then refusing
  or failing to parse the alert, and repeating the same bytes will not change
  that.
- **H4**: the relay now subscribes to `STATUS_CHAR_UUID` and keeps
  `collar_status` and `collar_last_seen` (`gateway/relay.py`). It deliberately
  raises nothing. A "collar silent" technical alarm to the owner would change
  relay behaviour, and AGENTS.md requires an issue before that.
- **H6** uses the continuous-stream false-alarm rate reported in the paper; the
  fraction moves with that rate.
- **H12** residuals are acknowledged in the paper; the proposed controls are
  not implemented.

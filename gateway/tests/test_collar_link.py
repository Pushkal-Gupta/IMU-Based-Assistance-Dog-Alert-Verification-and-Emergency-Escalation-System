"""Collar-link handling in the relay: test alerts, reconnects, status.

Each test is named after the failure it prevents.  No BLE stack is needed: the
reconnect loop takes an injected ``connect_once`` and ``sleep``.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from escalation import Channel, Contact, EscalationPolicy, RecordingNotifier  # noqa: E402
from gateway.relay import Relay, is_test_firmware, supervise_collar_link  # noqa: E402


class SpyBackend:
    reachable = True
    pending = 0

    def __init__(self) -> None:
        self.heartbeats: list[dict] = []
        self.alerts: list[dict] = []

    def report_alert(self, payload):
        self.alerts.append(payload)
        return True

    def report_heartbeat(self, dog_id, relay_id, open_alerts, open_alert_ids=None):
        self.heartbeats.append({"dog_id": dog_id, "open_alerts": open_alerts})
        return True

    def report_suppressed(self, detection, reason):
        return True

    def flush(self):
        return 0


class Clock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self):
        return self.now


def _relay(clock=None, test_mode=False):
    policy = EscalationPolicy(
        owner=Contact("owner-1", "Alex", Channel.OWNER, "+10000000001"),
        caregivers=(Contact("care-1", "Sam", Channel.CAREGIVER, "+10000000002"),),
        emergency=(Contact("emerg-1", "Monitor", Channel.EMERGENCY, "+10000000003"),),
    )
    notifier = RecordingNotifier()
    relay = Relay(policy=policy, notifier=notifier, backend=SpyBackend(), dog_id="stuart",
                  clock=clock or Clock(), test_mode=test_mode)
    return relay, notifier


def _detection(firmware: str) -> dict:
    # Exactly the shape collar.ino's raise_alert() sends.
    return {"dog_id": "stuart", "sequence": 1, "device_uptime_ms": 5000, "confidence": 0.95,
            "votes": 3, "window_count": 3, "firmware_version": firmware}


# --------------------------------------------------------------------------- #
# Bench test alerts
# --------------------------------------------------------------------------- #
def test_bench_threshold_alert_does_not_page_real_contacts():
    relay, notifier = _relay()
    assert relay.handle_detection(_detection("1.0.0-bench-threshold-test")) is None
    assert relay.engine.open_alerts() == []
    assert notifier.delivered == []


def test_bench_serial_test_alert_does_not_page_real_contacts():
    relay, notifier = _relay()
    assert relay.handle_detection(_detection("1.0.0-bench-test-alert")) is None
    assert notifier.delivered == []


def test_test_mode_still_accepts_bench_alerts_for_integration_runs():
    relay, notifier = _relay(test_mode=True)
    alert = relay.handle_detection(_detection("1.0.0-bench-threshold-test"))
    assert alert is not None
    assert notifier.delivered, "owner was not notified in test mode"


def test_test_firmware_filter_does_not_drop_classifier_alerts():
    relay, _ = _relay()
    assert relay.handle_detection(_detection("1.0.0-bench")) is not None
    assert not is_test_firmware("1.0.0-bench")
    assert not is_test_firmware(None)


# --------------------------------------------------------------------------- #
# Reconnect loop
# --------------------------------------------------------------------------- #
def _run(coro):
    return asyncio.run(coro)


def test_link_error_does_not_end_the_relay_and_backoff_grows_to_a_ceiling():
    relay, _ = _relay()
    slept: list[float] = []
    calls = []

    async def sleep(seconds):
        slept.append(seconds)

    async def connect_once():
        calls.append(1)
        raise OSError("adapter busy")

    _run(supervise_collar_link(relay, connect_once, sleep=sleep, tick_seconds=100.0,
                               initial_backoff=1.0, max_backoff=8.0, max_attempts=6))
    assert len(calls) == 6, "relay stopped retrying after a link error"
    assert slept == [1.0, 2.0, 4.0, 8.0, 8.0, 8.0]


def test_collar_found_again_resets_backoff():
    relay, _ = _relay()
    slept: list[float] = []
    outcomes = iter([False, False, True, False])

    async def sleep(seconds):
        slept.append(seconds)

    async def connect_once():
        return next(outcomes)

    _run(supervise_collar_link(relay, connect_once, sleep=sleep, tick_seconds=100.0,
                               initial_backoff=1.0, max_backoff=30.0, max_attempts=4))
    assert slept == [1.0, 2.0, 1.0, 1.0]


def test_ladder_keeps_escalating_while_the_collar_is_disconnected():
    # Regression: run_ble returned on the first disconnect, so the relay stopped
    # ticking and an alert already received never reached the caregiver.
    clock = Clock()
    relay, notifier = _relay(clock=clock)
    alert = relay.handle_detection(_detection("1.0.0-bench"))
    assert alert is not None

    async def sleep(seconds):
        clock.now += seconds

    async def connect_once():
        raise OSError("collar out of range")

    _run(supervise_collar_link(relay, connect_once, sleep=sleep, tick_seconds=1.0,
                               initial_backoff=30.0, max_backoff=30.0, max_attempts=4))
    channels = {entry[0] for entry in notifier.delivered}
    assert Channel.CAREGIVER in channels, "ladder stalled while the collar link was down"
    assert relay.backend.heartbeats, "heartbeats stopped while the collar link was down"


def test_unexpected_exception_is_not_swallowed_as_a_link_error():
    relay, _ = _relay()

    async def sleep(seconds):
        return None

    async def connect_once():
        raise RuntimeError("bug in the relay, not a radio problem")

    try:
        _run(supervise_collar_link(relay, connect_once, sleep=sleep, max_attempts=3))
    except RuntimeError:
        return
    raise AssertionError("a programming error was retried as if it were a link drop")


# --------------------------------------------------------------------------- #
# Collar status (logging and last-seen only)
# --------------------------------------------------------------------------- #
def test_collar_status_updates_last_seen_without_raising_an_alert():
    clock = Clock()
    relay, notifier = _relay(clock=clock)
    assert relay.collar_status_age() is None
    relay.handle_status({"dog_id": "stuart", "uptime_ms": 15000, "battery_v": 3.71,
                         "firmware": "1.0.0-bench", "sd": False})
    clock.now += 40.0
    relay.tick()
    assert relay.collar_status["battery_v"] == 3.71
    assert relay.collar_status_age() == 40.0
    # Status is diagnostic only: no alert, no page.
    assert relay.engine.open_alerts() == []
    assert notifier.delivered == []

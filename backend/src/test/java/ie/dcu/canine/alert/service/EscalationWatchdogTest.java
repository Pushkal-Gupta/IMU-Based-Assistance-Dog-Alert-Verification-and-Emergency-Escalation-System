package ie.dcu.canine.alert.service;

import ie.dcu.canine.alert.domain.AlertRecord;
import ie.dcu.canine.alert.domain.AlertState;
import ie.dcu.canine.alert.domain.Channel;
import ie.dcu.canine.alert.domain.DeliveryStatus;
import ie.dcu.canine.alert.domain.NotificationAttempt;
import ie.dcu.canine.alert.domain.RelayHeartbeat;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Nested;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * The watchdog covers the failures the relay cannot: the owner's phone dies
 * mid-alert, or restarts and forgets the alert, so the ladder stops and nobody
 * is ever paged.
 *
 * <p>Every test drives {@code sweep(now)} with an explicit instant, and the
 * repository runs on a clock the test moves, rather than waiting on a timer.
 * Shipped windows: T1 = 60 s, T2 = 120 s, relay tolerance 60 s, ceiling 600 s.
 */
class EscalationWatchdogTest {

    static final Instant T0 = Instant.parse("2026-03-08T20:00:00Z");

    AlertRepository repository;
    RecordingGateway gateway;
    EscalationWatchdog watchdog;

    /** Captures pages instead of sending them. */
    static class RecordingGateway extends NotificationGateway {
        final List<String> paged = new ArrayList<>();
        boolean caregiver = true;

        RecordingGateway() {
            emergencyContactId = "emerg-1";
            caregiverContactId = "care-1";
            ownerName = "the owner";
        }

        @Override
        public boolean caregiverConfigured() {
            return caregiver;
        }

        @Override
        protected boolean send(String contactId, String message) {
            paged.add(contactId);
            return true;
        }
    }

    @BeforeEach
    void setUp() {
        repository = new AlertRepository();
        gateway = new RecordingGateway();
        watchdog = new EscalationWatchdog();
        watchdog.repository = repository;
        watchdog.gateway = gateway;
        watchdog.relayTimeoutSeconds = 60;
        watchdog.maxOpenSeconds = 600;
        watchdog.mode = "ladder";
        watchdog.ownerAckSeconds = 60;
        watchdog.caregiverAckSeconds = 120;
        at(0);
    }

    /** Move the backend clock to T0 + seconds. */
    Instant at(long seconds) {
        Instant t = T0.plusSeconds(seconds);
        repository.clock = Clock.fixed(t, ZoneOffset.UTC);
        return t;
    }

    AlertRecord report(String id, String dog, AlertState state) {
        AlertRecord alert = new AlertRecord();
        alert.setAlertId(id);
        alert.setDogId(dog);
        alert.setState(state);
        alert.setConfidence(0.8);
        alert.setRaisedAtSeconds(1000.0);
        return repository.upsert(alert);
    }

    AlertRecord report(String id, AlertState state) {
        return report(id, "stuart", state);
    }

    void heartbeat(String dog, List<String> openIds, int openCount) {
        RelayHeartbeat beat = new RelayHeartbeat();
        beat.setRelayId("stuart".equals(dog) ? "relay-1" : "relay-" + dog);
        beat.setDogId(dog);
        beat.setOpenAlerts(openCount);
        beat.setOpenAlertIds(openIds);
        repository.recordHeartbeat(beat);
    }

    void heartbeat(String... openIds) {
        heartbeat("stuart", List.of(openIds), openIds.length);
    }

    AlertRecord stored(String id) {
        return repository.find(id).orElseThrow();
    }

    // ------------------------------------------------------------------ //
    @Nested
    @DisplayName("silent relay, ladder mode")
    class SilentRelay {

        @Test
        @DisplayName("a live relay keeps ownership of its own alert")
        void liveRelayIsLeftAlone() {
            report("a1", AlertState.PENDING_OWNER);
            at(5);
            heartbeat("a1");
            assertThat(watchdog.sweep(at(10))).isEmpty();
            assertThat(gateway.paged).isEmpty();
        }

        @Test
        @DisplayName("a silent relay's alert continues up the ladder: caregiver at T1, emergency at T1 + T2")
        void silentRelayContinuesTheLadder() {
            report("a1", AlertState.PENDING_OWNER);
            heartbeat("a1");

            // Silent from 0 s; tolerance passes at 61 s, which is also past T1.
            assertThat(watchdog.sweep(at(55))).isEmpty();
            assertThat(watchdog.sweep(at(65))).hasSize(1);
            assertThat(stored("a1").getState()).isEqualTo(AlertState.PENDING_CAREGIVER);
            assertThat(gateway.paged).containsExactly("care-1");

            assertThat(watchdog.sweep(at(175))).isEmpty();
            assertThat(watchdog.sweep(at(180))).hasSize(1);
            assertThat(stored("a1").getState()).isEqualTo(AlertState.ESCALATED_EMERGENCY);
            assertThat(gateway.paged).containsExactly("care-1", "emerg-1");
            assertThat(stored("a1").isEscalatedByWatchdog()).isTrue();
        }

        @Test
        @DisplayName("a relay that dies after paging the caregiver is followed by the emergency page only")
        void relayDiesInCaregiverTier() {
            report("a1", AlertState.PENDING_OWNER);
            at(60);
            report("a1", AlertState.PENDING_CAREGIVER);
            heartbeat("a1");

            assertThat(watchdog.sweep(at(150))).isEmpty();
            assertThat(watchdog.sweep(at(180))).hasSize(1);
            assertThat(gateway.paged).containsExactly("emerg-1");
        }

        @Test
        @DisplayName("an early partition cannot skip the caregiver tier (the defect model checking found)")
        void earlyPartitionWaitsForT1() {
            report("a1", AlertState.PENDING_OWNER);
            heartbeat("a1");
            // Silent beyond the tolerance long before T1 would only matter in
            // direct mode; here nothing happens until T1.
            watchdog.relayTimeoutSeconds = 10;
            assertThat(watchdog.sweep(at(30))).isEmpty();
            assertThat(watchdog.sweep(at(60))).hasSize(1);
            assertThat(gateway.paged).containsExactly("care-1");
        }

        @Test
        @DisplayName("with no caregiver configured, the emergency contact is paged at T1")
        void noCaregiverEscalatesAtT1() {
            gateway.caregiver = false;
            report("a1", AlertState.PENDING_OWNER);
            heartbeat("a1");
            assertThat(watchdog.sweep(at(65))).hasSize(1);
            assertThat(stored("a1").getState()).isEqualTo(AlertState.ESCALATED_EMERGENCY);
            assertThat(gateway.paged).containsExactly("emerg-1");
        }

        @Test
        @DisplayName("each channel is paged once, however many sweeps run")
        void eachChannelPagedOnce() {
            report("a1", AlertState.PENDING_OWNER);
            heartbeat("a1");
            for (long t = 0; t <= 590; t += 5) {
                watchdog.sweep(at(t));
            }
            assertThat(gateway.paged).containsExactly("care-1", "emerg-1");
        }

        @Test
        @DisplayName("takeover is recorded with a reason a caregiver can read")
        void takeoverExplainsItself() {
            report("a1", AlertState.PENDING_OWNER);
            heartbeat("a1");
            watchdog.sweep(at(65));
            var transitions = stored("a1").getTransitions();
            assertThat(transitions.get(transitions.size() - 1).getReason())
                    .contains("silent for").contains("relay-1").contains("owner did not respond");
            assertThat(transitions.get(transitions.size() - 1).isByBackend()).isTrue();
        }

        @Test
        @DisplayName("the tolerance boundary is honoured")
        void toleranceBoundary() {
            report("a1", AlertState.PENDING_OWNER);
            at(40);
            heartbeat("a1");
            assertThat(watchdog.sweep(at(100))).isEmpty();
            assertThat(watchdog.sweep(at(101))).hasSize(1);
        }
    }

    // ------------------------------------------------------------------ //
    @Nested
    @DisplayName("restarted relay (orphaned alerts)")
    class Orphans {

        @Test
        @DisplayName("a relay that restarts and forgets the alert is detected while it heartbeats normally")
        void restartedRelayIsDetected() {
            report("a1", AlertState.PENDING_OWNER);
            heartbeat("a1");
            at(20);
            heartbeat();   // back up after a restart, holding nothing

            assertThat(watchdog.sweep(at(40))).isEmpty();        // before T1
            for (long t = 45; t <= 60; t += 5) {
                at(t);
                heartbeat();
            }
            assertThat(watchdog.sweep(at(60))).hasSize(1);
            assertThat(stored("a1").getTransitions().get(stored("a1").getTransitions().size() - 1).getReason())
                    .contains("no longer holds this alert");
            assertThat(gateway.paged).containsExactly("care-1");
        }

        @Test
        @DisplayName("as first built, a restarted relay strands the alert until the ceiling")
        void withoutIdsOrCountTheAlertWaitsForTheCeiling() {
            report("a1", AlertState.PENDING_OWNER);
            for (long t = 0; t < 600; t += 15) {
                at(t);
                // An old relay: says it holds one alert (another one), no ids.
                heartbeat("stuart", null, 1);
                assertThat(watchdog.sweep(at(t))).isEmpty();
            }
            assertThat(watchdog.sweep(at(601))).hasSize(1);
            assertThat(gateway.paged).containsExactly("emerg-1");
        }

        @Test
        @DisplayName("without ids, a zero open-alert count is the fallback")
        void countFallback() {
            report("a1", AlertState.PENDING_OWNER);
            at(30);
            heartbeat("stuart", null, 0);
            assertThat(watchdog.sweep(at(60))).hasSize(1);
        }

        @Test
        @DisplayName("concurrent alerts: only the forgotten one is taken over")
        void concurrentAlertsAreToldApart() {
            report("a1", AlertState.PENDING_OWNER);
            at(30);
            report("a2", AlertState.PENDING_OWNER);   // raised after the restart
            at(31);
            heartbeat("a2");

            assertThat(watchdog.sweep(at(60))).extracting(AlertRecord::getAlertId).containsExactly("a1");
            assertThat(stored("a2").getState()).isEqualTo(AlertState.PENDING_OWNER);
        }

        @Test
        @DisplayName("a heartbeat older than the alert's latest update cannot disown it")
        void staleHeartbeatDoesNotDisown() {
            heartbeat();                 // relay idle
            at(10);
            report("a1", AlertState.PENDING_OWNER);
            assertThat(watchdog.sweep(at(60))).isEmpty();
        }

        @Test
        @DisplayName("only the affected dog's alerts are touched")
        void otherDogsAreUnaffected() {
            report("a1", AlertState.PENDING_OWNER);
            report("b1", "rosie", AlertState.PENDING_OWNER);
            at(20);
            heartbeat("stuart", List.of(), 0);
            heartbeat("rosie", List.of("b1"), 1);
            assertThat(watchdog.sweep(at(60))).extracting(AlertRecord::getAlertId).containsExactly("a1");
            assertThat(stored("b1").getState()).isEqualTo(AlertState.PENDING_OWNER);
        }
    }

    // ------------------------------------------------------------------ //
    @Nested
    @DisplayName("ceiling and closed alerts")
    class Ceiling {

        @Test
        @DisplayName("a closed alert is never escalated, however silent the relay")
        void closedAlertsAreIgnored() {
            report("a1", AlertState.ACKNOWLEDGED_BY_OWNER);
            heartbeat();
            assertThat(watchdog.sweep(at(3600))).isEmpty();
            assertThat(gateway.paged).isEmpty();
        }

        @Test
        @DisplayName("an alert open past the ceiling escalates even with a live relay")
        void stalledRelayStillEscalates() {
            report("a1", AlertState.PENDING_OWNER);
            at(599);
            heartbeat("a1");
            assertThat(watchdog.sweep(at(600))).isEmpty();
            assertThat(watchdog.sweep(at(601))).hasSize(1);
            assertThat(stored("a1").getTransitions().get(0).getReason()).contains("beyond the");
        }

        @Test
        @DisplayName("the ceiling runs from first arrival, not from the relay's latest update")
        void ceilingIgnoresLaterUpdates() {
            report("a1", AlertState.PENDING_OWNER);
            at(60);
            report("a1", AlertState.PENDING_CAREGIVER);
            at(599);
            heartbeat("a1");
            assertThat(watchdog.sweep(at(601))).hasSize(1);
        }

        @Test
        @DisplayName("a relay that has never heartbeated is given until the ceiling")
        void unknownRelayWaitsForTheCeiling() {
            report("a1", AlertState.PENDING_OWNER);
            assertThat(watchdog.sweep(at(300))).isEmpty();
            assertThat(watchdog.sweep(at(601))).hasSize(1);
        }
    }

    // ------------------------------------------------------------------ //
    @Nested
    @DisplayName("relay updates after a takeover")
    class Merge {

        @Test
        @DisplayName("a stale relay update cannot reopen an alert the watchdog closed")
        void terminalIsAbsorbing() {
            report("a1", AlertState.PENDING_OWNER);
            heartbeat("a1");
            watchdog.sweep(at(65));
            watchdog.sweep(at(180));
            assertThat(stored("a1").getState()).isEqualTo(AlertState.ESCALATED_EMERGENCY);

            // The partition heals; the relay flushes the state it last knew.
            at(200);
            report("a1", AlertState.PENDING_CAREGIVER);
            heartbeat("a1");
            assertThat(stored("a1").getState()).isEqualTo(AlertState.ESCALATED_EMERGENCY);
            assertThat(stored("a1").isEscalatedByWatchdog()).isTrue();
            assertThat(stored("a1").backendPaged(Channel.EMERGENCY)).isTrue();

            for (long t = 200; t <= 700; t += 5) {
                watchdog.sweep(at(t));
            }
            assertThat(gateway.paged).containsExactly("care-1", "emerg-1");
        }

        @Test
        @DisplayName("a relay update keeps the watchdog's page, so the caregiver is not paged twice")
        void backendPagesSurviveRelayUpdates() {
            report("a1", AlertState.PENDING_OWNER);
            heartbeat("a1");
            watchdog.sweep(at(65));     // watchdog pages the caregiver

            at(70);
            AlertRecord update = report("a1", AlertState.PENDING_OWNER);   // stale relay view
            assertThat(update.backendPaged(Channel.CAREGIVER)).isTrue();

            at(130);
            heartbeat("stuart", List.of(), 0);
            watchdog.sweep(at(135));
            assertThat(gateway.paged).containsExactly("care-1");
        }

        @Test
        @DisplayName("the first arrival time survives relay updates")
        void firstArrivalSurvives() {
            report("a1", AlertState.PENDING_OWNER);
            at(60);
            AlertRecord update = report("a1", AlertState.PENDING_CAREGIVER);
            assertThat(update.getFirstReceivedAt()).isEqualTo(T0);
            assertThat(update.getReceivedAt()).isEqualTo(T0.plusSeconds(60));
        }
    }

    // ------------------------------------------------------------------ //
    @Test
    @DisplayName("direct mode (as first built) pages the emergency contact on silence alone")
    void directModeSkipsTheCaregiver() {
        watchdog.mode = "direct";
        report("a1", AlertState.PENDING_OWNER);
        heartbeat("a1");
        assertThat(watchdog.sweep(at(61))).hasSize(1);
        assertThat(gateway.paged).containsExactly("emerg-1");
    }

    @Test
    @DisplayName("a failing transport is recorded, not thrown")
    void failedDeliveryIsRecorded() {
        NotificationGateway failing = new RecordingGateway() {
            @Override
            protected boolean send(String contactId, String message) {
                throw new IllegalStateException("SMS provider down");
            }
        };
        watchdog.gateway = failing;
        report("a1", AlertState.PENDING_OWNER);
        heartbeat("a1");
        assertThat(watchdog.sweep(at(65))).hasSize(1);
        NotificationAttempt attempt = stored("a1").getNotifications().get(0);
        assertThat(attempt.getStatus()).isEqualTo(DeliveryStatus.FAILED);
        assertThat(attempt.getDetail()).contains("SMS provider down");
    }
}

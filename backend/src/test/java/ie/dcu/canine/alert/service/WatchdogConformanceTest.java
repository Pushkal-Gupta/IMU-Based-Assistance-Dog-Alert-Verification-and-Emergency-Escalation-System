package ie.dcu.canine.alert.service;

import ie.dcu.canine.alert.domain.AlertRecord;
import ie.dcu.canine.alert.domain.AlertState;
import ie.dcu.canine.alert.domain.Channel;
import ie.dcu.canine.alert.domain.RelayHeartbeat;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.Random;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * Checks the production watchdog against the properties model-checked in
 * {@code formal/Escalation.tla} (Ladder watchdog with OrphanCheck, relay
 * restarts), on randomly generated fault schedules in real seconds.
 *
 * <p>Each episode drives a small stand-in for the relay -- the ladder of
 * {@code escalation/engine.py}, in-memory alerts, transitions and heartbeats
 * through one in-order queue -- against the real {@link AlertRepository} and
 * {@link EscalationWatchdog}. The relay may die, restart having forgotten the
 * alert, and be partitioned from the backend; the owner and caregiver may
 * answer at any time or never. Properties checked at every step:
 * <ul>
 *   <li>NoPrematureEmergency: the backend never pages the emergency contact
 *       before T1 + T2 from first arrival;</li>
 *   <li>AtMostOncePerChannel: the backend pages each channel at most once;</li>
 *   <li>caregiver before emergency: when the backend pages the emergency
 *       contact, someone has already paged the caregiver;</li>
 *   <li>BackendTerminalAbsorbing: a closed alert is never reopened;</li>
 *   <li>BoundedResponseWithWatchdog: once the backend has heard of the alert,
 *       a party still able to act has closed it within T1 + T2 + W plus one
 *       heartbeat and one sweep of first arrival.</li>
 * </ul>
 */
class WatchdogConformanceTest {

    static final Instant T0 = Instant.parse("2026-03-08T20:00:00Z");
    static final long T1 = 60, T2 = 120, W = 60, HEARTBEAT = 15, SWEEP = 5, HORIZON = 700;
    static final int EPISODES = 4000;

    /** Counts real pages by channel. */
    static class CountingGateway extends NotificationGateway {
        int care, emerg;
        final List<Long> emergAt = new ArrayList<>();
        long now;

        CountingGateway() {
            emergencyContactId = "emerg-1";
            caregiverContactId = "care-1";
            ownerName = "the owner";
        }

        @Override
        public boolean caregiverConfigured() {
            return true;
        }

        @Override
        protected boolean send(String contactId, String message) {
            if ("care-1".equals(contactId)) {
                care++;
            } else {
                emerg++;
                emergAt.add(now);
            }
            return true;
        }
    }

    @ParameterizedTest(name = "seed {0}")
    @ValueSource(longs = {1, 2, 3})
    @DisplayName("the Ladder watchdog with the orphan check satisfies the model's properties")
    void conformsToTheModel(long seed) {
        Random rng = new Random(seed);
        int restarts = 0, takeovers = 0, orphanTakeovers = 0;

        for (int episode = 0; episode < EPISODES; episode++) {
            AlertRepository repository = new AlertRepository();
            CountingGateway gateway = new CountingGateway();
            EscalationWatchdog watchdog = new EscalationWatchdog();
            watchdog.repository = repository;
            watchdog.gateway = gateway;
            watchdog.relayTimeoutSeconds = W;
            watchdog.maxOpenSeconds = 600;
            watchdog.mode = "ladder";
            watchdog.ownerAckSeconds = T1;
            watchdog.caregiverAckSeconds = T2;

            // ---- a random fault schedule ---------------------------------
            long dies = rng.nextInt(3) == 0 ? rng.nextInt(240) : Long.MAX_VALUE;
            long restartsAt = dies != Long.MAX_VALUE && rng.nextBoolean() ? dies + rng.nextInt(120) : Long.MAX_VALUE;
            long partFrom = rng.nextInt(3) == 0 ? rng.nextInt(240) : Long.MAX_VALUE;
            long partTo = partFrom == Long.MAX_VALUE ? partFrom : partFrom + rng.nextInt(300);
            long ownerAt = rng.nextInt(3) == 0 ? rng.nextInt(300) : Long.MAX_VALUE;
            long careAt = rng.nextBoolean() ? T1 + rng.nextInt(200) : Long.MAX_VALUE;
            if (restartsAt != Long.MAX_VALUE) {
                restarts++;
            }

            // ---- relay state ---------------------------------------------
            AlertState relay = AlertState.PENDING_OWNER;   // null once forgotten
            boolean relayPagedCare = false;
            AlertState lastMirrored = null;
            long lastBeat = -HEARTBEAT;
            Long firstArrival = null;
            AlertState backendBefore = null;

            for (long t = 0; t <= HORIZON; t++) {
                Instant now = T0.plusSeconds(t);
                repository.clock = Clock.fixed(now, ZoneOffset.UTC);
                gateway.now = t;
                boolean up = t < dies || t >= restartsAt;
                boolean net = up && !(t >= partFrom && t < partTo);
                if (t == restartsAt) {
                    relay = null;                        // memory lost
                }

                // The relay's own ladder (engine.py).
                if (up && relay != null && relay.isOpen()) {
                    if (t >= ownerAt) {
                        relay = AlertState.ACKNOWLEDGED_BY_OWNER;
                    } else if (relay == AlertState.PENDING_CAREGIVER && t >= careAt) {
                        relay = AlertState.ACKNOWLEDGED_BY_CAREGIVER;
                    } else if (relay == AlertState.PENDING_OWNER && t >= T1) {
                        relay = AlertState.PENDING_CAREGIVER;
                        relayPagedCare = true;
                    } else if (relay == AlertState.PENDING_CAREGIVER && t >= T1 + T2) {
                        relay = AlertState.ESCALATED_EMERGENCY;
                    }
                }

                // Mirror, then heartbeat, through one in-order queue.
                if (net) {
                    if (relay != null && relay != lastMirrored) {
                        AlertRecord update = new AlertRecord();
                        update.setAlertId("a1");
                        update.setDogId("stuart");
                        update.setState(relay);
                        repository.upsert(update);
                        lastMirrored = relay;
                        if (firstArrival == null) {
                            firstArrival = t;
                        }
                    }
                    if (t - lastBeat >= HEARTBEAT) {
                        RelayHeartbeat beat = new RelayHeartbeat();
                        beat.setRelayId("relay-1");
                        beat.setDogId("stuart");
                        boolean holds = relay != null && relay.isOpen();
                        beat.setOpenAlerts(holds ? 1 : 0);
                        beat.setOpenAlertIds(holds ? List.of("a1") : List.of());
                        repository.recordHeartbeat(beat);
                        lastBeat = t;
                    }
                }

                if (t % SWEEP == 0) {
                    for (AlertRecord acted : watchdog.sweep(now)) {
                        takeovers++;
                        if (acted.getTransitions().get(acted.getTransitions().size() - 1)
                                .getReason().contains("no longer holds")) {
                            orphanTakeovers++;
                        }
                    }
                }

                // ---- properties ------------------------------------------
                if (firstArrival == null) {
                    continue;
                }
                AlertRecord backend = repository.find("a1").orElseThrow();
                String ctx = "seed " + seed + " episode " + episode + " t=" + t + " dies=" + dies
                        + " restarts=" + restartsAt + " partition=[" + partFrom + "," + partTo + ")"
                        + " owner=" + ownerAt + " care=" + careAt;

                for (long at : gateway.emergAt) {
                    assertThat(at - firstArrival).as("NoPrematureEmergency " + ctx).isGreaterThanOrEqualTo(T1 + T2);
                }
                assertThat(gateway.care).as("backend caregiver pages " + ctx).isLessThanOrEqualTo(1);
                assertThat(gateway.emerg).as("backend emergency pages " + ctx).isLessThanOrEqualTo(1);
                if (gateway.emerg > 0) {
                    assertThat(relayPagedCare || gateway.care > 0).as("caregiver before emergency " + ctx).isTrue();
                }
                if (backendBefore != null && backendBefore.isTerminal()) {
                    assertThat(backend.getState()).as("BackendTerminalAbsorbing " + ctx).isEqualTo(backendBefore);
                }
                backendBefore = backend.getState();

                if (t - firstArrival > T1 + T2 + W + HEARTBEAT + SWEEP) {
                    boolean relayClosed = up && relay != null && relay.isTerminal();
                    assertThat(relayClosed || backend.getState().isTerminal())
                            .as("BoundedResponseWithWatchdog " + ctx).isTrue();
                }
            }
            assertThat(gateway.emerg + gateway.care).isGreaterThanOrEqualTo(0);
            assertThat(repository.find("a1").map(a -> a.backendPaged(Channel.CAREGIVER) ? 1 : 0).orElse(0))
                    .isEqualTo(gateway.care);
        }

        // Non-vacuity: the schedules exercised restarts and both kinds of takeover.
        assertThat(restarts).isGreaterThan(100);
        assertThat(takeovers).isGreaterThan(100);
        assertThat(orphanTakeovers).isGreaterThan(10);
    }
}

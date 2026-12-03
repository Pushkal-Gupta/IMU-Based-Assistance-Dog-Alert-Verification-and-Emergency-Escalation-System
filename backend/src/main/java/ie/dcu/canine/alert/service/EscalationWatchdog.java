package ie.dcu.canine.alert.service;

import ie.dcu.canine.alert.domain.AlertRecord;
import ie.dcu.canine.alert.domain.AlertState;
import ie.dcu.canine.alert.domain.Channel;
import ie.dcu.canine.alert.domain.RelayHeartbeat;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;
import org.eclipse.microprofile.config.inject.ConfigProperty;

import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.logging.Logger;

/**
 * Continues the escalation ladder on a relay's behalf when the relay can no
 * longer do so itself.
 *
 * <p>The escalation ladder runs on the owner's phone, because the alert matters
 * most exactly where connectivity is worst. That design has two holes. If the
 * phone dies while an alert is open, the ladder stops and nobody is ever paged.
 * And because the relay keeps alerts in memory, a phone that restarts
 * mid-alert comes back heartbeating normally but has forgotten the alert.
 * Either way the dog signalled, the owner did not respond, and the system would
 * quietly do nothing -- the precise failure the project exists to prevent.
 *
 * <p>An open alert is <em>abandoned</em> when its relay has been silent for
 * longer than the tolerance, or when the relay's latest heartbeat, received
 * after the alert's latest update, no longer lists it (an orphan). The
 * watchdog then acts as the ladder would have, timed from when the backend
 * first heard of the alert:
 * <ul>
 *   <li>{@code ladder} mode (the default): page the caregiver once the owner's
 *       window T1 has elapsed, and the emergency contact once T1 + T2 has. This
 *       is the design model-checked in {@code formal/Escalation.tla} (watchdog
 *       mode "Ladder", OrphanCheck) and {@code formal/EscalationMulti.tla}.</li>
 *   <li>{@code direct} mode: page the emergency contact at once, as the
 *       watchdog was first built. Model checking showed that this skips the
 *       caregiver tier when the phone dies or is partitioned early in an alert.
 *       Kept only so the difference stays testable.</li>
 * </ul>
 *
 * <p>Independently, no alert may stay open beyond an absolute ceiling, whatever
 * the reason; that escalates straight to the emergency contact.
 *
 * <p>It errs towards escalating. A spurious escalation caused by a dropped
 * network costs a caregiver a phone call; a missed one costs considerably more.
 * Every backend action is marked {@code escalatedByWatchdog} and recorded with
 * source "backend", so the caregiver can see the page came from the backend
 * rather than from a confirmed non-response, and the rate of watchdog actions
 * can be monitored -- a high rate means the relay's connectivity needs fixing,
 * not that the owner is unresponsive.
 */
@ApplicationScoped
public class EscalationWatchdog {

    private static final Logger LOG = Logger.getLogger(EscalationWatchdog.class.getName());

    @Inject
    AlertRepository repository;

    @Inject
    NotificationGateway gateway;

    /**
     * How long a relay may go quiet before the backend takes over.
     *
     * <p>Must be comfortably longer than the relay's heartbeat interval times
     * the tolerated miss count, or ordinary jitter will trigger takeovers.
     * Default: 15 s heartbeat x 3 misses, plus margin.
     */
    @Inject
    @ConfigProperty(name = "escalation.watchdog.relay.timeout.seconds", defaultValue = "60")
    long relayTimeoutSeconds;

    /**
     * Absolute ceiling on how long any alert may stay open.
     *
     * <p>Covers the case where the relay is alive and heartbeating but has
     * somehow stalled: no alert may sit open forever regardless of the reason.
     */
    @Inject
    @ConfigProperty(name = "escalation.watchdog.alert.max.open.seconds", defaultValue = "600")
    long maxOpenSeconds;

    /** "ladder" (default) or "direct"; see the class comment. */
    @Inject
    @ConfigProperty(name = "escalation.watchdog.mode", defaultValue = "ladder")
    String mode;

    /** The owner's window T1; must match the relay's policy. */
    @Inject
    @ConfigProperty(name = "escalation.owner.ack.seconds", defaultValue = "60")
    long ownerAckSeconds;

    /** The caregiver's window T2; must match the relay's policy. */
    @Inject
    @ConfigProperty(name = "escalation.caregiver.ack.seconds", defaultValue = "120")
    long caregiverAckSeconds;

    /** What one sweep decided for one alert. */
    enum Action { NONE, PAGE_CAREGIVER, PAGE_EMERGENCY }

    /** A decision and the reason recorded with it. */
    record Decision(Action action, String reason) {
        static final Decision NONE = new Decision(Action.NONE, null);
    }

    /**
     * Runs one sweep. Invoked on a schedule by {@code WatchdogScheduler}, and
     * called directly by the tests -- a watchdog whose only trigger is a timer
     * is a watchdog that cannot be tested.
     *
     * @return the alerts this sweep acted on
     */
    public List<AlertRecord> sweep(Instant now) {
        List<AlertRecord> acted = new ArrayList<>();

        for (AlertRecord alert : repository.findOpen()) {
            Decision decision = decide(alert, now);
            if (decision.action() == Action.NONE) {
                continue;
            }

            LOG.warning(() -> "watchdog " + decision.action() + " for " + alert.getAlertId()
                    + ": " + decision.reason());
            alert.setEscalatedByWatchdog(true);
            if (decision.action() == Action.PAGE_CAREGIVER) {
                alert.recordTransition(AlertState.PENDING_CAREGIVER, decision.reason(),
                        alert.getRaisedAtSeconds());
                gateway.notifyCaregiver(alert, decision.reason());
            } else {
                alert.recordTransition(AlertState.ESCALATED_EMERGENCY, decision.reason(),
                        alert.getRaisedAtSeconds());
                gateway.notifyEmergency(alert, decision.reason());
            }
            repository.upsert(alert);
            acted.add(alert);
        }
        return acted;
    }

    /**
     * What to do about this alert now. Separated from {@link #sweep} so the
     * decision can be tested without any notification side effects.
     */
    Decision decide(AlertRecord alert, Instant now) {
        long age = Duration.between(alert.getFirstReceivedAt(), now).getSeconds();
        if (age > maxOpenSeconds) {
            return new Decision(Action.PAGE_EMERGENCY, "alert stayed open for " + age
                    + "s, beyond the " + maxOpenSeconds + "s ceiling");
        }

        String abandoned = abandonedReason(alert, now);
        if (abandoned == null) {
            return Decision.NONE;
        }

        if ("direct".equalsIgnoreCase(mode)) {
            return new Decision(Action.PAGE_EMERGENCY, abandoned);
        }

        // The caregiver tier has started if either party has paged them.
        boolean caregiverTier = alert.getState() == AlertState.PENDING_CAREGIVER
                || alert.backendPaged(Channel.CAREGIVER);
        if (!caregiverTier && age >= ownerAckSeconds) {
            if (gateway.caregiverConfigured()) {
                return new Decision(Action.PAGE_CAREGIVER, abandoned + "; owner did not respond within "
                        + ownerAckSeconds + "s");
            }
            return new Decision(Action.PAGE_EMERGENCY, abandoned + "; owner did not respond within "
                    + ownerAckSeconds + "s and no caregiver is configured");
        }
        if (caregiverTier
                && age >= ownerAckSeconds + caregiverAckSeconds
                && !alert.backendPaged(Channel.EMERGENCY)) {
            return new Decision(Action.PAGE_EMERGENCY, abandoned + "; nobody responded within "
                    + (ownerAckSeconds + caregiverAckSeconds) + "s");
        }
        return Decision.NONE;
    }

    /** Why the relay should be presumed to have abandoned this alert, or null. */
    String abandonedReason(AlertRecord alert, Instant now) {
        Optional<RelayHeartbeat> heartbeat = repository.latestHeartbeatForDog(alert.getDogId());
        if (heartbeat.isEmpty()) {
            // No heartbeat has ever arrived for this dog. That means the relay
            // is not reporting at all -- but the alert reached us somehow, so
            // wait out the ceiling rather than act on what may just be a relay
            // built without heartbeat support.
            return null;
        }

        RelayHeartbeat beat = heartbeat.get();
        if (beat.isStale(Duration.ofSeconds(relayTimeoutSeconds), now)) {
            long silent = Duration.between(beat.getReceivedAt(), now).getSeconds();
            return "relay " + beat.getRelayId() + " silent for " + silent + "s while an alert was open";
        }
        // Only a heartbeat that postdates the alert's latest update can speak
        // for it: the relay's queue delivers in order, so such a heartbeat
        // already reflects that update.
        if (beat.getReceivedAt().isAfter(alert.getReceivedAt()) && beat.disowns(alert.getAlertId())) {
            return "relay " + beat.getRelayId() + " is alive but no longer holds this alert"
                    + " (restarted?)";
        }
        return null;
    }
}

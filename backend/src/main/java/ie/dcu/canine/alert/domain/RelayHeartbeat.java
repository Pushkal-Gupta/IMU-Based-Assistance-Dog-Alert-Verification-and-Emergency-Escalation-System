package ie.dcu.canine.alert.domain;

import jakarta.json.bind.annotation.JsonbProperty;

import java.time.Duration;
import java.time.Instant;
import java.util.List;

/**
 * Liveness report from an owner's relay.
 *
 * <p>This is what lets the backend cover the failure mode a phone-only design
 * cannot: the owner's handset dies, is switched off, or loses power mid-alert.
 * Without a heartbeat the alert would simply stop advancing and nobody would
 * ever be paged. See {@code EscalationWatchdog}.
 */
public class RelayHeartbeat {

    @JsonbProperty("relay_id")
    private String relayId;

    @JsonbProperty("dog_id")
    private String dogId;

    @JsonbProperty("open_alerts")
    private int openAlerts;

    /**
     * Ids of the alerts the relay still holds open, or {@code null} from a
     * relay too old to send them.
     */
    @JsonbProperty("open_alert_ids")
    private List<String> openAlertIds;

    @JsonbProperty("received_at")
    private Instant receivedAt = Instant.now();

    public RelayHeartbeat() {
        // Required by JSON-B.
    }

    public String getRelayId() {
        return relayId;
    }

    public void setRelayId(String relayId) {
        this.relayId = relayId;
    }

    public String getDogId() {
        return dogId;
    }

    public void setDogId(String dogId) {
        this.dogId = dogId;
    }

    public int getOpenAlerts() {
        return openAlerts;
    }

    public void setOpenAlerts(int openAlerts) {
        this.openAlerts = openAlerts;
    }

    public Instant getReceivedAt() {
        return receivedAt;
    }

    public void setReceivedAt(Instant receivedAt) {
        this.receivedAt = receivedAt;
    }

    public List<String> getOpenAlertIds() {
        return openAlertIds;
    }

    public void setOpenAlertIds(List<String> openAlertIds) {
        this.openAlertIds = openAlertIds;
    }

    /**
     * True when this heartbeat shows the relay no longer holds the alert.
     *
     * <p>The relay keeps alerts in memory, so a phone that restarts mid-alert
     * comes back heartbeating but has forgotten it. Prefer the id list; a bare
     * count is a weaker fallback that cannot tell which alert was lost while
     * another is open (formal/EscalationMulti.tla, OrphanMode "Count").
     * Sound only for a heartbeat received after the alert's latest update: the
     * relay sends transitions and heartbeats through one in-order queue, so
     * such a heartbeat already reflects that update.
     */
    public boolean disowns(String alertId) {
        if (openAlertIds != null) {
            return !openAlertIds.contains(alertId);
        }
        return openAlerts == 0;
    }

    public boolean isStale(Duration limit, Instant now) {
        return Duration.between(receivedAt, now).compareTo(limit) > 0;
    }
}

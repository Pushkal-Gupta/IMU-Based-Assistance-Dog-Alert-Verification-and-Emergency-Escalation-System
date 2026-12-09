/*
 * IMU-Based Assistance Dog Alert Verification and Emergency Escalation System
 * ---------------------------------------------------------------------------
 * Collar (sensing node) firmware for ESP32 + MPU6050.
 *
 * Detects the trained double-spin alert behaviour of a seizure-alert assistance
 * dog, verifies it across several consecutive windows to reject one-off motion,
 * and relays a confirmed alert to the owner's phone over BLE.  Everything after
 * that -- the acknowledgement window, the caregiver page, the emergency
 * escalation -- happens on the phone and the backend; see docs/02-architecture.md.
 *
 * Structure
 * ---------
 * The signal-processing core lives in src/ as plain C with no Arduino
 * dependency (ca_features, ca_forest, ca_verify, ca_ring), so it can be
 * compiled and tested on a host -- see firmware/test/.  This file is only the
 * hardware glue: sampling, BLE, indicators, logging.
 *
 * Core assignment
 * ---------------
 * Core 0 samples the IMU on a hardware-timer tick.  Core 1 runs classification,
 * BLE and SD.  Sampling must not jitter -- the frequency features assume a
 * uniform 51.2 Hz -- so it gets a core to itself and the expensive work (a
 * 133-point DFT per signal) is kept off it.
 *
 * Board:    ESP32-WROOM-32 DevKit
 * Toolchain: Arduino IDE 2.3.x with esp32 board support 3.3.x (core 3.x timer API)
 * Libraries: Wire, SPI, SD, ESP32 BLE Arduino (bundled with the core)
 *
 * Wiring is documented in docs/05-hardware.md.
 */

#include <Arduino.h>
#include <math.h>
#include <BLE2902.h>
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <SD.h>
#include <SPI.h>
#include <Wire.h>
#include <string.h>

extern "C" {
#include "src/ca_features.h"
#include "src/ca_forest.h"
#include "src/ca_ring.h"
#include "src/ca_verify.h"
#include "src/model.h"
#include "src/ca_turn_angle.h"
}

/* ------------------------------------------------------------------------ */
/* configuration                                                            */
/* ------------------------------------------------------------------------ */

#define FIRMWARE_VERSION "1.0.0-bench"

/* Bench integration only: TEST_ALERT and the gyro-threshold trigger, both of
 * which bypass the classifier and would page real contacts through a live relay.
 * Off by default; build with 1 only on the bench.  Alerts raised by these hooks
 * carry a firmware string ending in "-test-alert" or "-threshold-test", and the
 * relay rejects them unless it runs with --test-mode.  The PERF commands do not
 * depend on this flag. */
#define ENABLE_SERIAL_TEST_ALERTS 0
/* MicroSD is deferred. Do not initialise SPI while GPIO18/19 are used by the red LED and buzzer. */
#define ENABLE_SD_LOGGING 0

/* Detector.  0 (default): the forest pipeline -- the one every on-device figure
 * in the paper refers to.  1: the turn-angle detector (src/ca_turn_angle.c,
 * T = 3 s, Theta = 360 deg, through the same gate as a 1-of-1 vote).  The
 * turn-angle path is parity-tested on the host (make -C firmware/test ta) and
 * compiles for the ESP32, but has not been run on a board. */
#ifndef CA_DETECTOR_TURN_ANGLE
#define CA_DETECTOR_TURN_ANGLE 0
#endif

/* Identifies this collar, and therefore this dog, in every alert. */
#define DOG_ID "stuart"

/* --- pins (see docs/05-hardware.md) --- */
static const int PIN_SDA = 21;
static const int PIN_SCL = 22;
static const int PIN_LED_STATUS = 4;  /* green: armed (user bench wiring) */
static const int PIN_LED_ALERT = 18;  /* red: alert raised (user bench wiring) */
static const int PIN_BUZZER = 19;     /* buzzer (user bench wiring) */
static const int PIN_SD_CS = 5;
static const int PIN_BATTERY = 34; /* ADC1, input-only */

/* --- MPU6050 --- */
static const uint8_t MPU_ADDRESS = 0x68;
static const uint8_t MPU_PWR_MGMT_1 = 0x6B;
static const uint8_t MPU_CONFIG = 0x1A;
static const uint8_t MPU_GYRO_CONFIG = 0x1B;
static const uint8_t MPU_ACCEL_CONFIG = 0x1C;
static const uint8_t MPU_ACCEL_CONFIG2 = 0x1D; /* MPU-6500/9250 only */
static const uint8_t MPU_ACCEL_XOUT_H = 0x3B;
static const uint8_t MPU_WHO_AM_I = 0x75;

/* The training data was recorded on a Shimmer3 in m/s^2 and deg/s.  The model's
 * thresholds are in those units, so the raw MPU6050 counts must be converted --
 * not merely scaled to "some consistent unit".  A wrong constant here does not
 * crash anything; it quietly moves every feature off the model's operating
 * point, which is the hardest class of bug to notice in the field.
 *
 * Ranges: +/-8 g covers the impulsive paw-strikes during a rapid turn.  The gyro
 * is configured at +/-2000 deg/s so it never wraps, but every reading is then
 * clamped to the training full scale (GYRO_TRAINING_FULL_SCALE_DPS, see
 * mpu_read_sample()) in the forest build only. */
static const float ACCEL_LSB_PER_G = 4096.0f;   /* +/-8 g  */
static const float GYRO_LSB_PER_DPS = 16.4f;    /* +/-2000 deg/s */
static const float GRAVITY_M_S2 = 9.80665f;

/* The Shimmer3 recordings the model was trained on saturate at +/-500 deg/s
 * (about 3% of spin samples sit on the rail).  A +/-2000 deg/s sensor reports
 * the real 600-900 deg/s peaks instead, which pushes max/RMS/kurtosis-type
 * features beyond anything the forest saw in training.  Clamping on the device
 * reproduces the training sensor's saturation, so the feature distribution
 * matches the one the model was fitted on.  It is done here, not in the
 * portable core, so host C/Python feature parity is untouched. */
static const float GYRO_TRAINING_FULL_SCALE_DPS = 500.0f;

/* Sampling period derived from the exported model, so retraining at a different
 * rate cannot leave the firmware sampling at the old one. */
static const uint32_t SAMPLE_PERIOD_US =
    (uint32_t)(1000000.0f / CA_SAMPLE_RATE_HZ + 0.5f);

/* --- BLE --- */
#define ALERT_SERVICE_UUID "6f1d0001-b5a3-f393-e0a9-e50e24dcca9e"
#define ALERT_CHAR_UUID "6f1d0002-b5a3-f393-e0a9-e50e24dcca9e"
#define STATUS_CHAR_UUID "6f1d0003-b5a3-f393-e0a9-e50e24dcca9e"

/* An alert is retransmitted until the phone acknowledges it, because a BLE
 * notification is fire-and-forget: the collar gets no indication that the
 * phone's app was foregrounded, or even that the packet was parsed.  The relay
 * de-duplicates on (dog_id, sequence, uptime), so repeats are harmless. */
static const uint32_t ALERT_RETRANSMIT_MS = 3000u;
static const uint8_t ALERT_MAX_RETRANSMITS = 10u;

/* Local annunciation when the phone has not acknowledged an alert.  The link is
 * most likely to be down in the ordinary case (dog in another room from the
 * phone), and then the collar's buzzer is the only path left. */
static const uint32_t ALERT_LOCAL_ALARM_AFTER_MS = 30000u;
static const uint32_t ALERT_LOCAL_ALARM_REPEAT_MS = 10000u;

/* ------------------------------------------------------------------------ */
/* state                                                                    */
/* ------------------------------------------------------------------------ */

static ca_ring g_ring;
static ca_verify_gate g_gate;
#if !CA_DETECTOR_TURN_ANGLE
static ca_scratch g_scratch;                    /* ~6.7 kB; must not be on a stack */
static ca_real g_features[CA_FEATURE_COUNT];
static ca_real g_window[CA_WINDOW_SAMPLES * CA_N_CHANNELS];
#endif

#if CA_DETECTOR_TURN_ANGLE
/* The turn-angle state is updated per sample, so it lives with the sampler on
 * core 0 and only the sampler writes it (loop() reads only the constant
 * Theta, through ca_ta_vote).  Each window end is handed to loop()
 * on core 1 as (count, Psi, cycles spent over the stride) under a spinlock;
 * loop() polls every ~5 ms against a 1.3 s stride, so a hand-off is never
 * overwritten before it is read in practice (a skipped one is counted). */
static ca_turn_angle g_ta;
static portMUX_TYPE g_ta_mux = portMUX_INITIALIZER_UNLOCKED;
static volatile uint32_t g_ta_windows = 0u;
static volatile float g_ta_psi = 0.0f;
static volatile uint32_t g_ta_stride_cycles = 0u;
#endif

static BLEServer *g_server = nullptr;
static BLECharacteristic *g_alert_characteristic = nullptr;
static BLECharacteristic *g_status_characteristic = nullptr;
static volatile bool g_phone_connected = false;

static uint32_t g_alert_sequence = 0u;
static bool g_alert_outstanding = false;
static uint32_t g_alert_last_sent_ms = 0u;
static uint8_t g_alert_send_count = 0u;
static uint32_t g_alert_raised_ms = 0u;
static uint32_t g_alert_last_local_alarm_ms = 0u;
static bool g_alert_local_alarm_sounded = false;
static char g_alert_payload[192];

static portMUX_TYPE g_timer_mux = portMUX_INITIALIZER_UNLOCKED;
static volatile bool g_sample_due = false;
static hw_timer_t *g_sample_timer = nullptr;

/* Explicit bench-only threshold mode. The 250 deg/s starting value is a
 * provisional demo setting, NOT a validated detector threshold. Calibrate it
 * from logged normal/target movement before making any performance claims. */
static volatile float g_latest_gyro_mag_dps = 0.0f;
static volatile uint32_t g_sample_counter = 0u;
static bool g_threshold_test_mode = false;
/* Non-null for an alert raised by a bench hook: the firmware string to send
 * instead of FIRMWARE_VERSION, so the relay can refuse it outside test mode. */
static const char *g_next_alert_test_firmware = nullptr;
static float g_test_gyro_threshold_dps = 250.0f;
static uint8_t g_test_consecutive_samples = 0u;
static uint32_t g_last_test_trigger_ms = 0u;
static uint32_t g_last_seen_sample_counter = 0u;
static uint32_t g_last_test_telemetry_ms = 0u;
static const uint8_t TEST_REQUIRED_CONSECUTIVE_SAMPLES = 3u;
static const uint32_t TEST_COOLDOWN_MS = 6000u;

static bool g_sd_available = false;

/* On-device performance counters, printed by the PERF serial command.  They
 * are what the paper reports as on-device cost, so they time exactly the work
 * done per stride: feature extraction, scaling/selection and the forest walk
 * (ring copy and gate excluded), plus the sampler's achieved rate and jitter
 * and the BLE alert -> relay ACK round trip. */
static uint32_t g_perf_windows = 0u;
static uint64_t g_perf_us_sum = 0u;
static uint64_t g_perf_us_sq_sum = 0u;
static uint32_t g_perf_us_max = 0u;
static uint32_t g_perf_us_min = UINT32_MAX;
static volatile uint32_t g_perf_samples = 0u;
static volatile uint32_t g_perf_missed = 0u;
static volatile uint32_t g_perf_first_sample_us = 0u;
static volatile uint32_t g_perf_last_sample_us = 0u;
static volatile uint32_t g_perf_interval_max_us = 0u;
static volatile uint32_t g_perf_late_intervals = 0u; /* > 1.5 x nominal period */
static uint32_t g_ack_pending_since_us = 0u;
static uint32_t g_ack_n = 0u;
static uint32_t g_ack_ms_sum = 0u;
static uint32_t g_ack_ms_max = 0u;
static uint32_t g_ack_ms_min = UINT32_MAX;

/* ------------------------------------------------------------------------ */
/* MPU6050                                                                  */
/* ------------------------------------------------------------------------ */

static void mpu_write(uint8_t reg, uint8_t value)
{
    Wire.beginTransmission(MPU_ADDRESS);
    Wire.write(reg);
    Wire.write(value);
    Wire.endTransmission();
}

static uint8_t mpu_read(uint8_t reg)
{
    Wire.beginTransmission(MPU_ADDRESS);
    Wire.write(reg);
    Wire.endTransmission(false);
    Wire.requestFrom((int)MPU_ADDRESS, 1);
    return Wire.available() ? Wire.read() : 0u;
}

static bool mpu_begin()
{
    Wire.begin(PIN_SDA, PIN_SCL, 400000);

    uint8_t who = mpu_read(MPU_WHO_AM_I);
    if (who != 0x68 && who != 0x70 && who != 0x71) {
        Serial.printf("MPU6050 WHO_AM_I returned 0x%02X; sensor not found\n", who);
        return false;
    }

    mpu_write(MPU_PWR_MGMT_1, 0x00); /* wake */
    delay(100);
    mpu_write(MPU_PWR_MGMT_1, 0x01); /* clock from the X gyro: more stable */

    /* DLPF at 21 Hz.  Sampling at 51.2 Hz puts Nyquist at 25.6 Hz, so anything
     * above that aliases straight into the band the spectral features read.
     * The spin's energy lives well below 10 Hz; the noise this removes is
     * collar rattle and paw impact ringing. */
    mpu_write(MPU_CONFIG, 0x04);

    /* On the MPU-6500/9250 class (WHO_AM_I 0x70 / 0x71) CONFIG's DLPF_CFG filters
     * only the gyro and temperature sensor; the accelerometer has its own DLPF in
     * ACCEL_CONFIG2 (0x1D), whose reset value leaves it at its widest bandwidth
     * (hundreds of Hz).  Without this write the accelerometer is sampled at
     * 51.2 Hz with no effective anti-alias filter.
     *   bits 7:4  reserved, 0
     *   bit  3    ACCEL_FCHOICE_B = 0  (use the DLPF, not the bypass)
     *   bits 2:0  A_DLPF_CFG = 4      (20 Hz, MPU-6500 register map rev 2.1;
     *                                  21.2 Hz, MPU-9250 register map rev 1.6)
     * The MPU-6050 has no register at 0x1D in this role, so it is skipped.
     * GYRO_CONFIG below writes FCHOICE_B = 00, which keeps the 6500's gyro on
     * the DLPF_CFG = 4 setting as well. */
    if (who == 0x70 || who == 0x71) {
        mpu_write(MPU_ACCEL_CONFIG2, 0x04);
    }

    mpu_write(MPU_ACCEL_CONFIG, 0x10); /* +/-8 g */
    mpu_write(MPU_GYRO_CONFIG, 0x18);  /* +/-2000 deg/s */
    delay(50);
    return true;
}

/* Read one sample into ax, ay, az (m/s^2), gx, gy, gz (deg/s). */
static bool mpu_read_sample(ca_real *out)
{
    Wire.beginTransmission(MPU_ADDRESS);
    Wire.write(MPU_ACCEL_XOUT_H);
    if (Wire.endTransmission(false) != 0) {
        return false;
    }
    /* 14 bytes: 6 accel, 2 temperature, 6 gyro. */
    if (Wire.requestFrom((int)MPU_ADDRESS, 14) != 14) {
        return false;
    }

    int16_t raw[7];
    for (int i = 0; i < 7; ++i) {
        raw[i] = (int16_t)((Wire.read() << 8) | Wire.read());
    }

    out[0] = ((ca_real)raw[0] / ACCEL_LSB_PER_G) * GRAVITY_M_S2;
    out[1] = ((ca_real)raw[1] / ACCEL_LSB_PER_G) * GRAVITY_M_S2;
    out[2] = ((ca_real)raw[2] / ACCEL_LSB_PER_G) * GRAVITY_M_S2;
    /* raw[3] is temperature, unused. */
    /* Forest build: clamp to the training sensor's full scale; see
     * GYRO_TRAINING_FULL_SCALE_DPS.  The turn-angle build reads the full
     * +/-2000 deg/s range unclamped: its rotation invariance assumes no axis
     * saturates, and clipping per axis would make a mounting rotation change
     * which components are cut. */
    for (int axis = 0; axis < 3; ++axis) {
        ca_real dps = (ca_real)raw[4 + axis] / GYRO_LSB_PER_DPS;
#if !CA_DETECTOR_TURN_ANGLE
        if (dps > GYRO_TRAINING_FULL_SCALE_DPS) dps = GYRO_TRAINING_FULL_SCALE_DPS;
        if (dps < -GYRO_TRAINING_FULL_SCALE_DPS) dps = -GYRO_TRAINING_FULL_SCALE_DPS;
#endif
        out[3 + axis] = dps;
    }
    return true;
}

/* ------------------------------------------------------------------------ */
/* BLE                                                                      */
/* ------------------------------------------------------------------------ */

class ConnectionCallbacks : public BLEServerCallbacks {
    void onConnect(BLEServer *server) override
    {
        (void)server;
        g_phone_connected = true;
        Serial.println("relay connected");
    }

    void onDisconnect(BLEServer *server) override
    {
        g_phone_connected = false;
        Serial.println("relay disconnected; re-advertising");
        /* Keep advertising: a collar that stops advertising after the phone
         * walks out of range is a collar that never reconnects. */
        server->startAdvertising();
    }
};

/* The phone writes the alert id back once it has taken responsibility for the
 * escalation.  Until then the collar keeps retransmitting. */
class AlertAckCallbacks : public BLECharacteristicCallbacks {
    void onWrite(BLECharacteristic *characteristic) override
    {
        String value = characteristic->getValue();
        if (value.startsWith("ACK:")) {
            Serial.printf("relay acknowledged: %s\n", value.c_str());
            if (g_ack_pending_since_us != 0u) {
                const uint32_t rtt_ms = (micros() - g_ack_pending_since_us) / 1000u;
                g_ack_pending_since_us = 0u;
                ++g_ack_n;
                g_ack_ms_sum += rtt_ms;
                if (rtt_ms > g_ack_ms_max) g_ack_ms_max = rtt_ms;
                if (rtt_ms < g_ack_ms_min) g_ack_ms_min = rtt_ms;
                Serial.printf("PERF ack_rtt_ms=%lu\n", (unsigned long)rtt_ms);
            }
            g_alert_outstanding = false;
            digitalWrite(PIN_LED_ALERT, LOW);
        }
    }
};

static void ble_begin()
{
    BLEDevice::init("AssistDogCollar-" DOG_ID);
    /* The alert JSON is ~130-160 bytes and the status JSON ~90 bytes, but the
     * default ATT MTU of 23 allows only 20-byte notifications, and notify()
     * silently truncates to MTU-3.  A central that does not raise the MTU itself
     * (Android without requestMtu()) would get truncated JSON, never ACK, and the
     * alert would be lost.  185 is the common iOS/Android ceiling and fits both
     * payloads.  The central still has to agree: the effective MTU is the
     * minimum of the two requests. */
    BLEDevice::setMTU(185);
    g_server = BLEDevice::createServer();
    g_server->setCallbacks(new ConnectionCallbacks());

    BLEService *service = g_server->createService(ALERT_SERVICE_UUID);

    g_alert_characteristic = service->createCharacteristic(
        ALERT_CHAR_UUID,
        BLECharacteristic::PROPERTY_READ | BLECharacteristic::PROPERTY_NOTIFY |
            BLECharacteristic::PROPERTY_WRITE);
    g_alert_characteristic->addDescriptor(new BLE2902());
    g_alert_characteristic->setCallbacks(new AlertAckCallbacks());

    g_status_characteristic = service->createCharacteristic(
        STATUS_CHAR_UUID,
        BLECharacteristic::PROPERTY_READ | BLECharacteristic::PROPERTY_NOTIFY);
    g_status_characteristic->addDescriptor(new BLE2902());

    service->start();

    BLEAdvertising *advertising = BLEDevice::getAdvertising();
    advertising->addServiceUUID(ALERT_SERVICE_UUID);
    advertising->setScanResponse(true);
    BLEDevice::startAdvertising();
    Serial.println("BLE advertising as AssistDogCollar-" DOG_ID);
}

static float battery_volts()
{
    /* 2:1 divider onto a 3.3 V, 12-bit ADC. */
    return (float)analogRead(PIN_BATTERY) * (3.3f / 4095.0f) * 2.0f;
}

static void publish_status()
{
    if (!g_phone_connected || g_status_characteristic == nullptr) {
        return;
    }
    char payload[128];
    snprintf(payload, sizeof(payload),
             "{\"dog_id\":\"%s\",\"uptime_ms\":%lu,\"battery_v\":%.2f,"
             "\"firmware\":\"%s\",\"sd\":%s}",
             DOG_ID, (unsigned long)millis(), battery_volts(), FIRMWARE_VERSION,
             g_sd_available ? "true" : "false");
    g_status_characteristic->setValue((uint8_t *)payload, strlen(payload));
    g_status_characteristic->notify();
}

/* ------------------------------------------------------------------------ */
/* alert emission                                                           */
/* ------------------------------------------------------------------------ */

static void log_line(const char *line)
{
    if (!g_sd_available) {
        return;
    }
    File file = SD.open("/alerts.log", FILE_APPEND);
    if (!file) {
        return;
    }
    file.println(line);
    file.close();
}

static void raise_alert(const ca_alert &alert)
{
    ++g_alert_sequence;

    /* The payload is exactly the DetectionEvent the relay expects; see
     * escalation/model.py.  uptime_ms is what makes the alert id stable across
     * retransmissions, so it must be the gate's firing time and not "now". */
    snprintf(g_alert_payload, sizeof(g_alert_payload),
             "{\"dog_id\":\"%s\",\"sequence\":%lu,\"device_uptime_ms\":%lu,"
             "\"confidence\":%.4f,\"votes\":%d,\"window_count\":%d,"
             "\"firmware_version\":\"%s\"}",
             DOG_ID, (unsigned long)g_alert_sequence,
             (unsigned long)alert.timestamp_ms, (double)alert.confidence,
             alert.votes, alert.window_count,
             g_next_alert_test_firmware != nullptr ? g_next_alert_test_firmware : FIRMWARE_VERSION);
    g_next_alert_test_firmware = nullptr;

    g_alert_outstanding = true;
    g_alert_send_count = 0u;
    g_alert_raised_ms = millis();
    g_alert_last_local_alarm_ms = 0u;
    g_alert_local_alarm_sounded = false;
    g_ack_pending_since_us = 0u;
    g_alert_last_sent_ms = 0u; /* forces an immediate first transmission */

    digitalWrite(PIN_LED_ALERT, HIGH);
    digitalWrite(PIN_LED_STATUS,LOW);
    /* A short local chirp: if a person is nearby, the fastest escalation path is
     * the one that does not involve a phone at all. */
    tone(PIN_BUZZER, 2000, 300);
    delay(300);
    digitalWrite(PIN_LED_ALERT, LOW);
    digitalWrite(PIN_LED_STATUS,HIGH);
    Serial.printf("ALERT %s\n", g_alert_payload);
    log_line(g_alert_payload);
}

static void reset_perf()
{
    g_perf_windows = 0u;
    g_perf_us_sum = 0u;
    g_perf_us_sq_sum = 0u;
    g_perf_us_max = 0u;
    g_perf_us_min = UINT32_MAX;
    g_perf_samples = 0u;
    g_perf_missed = 0u;
    g_perf_interval_max_us = 0u;
    g_perf_late_intervals = 0u;
    g_ack_n = 0u;
    g_ack_ms_sum = 0u;
    g_ack_ms_max = 0u;
    g_ack_ms_min = UINT32_MAX;
}

/* One machine-readable line; paste it into firmware/test/esp32_perf.txt. */
static void print_perf()
{
    const double n = (double)g_perf_windows;
    const double mean = n > 0 ? (double)g_perf_us_sum / n : 0.0;
    const double var = n > 1 ? ((double)g_perf_us_sq_sum - n * mean * mean) / (n - 1.0) : 0.0;
    const uint32_t samples = g_perf_samples;
    const double span_s = samples > 1u
        ? (double)(g_perf_last_sample_us - g_perf_first_sample_us) / 1e6 : 0.0;
    const double rate_hz = span_s > 0.0 ? (double)(samples - 1u) / span_s : 0.0;
    Serial.printf("PERF {\"cpu_mhz\":%lu,\"sketch_bytes\":%lu,\"free_sketch_bytes\":%lu,"
                  "\"heap_free\":%lu,\"heap_min_free\":%lu,"
                  "\"windows\":%lu,\"window_us_mean\":%.1f,\"window_us_sd\":%.1f,"
                  "\"window_us_min\":%lu,\"window_us_max\":%lu,"
                  "\"samples\":%lu,\"missed_reads\":%lu,\"rate_hz\":%.3f,"
                  "\"nominal_hz\":%.3f,\"interval_max_us\":%lu,\"late_intervals\":%lu,"
                  "\"acks\":%lu,\"ack_ms_mean\":%.1f,\"ack_ms_min\":%lu,\"ack_ms_max\":%lu}\n",
                  (unsigned long)getCpuFrequencyMhz(), (unsigned long)ESP.getSketchSize(),
                  (unsigned long)ESP.getFreeSketchSpace(), (unsigned long)ESP.getFreeHeap(),
                  (unsigned long)ESP.getMinFreeHeap(), (unsigned long)g_perf_windows, mean,
                  var > 0.0 ? sqrt(var) : 0.0,
                  (unsigned long)(g_perf_windows ? g_perf_us_min : 0u),
                  (unsigned long)g_perf_us_max, (unsigned long)samples,
                  (unsigned long)g_perf_missed, rate_hz, (double)CA_SAMPLE_RATE_HZ,
                  (unsigned long)g_perf_interval_max_us, (unsigned long)g_perf_late_intervals,
                  (unsigned long)g_ack_n, g_ack_n ? (double)g_ack_ms_sum / g_ack_n : 0.0,
                  (unsigned long)(g_ack_n ? g_ack_ms_min : 0u), (unsigned long)g_ack_ms_max);
}

/*
 * Serial commands.  PERF and PERF_RESET are always available.  The bench-only
 * hooks (TEST_ALERT, TEST_MODE, THRESHOLD, TEST_STATUS) exist only when built
 * with ENABLE_SERIAL_TEST_ALERTS: they bypass the classifier and test only
 * BLE -> relay -> backend -> dashboard, and the relay must run with --test-mode
 * to accept what they raise.
 */
static char g_serial_command[32];
static size_t g_serial_command_len = 0;

static void service_serial_test_command()
{
    while (Serial.available() > 0) {
        const char ch = (char)Serial.read();
        if (ch == '\r') {
            continue;
        }
        if (ch == '\n') {
            g_serial_command[g_serial_command_len] = '\0';
            if (strcmp(g_serial_command, "PERF") == 0) {
                print_perf();
            } else if (strcmp(g_serial_command, "PERF_RESET") == 0) {
                reset_perf();
                Serial.println("PERF counters reset");
#if ENABLE_SERIAL_TEST_ALERTS
            } else if (strcmp(g_serial_command, "TEST_MODE ON") == 0) {
                g_threshold_test_mode = true;
                g_test_consecutive_samples = 0u;
                g_last_seen_sample_counter = g_sample_counter;
                Serial.printf("THRESHOLD TEST MODE ON; gyro magnitude threshold=%.1f deg/s; %u consecutive samples\n",
                              g_test_gyro_threshold_dps, TEST_REQUIRED_CONSECUTIVE_SAMPLES);
                Serial.println("TEST ONLY: threshold trigger bypasses the ML classifier; not a validated detector");
            } else if (strcmp(g_serial_command, "TEST_MODE OFF") == 0) {
                g_threshold_test_mode = false;
                g_test_consecutive_samples = 0u;
                Serial.println("THRESHOLD TEST MODE OFF; ML classification resumed");
            } else if (strncmp(g_serial_command, "THRESHOLD ", 10) == 0) {
                char *end = nullptr;
                float value = strtof(g_serial_command + 10, &end);
                if (end != g_serial_command + 10 && *end == '\0' && value >= 20.0f && value <= 2000.0f) {
                    g_test_gyro_threshold_dps = value;
                    g_test_consecutive_samples = 0u;
                    Serial.printf("Test gyro magnitude threshold set to %.1f deg/s\n", g_test_gyro_threshold_dps);
                } else {
                    Serial.println("Usage: THRESHOLD <20..2000> (deg/s)");
                }
            } else if (strcmp(g_serial_command, "TEST_STATUS") == 0) {
                Serial.printf("test_mode=%s threshold=%.1f deg/s latest_gyro_magnitude=%.1f deg/s\n",
                              g_threshold_test_mode ? "ON" : "OFF", g_test_gyro_threshold_dps,
                              (double)g_latest_gyro_mag_dps);
            } else if (strcmp(g_serial_command, "TEST_ALERT") == 0) {
                if (!g_alert_outstanding) {
                    ca_alert test = {};
                    test.timestamp_ms = millis();
                    test.window_index = -1;
                    test.confidence = 0.95f;
                    test.votes = CA_VERIFY_K;
                    test.window_count = CA_VERIFY_N;
                    Serial.println("BENCH TEST: injecting a synthetic alert (classifier bypassed)");
                    g_next_alert_test_firmware = FIRMWARE_VERSION "-test-alert";
                    raise_alert(test);
                } else {
                    Serial.println("TEST_ALERT ignored: an alert is already outstanding");
                }
#endif
            } else if (g_serial_command_len > 0) {
                Serial.printf("Unknown serial command: %s\n", g_serial_command);
#if ENABLE_SERIAL_TEST_ALERTS
                Serial.println("Commands: PERF | PERF_RESET | TEST_ALERT | TEST_MODE ON | TEST_MODE OFF | THRESHOLD <deg/s> | TEST_STATUS");
#else
                Serial.println("Commands: PERF | PERF_RESET (test hooks need ENABLE_SERIAL_TEST_ALERTS)");
#endif
            }
            g_serial_command_len = 0;
        } else if (g_serial_command_len < sizeof(g_serial_command) - 1) {
            g_serial_command[g_serial_command_len++] = ch;
        }
    }
}

/* Sound the buzzer again while an alert has gone unacknowledged too long.
 *
 * Why: when the BLE link is down, nothing has left the collar, and the relay is
 * healthy and heartbeating with no open alert, so neither the relay's ladder nor
 * the backend watchdog can know an alert exists.  The only annunciation left is
 * on the collar.  A single chirp at raise time is easy to miss; a buzzer that
 * repeats every ALERT_LOCAL_ALARM_REPEAT_MS after ALERT_LOCAL_ALARM_AFTER_MS
 * without an ACK is not.  It stops only when the relay ACKs (there is no local
 * silence button yet). */
static void service_local_alarm(uint32_t now)
{
    if ((now - g_alert_raised_ms) < ALERT_LOCAL_ALARM_AFTER_MS) {
        return;
    }
    if (g_alert_local_alarm_sounded &&
        (now - g_alert_last_local_alarm_ms) < ALERT_LOCAL_ALARM_REPEAT_MS) {
        return;
    }
    g_alert_local_alarm_sounded = true;
    g_alert_last_local_alarm_ms = now;
    digitalWrite(PIN_LED_ALERT, HIGH); /* stays on until the ACK clears it */
    tone(PIN_BUZZER, 2000, 300);       /* non-blocking with a duration */
    Serial.println("alert unacknowledged; local alarm");
}

static void service_outstanding_alert()
{
    if (!g_alert_outstanding) {
        return;
    }
    const uint32_t now = millis();
    service_local_alarm(now);

    /* Only a notification actually sent over a live link counts as a
     * (re)transmission.  The earlier code advanced the counter on every 3 s
     * tick whether or not a phone was connected, so an alert raised while the
     * link was down was "given up" after ~30 s without ever being sent.  While
     * disconnected the alert therefore stays outstanding indefinitely, and the
     * first notification goes out as soon as the relay reconnects. */
    if (!g_phone_connected || g_alert_characteristic == nullptr) {
        return;
    }
    if (g_alert_last_sent_ms != 0u && (now - g_alert_last_sent_ms) < ALERT_RETRANSMIT_MS) {
        return;
    }
    if (g_alert_send_count >= ALERT_MAX_RETRANSMITS) {
        /* The relay received ALERT_MAX_RETRANSMITS copies over a live link and
         * acknowledged none, so it is refusing the alert (for example a test
         * alert outside --test-mode) or cannot parse it.  Repeating the same
         * bytes will not change that.  SD logging is disabled in this build, so
         * the serial console is the only record. */
        Serial.println("alert retransmission exhausted over a live link; relay never acknowledged");
        log_line("{\"event\":\"relay_never_acknowledged\"}");
        g_alert_outstanding = false;
        return;
    }

    g_alert_characteristic->setValue((uint8_t *)g_alert_payload, strlen(g_alert_payload));
    g_alert_characteristic->notify();
    if (g_ack_pending_since_us == 0u) {
        /* Round trip is timed from the first notification actually sent. */
        g_ack_pending_since_us = micros();
    }
    g_alert_last_sent_ms = now;
    ++g_alert_send_count;
}

/* ------------------------------------------------------------------------ */
/* sampling task (core 0)                                                   */
/* ------------------------------------------------------------------------ */

static void IRAM_ATTR on_sample_timer()
{
    portENTER_CRITICAL_ISR(&g_timer_mux);
    g_sample_due = true;
    portEXIT_CRITICAL_ISR(&g_timer_mux);
}

static void sampling_task(void *parameter)
{
    (void)parameter;
    ca_real sample[CA_N_CHANNELS];
    uint32_t missed = 0u;

    for (;;) {
        bool due;
        portENTER_CRITICAL(&g_timer_mux);
        due = g_sample_due;
        g_sample_due = false;
        portEXIT_CRITICAL(&g_timer_mux);

        if (!due) {
            /* Yield at the tick granularity; the timer will set the flag again
             * long before the next window is needed. */
            vTaskDelay(1);
            continue;
        }

        if (mpu_read_sample(sample)) {
            ca_ring_push(&g_ring, sample);
#if CA_DETECTOR_TURN_ANGLE
            {
                static uint32_t stride_cycles = 0u;
                ca_real psi;
                const uint32_t c0 = ESP.getCycleCount();
                const bool window_end = ca_ta_push(&g_ta, sample, &psi);
                stride_cycles += ESP.getCycleCount() - c0;
                if (window_end) {
                    portENTER_CRITICAL(&g_ta_mux);
                    g_ta_psi = psi;
                    g_ta_stride_cycles = stride_cycles;
                    g_ta_windows = g_ta_windows + 1u;
                    portEXIT_CRITICAL(&g_ta_mux);
                    stride_cycles = 0u;
                }
            }
#endif
            const uint32_t t_us = micros();
            if (g_perf_samples == 0u) {
                g_perf_first_sample_us = t_us;
            } else {
                const uint32_t dt = t_us - g_perf_last_sample_us;
                if (dt > g_perf_interval_max_us) g_perf_interval_max_us = dt;
                if (dt * 2u > SAMPLE_PERIOD_US * 3u) ++g_perf_late_intervals;
            }
            g_perf_last_sample_us = t_us;
            ++g_perf_samples;
            const float gx = (float)sample[3];
            const float gy = (float)sample[4];
            const float gz = (float)sample[5];
            g_latest_gyro_mag_dps = sqrtf(gx * gx + gy * gy + gz * gz);
            ++g_sample_counter;
        } else if ((++g_perf_missed, ++missed) % 50u == 1u) {
            /* An I2C read can fail transiently; a *sustained* failure means the
             * sensor has come loose, which is worth saying out loud rather than
             * silently classifying stale data. */
            Serial.printf("IMU read failed (%lu total)\n", (unsigned long)missed);
        }
    }
}

/* ------------------------------------------------------------------------ */
/* setup / loop (core 1)                                                    */
/* ------------------------------------------------------------------------ */

void setup()
{
    Serial.begin(115200);
    delay(200);
    Serial.println();
    Serial.println("Assistance-dog alert collar " FIRMWARE_VERSION);
    Serial.printf("model: %d trees, %d nodes, %d features\n", CA_N_TREES, CA_N_NODES,
                  CA_N_FEATURES);
    Serial.printf("gate: %d-of-%d at p>=%.2f, refractory %lu ms\n", CA_VERIFY_K,
                  CA_VERIFY_N, (double)CA_VOTE_THRESHOLD,
                  (unsigned long)CA_REFRACTORY_MS);
    Serial.printf("window: %d samples @ %.2f Hz, stride %d\n", CA_WINDOW_SAMPLES,
                  (double)CA_SAMPLE_RATE_HZ, CA_STRIDE_SAMPLES);

    pinMode(PIN_LED_STATUS, OUTPUT);
    pinMode(PIN_LED_ALERT, OUTPUT);
    pinMode(PIN_BUZZER, OUTPUT);
    digitalWrite(PIN_LED_STATUS, LOW);
    digitalWrite(PIN_LED_ALERT, LOW);

    ca_ring_init(&g_ring);
#if CA_DETECTOR_TURN_ANGLE
    /* Must precede the sampler task, which owns g_ta from then on. */
    if (!ca_ta_init(&g_ta, CA_SAMPLE_RATE_HZ, CA_TA_TURN_S, CA_TA_THETA_DEG, CA_TA_GRAVITY_SPAN_S,
                    CA_WINDOW_SAMPLES, CA_STRIDE_SAMPLES)) {
        Serial.println("turn-angle init failed (ring capacity)");
        for (;;) {
            digitalWrite(PIN_LED_ALERT, !digitalRead(PIN_LED_ALERT));
            delay(100);
        }
    }
    ca_verify_init_with(&g_gate, 1, 1, 0.5f, CA_REFRACTORY_MS);
    Serial.printf("detector: turn angle, T=%.1f s, Theta=%.0f deg (1-of-1 gate)\n",
                  (double)CA_TA_TURN_S, (double)CA_TA_THETA_DEG);
#else
    ca_verify_init(&g_gate);
#endif

    if (!mpu_begin()) {
        /* Without an IMU there is nothing to detect.  Blink the alert LED
         * forever rather than advertising a collar that cannot do its job. */
        for (;;) {
            digitalWrite(PIN_LED_ALERT, !digitalRead(PIN_LED_ALERT));
            delay(200);
        }
    }

#if ENABLE_SD_LOGGING
    g_sd_available = SD.begin(PIN_SD_CS);
    Serial.println(g_sd_available ? "SD card ready" : "SD card absent; not logging");
#else
    g_sd_available = false;
    Serial.println("SD logging disabled for this bench pin mapping (GPIO18/19 are used by LED/buzzer)");
#endif

    ble_begin();

    /* The sampler runs on core 0 so the 133-point DFTs on core 1 cannot stretch
     * the sampling interval.  Core 0 is not exclusive: Arduino-ESP32 also pins
     * the BT controller and Bluedroid host there. */
    /* Arduino-ESP32 core 3.x timer API: configure a 1 MHz timer (1 us/tick). */
    g_sample_timer = timerBegin(1000000);
    timerAttachInterrupt(g_sample_timer, &on_sample_timer);
    timerAlarm(g_sample_timer, SAMPLE_PERIOD_US, true, 0);

    xTaskCreatePinnedToCore(sampling_task, "imu", 4096, nullptr,
                            configMAX_PRIORITIES - 1, nullptr, 0);

    digitalWrite(PIN_LED_STATUS, HIGH);
    Serial.println("armed");
}

void loop()
{
    service_serial_test_command();
    static uint32_t last_classification_ms = 0u;
    static uint32_t last_status_ms = 0u;

    /* One classification per stride.  Working in milliseconds against millis()
     * rather than counting samples keeps the cadence right even if the sampler
     * drops a reading. */
    const uint32_t stride_ms =
        (uint32_t)(1000.0f * CA_STRIDE_SAMPLES / CA_SAMPLE_RATE_HZ);

    uint32_t now = millis();
#if CA_DETECTOR_TURN_ANGLE
    (void)last_classification_ms;
    (void)stride_ms;
    static uint32_t ta_seen = 0u;
    uint32_t ta_windows, ta_cycles;
    float ta_psi;
    portENTER_CRITICAL(&g_ta_mux);
    ta_windows = g_ta_windows;
    ta_psi = g_ta_psi;
    ta_cycles = g_ta_stride_cycles;
    portEXIT_CRITICAL(&g_ta_mux);
    if (!g_threshold_test_mode && ta_windows != ta_seen) {
        if (ta_windows - ta_seen > 1u) {
            Serial.printf("turn-angle: %lu window(s) not voted\n",
                          (unsigned long)(ta_windows - ta_seen - 1u));
        }
        ta_seen = ta_windows;
        /* PERF's window_us is, here, the sampler's ca_ta_push time over one stride. */
        const uint32_t dt_us = ta_cycles / getCpuFrequencyMhz();
        ++g_perf_windows;
        g_perf_us_sum += dt_us;
        g_perf_us_sq_sum += (uint64_t)dt_us * dt_us;
        if (dt_us > g_perf_us_max) g_perf_us_max = dt_us;
        if (dt_us < g_perf_us_min) g_perf_us_min = dt_us;
        ca_alert alert;
        if (ca_verify_push(&g_gate, ca_ta_vote(&g_ta, ta_psi), now, &alert)) {
            raise_alert(alert);
        }
    }
#else
    if (!g_threshold_test_mode && (now - last_classification_ms) >= stride_ms && ca_ring_ready(&g_ring)) {
        last_classification_ms = now;

        if (ca_ring_copy_window(&g_ring, g_window)) {
            ca_real selected[CA_N_FEATURES];
            const uint32_t t0_us = micros();
            if (ca_extract(g_window, CA_WINDOW_SAMPLES, CA_SAMPLE_RATE_HZ, &g_scratch,
                           g_features) == 0) {
                ca_prepare_features(g_features, selected);
                ca_real probability = ca_forest_predict(selected);
                const uint32_t dt_us = micros() - t0_us;
                ++g_perf_windows;
                g_perf_us_sum += dt_us;
                g_perf_us_sq_sum += (uint64_t)dt_us * dt_us;
                if (dt_us > g_perf_us_max) g_perf_us_max = dt_us;
                if (dt_us < g_perf_us_min) g_perf_us_min = dt_us;

                ca_alert alert;
                if (ca_verify_push(&g_gate, probability, now, &alert)) {
                    raise_alert(alert);
                }
            }
        }
        /* A torn window is simply skipped -- the next stride brings another. */
    }
#endif

    /* Threshold test mode consumes real IMU samples but deliberately bypasses
     * the ML classifier. Telemetry helps tune the provisional threshold. */
    const uint32_t samples_now = g_sample_counter;
    if (g_threshold_test_mode && samples_now != g_last_seen_sample_counter) {
        g_last_seen_sample_counter = samples_now;
        const float gyro_mag = g_latest_gyro_mag_dps;
        if (gyro_mag >= g_test_gyro_threshold_dps) {
            if (g_test_consecutive_samples < 255u) ++g_test_consecutive_samples;
        } else {
            g_test_consecutive_samples = 0u;
        }

        if ((now - g_last_test_telemetry_ms) >= 500u) {
            g_last_test_telemetry_ms = now;
            Serial.printf("TEST IMU: gyro_mag=%.1f deg/s threshold=%.1f deg/s consecutive=%u/%u\n",
                          (double)gyro_mag, (double)g_test_gyro_threshold_dps,
                          g_test_consecutive_samples, TEST_REQUIRED_CONSECUTIVE_SAMPLES);
        }

        if (g_test_consecutive_samples >= TEST_REQUIRED_CONSECUTIVE_SAMPLES &&
            !g_alert_outstanding && (now - g_last_test_trigger_ms) >= TEST_COOLDOWN_MS) {
            ca_alert test = {};
            test.timestamp_ms = now;
            test.window_index = -1;
            /* Relay currently enforces a minimum confidence. This value is a
             * compatibility placeholder, NOT an ML probability. Firmware version
             * marks this as threshold-test mode in the alert payload. */
            test.confidence = 0.95f;
            test.votes = TEST_REQUIRED_CONSECUTIVE_SAMPLES;
            test.window_count = TEST_REQUIRED_CONSECUTIVE_SAMPLES;
            g_next_alert_test_firmware = FIRMWARE_VERSION "-threshold-test";
            g_last_test_trigger_ms = now;
            g_test_consecutive_samples = 0u;
            Serial.println("THRESHOLD TEST TRIGGER: real IMU threshold crossed; ML bypassed");
            raise_alert(test);
        }
    }

    service_outstanding_alert();

    if ((now - last_status_ms) >= 15000u) {
        last_status_ms = now;
        publish_status();
    }

    delay(5);
}

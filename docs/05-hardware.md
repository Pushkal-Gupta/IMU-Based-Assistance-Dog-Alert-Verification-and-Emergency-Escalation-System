# Hardware

The collar reuses the ESP32 + MPU6050 stack from the team's previous
crash-detection project. A bench prototype (ESP32 DevKit with an MPU-6500-class
breakout) was built and run end to end; it was never worn by a dog, nothing on
it was measured, and the board has since been returned. See
[§7](#7-what-is-estimated-and-what-is-measured).

---

## 1. Bill of materials

| # | Component | Purpose | Approx. ₹ |
|---|---|---|---|
| 1 | ESP32-WROOM-32 DevKit v1 | MCU, BLE, dual core | 350 |
| 2 | MPU6050 6-axis IMU | 3-axis accel + 3-axis gyro | 120 |
| 3 | MicroSD card module (SPI) | Local alert log when the phone is unreachable | 90 |
| 4 | 3.7 V Li-Po, 1200 mAh + TP4056 | Power and charging | 450 |
| 5 | LEDs (red, green) + 220 Ω | Status and alert indication | 20 |
| 6 | Active buzzer | Local audible alert | 30 |
| 7 | Collar strap, enclosure, wiring | Mechanical | 300 |
| | **Total** | | **≈ ₹1360** |

Deliberately absent, unlike the previous project:

- **No GPS on the collar.** The phone already has one, is better at it, and is
  where the escalation message is composed. A second GPS would cost ~37 mA
  continuously — more than everything else combined.
- **No GSM module.** The relay handles cellular. A SIM900A draws 2 A peaks and
  needs its own supply; nothing a dog should wear.
- **No vibration sensor.** The IMU covers the same signal with more information.

---

## 2. Pin map

The design pin map below assumed an SD card on the VSPI pins. The bench
prototype, and `collar.ino` as committed, use GPIO 4/18/19 for the indicators
instead, so **SD logging is disabled** (`ENABLE_SD_LOGGING 0`): GPIO 18/19 would
clash with the SPI bus. [LOCAL_HARDWARE_SETUP.md](../LOCAL_HARDWARE_SETUP.md)
has the bench wiring.

| ESP32 pin | Design | Bench prototype / `collar.ino` | Bus |
|---|---|---|---|
| GPIO 21 | IMU SDA | IMU SDA | I²C, 400 kHz |
| GPIO 22 | IMU SCL | IMU SCL | I²C |
| GPIO 5 | SD card CS | — (SD disabled) | SPI |
| GPIO 23 | SD card MOSI | — | SPI |
| GPIO 19 | SD card MISO | Buzzer | SPI / GPIO |
| GPIO 18 | SD card SCK | Red LED (alert) → 220 Ω → GND | SPI / GPIO |
| GPIO 27 | Green LED (armed) | — | GPIO |
| GPIO 26 | Red LED (alert) | — | GPIO |
| GPIO 14 | Active buzzer | — | GPIO |
| GPIO 4 | — | Green LED (armed) → 220 Ω → GND | GPIO |
| GPIO 34 | Battery sense, 2:1 divider | Battery sense (not wired on the bench) | ADC1, input-only |
| 3V3 / GND | IMU, SD module, indicators | IMU, indicators | Power |

GPIO 34 is input-only, which is what it is for. The ADC2 pins are unusable while
Wi-Fi or BLE is active — a classic ESP32 trap and the reason battery sense is on
ADC1.

```
            ┌──────────────────┐
  MPU6050   │                  │   3.3 V ──┬── MPU6050 VCC
  SDA ──────┤ 21          5 ├──── SD CS    ├── SD VCC
  SCL ──────┤ 22         23 ├──── SD MOSI  └── (LEDs via 220 Ω)
            │            19 ├──── SD MISO
  Green ────┤ 27         18 ├──── SD SCK
  Red   ────┤ 26            │
  Buzzer ───┤ 14         34 ├──── batt sense ── 100k ─┬─ V+
            │      ESP32    │                    100k ┴─ GND
            └──────────────────┘
```

4.7 kΩ pull-ups on SDA and SCL. Most MPU6050 breakout boards include them; if two
I²C devices are ever added, remove the duplicates.

---

## 3. IMU configuration

`mpu_begin()` in `collar.ino` accepts WHO_AM_I 0x68 (MPU6050) and 0x70/0x71
(MPU-6500/9250 class; the bench breakout reported 0x70). Full-scale settings use
the same registers on both families; the accelerometer low-pass filter does not.

| Register | Value | Why |
|---|---|---|
| `PWR_MGMT_1` | `0x01` | Clock from the X gyro — more stable than the internal oscillator |
| `CONFIG` (DLPF) | `0x04` (≈ 20 Hz) | Sampling at 51.2 Hz puts Nyquist at 25.6 Hz. Anything above that **aliases into the band the spectral features read.** The spin's energy is below 10 Hz; what this removes is collar rattle and paw-impact ringing. On the MPU6050 this filters gyro and accelerometer; on the 6500/9250 it filters **only the gyro** |
| `ACCEL_CONFIG2` (0x1D) | `0x04`, 6500/9250 only | `ACCEL_FCHOICE_B = 0`, `A_DLPF_CFG = 4`: accelerometer DLPF at 20 Hz (MPU-6500 register map) / 21.2 Hz (MPU-9250). Without it the 6500's accelerometer runs at its reset bandwidth of hundreds of Hz with no effective anti-alias filter |
| `ACCEL_CONFIG` | `0x10` (±8 g) | Covers impulsive paw strikes during a rapid turn |
| `GYRO_CONFIG` | `0x18` (±2000 °/s) | Never wraps. Readings are then **clamped to ±500 °/s** in `mpu_read_sample()` (below) |

**Gyro clamp.** The Shimmer3 training data saturate at ±500 °/s (about 3% of
spin samples sit on the rail). A ±2000 °/s sensor reports the real peaks above
that, which push max/RMS/kurtosis-type features outside anything the model saw.
The firmware clamps every gyro axis to ±500 °/s so the on-device feature
distribution reproduces the training sensor's saturation. The clamp is in the
Arduino glue, not in the portable C core, so host C/Python parity is unchanged.
Whether an unclamped ±2000 °/s sensor would do better cannot be evaluated from
data that are already clipped at 500 °/s.

### 3.1 Unit conversion — the most dangerous constant in the firmware

The model was trained on Shimmer3 data in **m/s²** and **deg/s**. Its thresholds
are in those units.

```c
accel_m_s2 = (raw / 4096.0f) * 9.80665f;   /* ±8 g      → LSB/g   = 4096  */
gyro_dps   =  raw / 16.4f;                 /* ±2000 °/s → LSB/dps = 16.4  */
```

A wrong constant here crashes nothing. It quietly moves every feature off the
model's operating point, and the collar keeps running, keeps reporting
confidences, and detects nothing. This is the hardest class of bug to notice in
the field, which is why the conversion is documented at the constant itself and
again here.

---

## 4. Power budget (datasheet estimate, not measured)

**Estimated from datasheet figures; no current was ever measured.** This
replaces an earlier table whose rows (80 mA while connected) contradicted its
own total (50 mA, ≈ 24 h). The firmware as committed never sleeps, runs the CPU
at 240 MHz, keeps the green LED on and holds a BLE connection, so the estimate
is for that configuration.

| Component | Assumed average current | Source / assumption |
|---|---|---|
| ESP32 at 240 MHz, no sleep, BLE connected | 40–70 mA | ESP32 datasheet (modem-sleep 240 MHz range plus periodic BLE connection events) |
| IMU, gyro + accelerometer on | 3.4–3.9 mA | MPU-6500 / MPU6050 datasheets |
| Green LED, always on | 5–10 mA | 220 Ω from 3.3 V |
| DevKit regulator and USB-UART bridge overhead | 5–10 mA | DevKit board, not a bare module |
| Alert-time LEDs and buzzer | negligible on average | seconds per alert |
| **Average, as built** | **≈ 55–90 mA** | |

At 1200 mAh, with 80–85% usable capacity: **≈ 11–18 h**. That is not a full
day's wear plus a night.

The dominant cost is the always-on ESP32 (CPU and radio), not the sensing and
not the classifier: the per-window compute is estimated at 6–12 ms of every
1.31 s stride (`firmware/test/esp32_cycles.json`, estimated from compiled code,
not measured). Light sleep between strides, a lower CPU clock, a blinking
rather than steady LED and a bare module instead of a DevKit are the obvious
levers; none is implemented.

---

## 5. Firmware footprint

| Item | Size |
|---|---|
| Forest tables (32 trees, 2880 nodes) | ≈ 39.6 KiB flash (.rodata) |
| `ca_scratch` working buffers | 6.6 KiB RAM (6,724 B) |
| Ring buffer (`g_ring`) | 4.7 KiB RAM (4,804 B) |
| Feature vector (159 × 4 B) | 0.6 KiB RAM |

Figures from the ESP32 cross-compile (`make esp32-size` →
`firmware/test/esp32_build.json`). `ca_scratch` is a file-scope static, not a
stack local: 6.6 KiB would overflow a default 4 KiB FreeRTOS task stack.

---

## 6. Core assignment

| Core | Task | Priority |
|---|---|---|
| 0 | IMU sampling, driven by a hardware timer | `configMAX_PRIORITIES - 1` |
| 1 | Feature extraction, inference, BLE, SD | default (`loop()`) |

The frequency features assume a uniform 51.2 Hz interval, so sampling jitter
distorts them directly. The sampler is not alone on core 0: Arduino-ESP32 pins
the BT controller and Bluedroid host there too. It polls a timer flag at the
1 kHz FreeRTOS tick, so up to 1 ms of jitter is expected. The eight 133-point DFTs — the
most expensive thing the collar does — stay on core 1 where being late costs
latency rather than correctness.

---

## 7. What is estimated and what is measured

**A bench prototype was built, but nothing on it was measured.** It was an
ESP32 DevKit with an MPU-6500-class breakout (WHO_AM_I 0x70), two LEDs and a
buzzer, wired as in [LOCAL_HARDWARE_SETUP.md](../LOCAL_HARDWARE_SETUP.md). It
confirmed that the firmware boots, samples the IMU and carries a bench
`TEST_ALERT` over BLE to the relay, the backend and the dashboard. It was never
worn by a dog, no `PERF` timing, current or BLE-range data were captured, and
the board has since been returned. Every current, runtime and cost figure on
this page is an estimate.

The firmware changes made after the board was returned (alert retransmission
while disconnected and the repeating local buzzer, the ±500 °/s gyro clamp,
`ACCEL_CONFIG2`, the 185-byte MTU request, test hooks off by default) are
**compiled for the ESP32, untested on hardware**.

What *is* verified: the algorithmic core compiles as portable C and passes 240
checks against golden vectors from the real dataset, with zero vote-decision
disagreements against scikit-learn
([07-evaluation.md §7](07-evaluation.md#7-on-device-parity)).

What is not:

| Unverified | Risk |
|---|---|
| Execution timing on real silicon | 6–12 ms per window at 240 MHz, estimated from compiled code (`firmware/test/esp32_cycles.json`); unmeasured |
| **MPU6050/6500 vs Shimmer3 response** | **Highest risk.** Different noise floor, DLPF characteristic, range and mounting. The sensor-transfer simulation finds collar rotation, not sensor noise, to be the dominant risk. May require retraining on collar data |
| BLE range and reconnection with a dog outdoors | Unknown |
| Battery life | Calculated, not run down |
| Sampling jitter under load | Assumed uniform |
| Enclosure, ingress protection, comfort, welfare in wear | Not addressed |

The first hardware step should be recording a dog performing cued spins with a
Shimmer3 and an MPU6050 collar **simultaneously**, and comparing the feature
distributions. If they differ materially, the model must be retrained.

---

## 8. Assembly notes

1. Flash before assembly — the USB port is awkward once the collar is closed.
2. Mount the IMU **rigidly** to the strap. A sensor that can shift relative to the
   collar adds motion the model has never seen.
3. **Orientation matters.** Only six of the twenty features the shipped model
   uses are rotation-invariant magnitudes (`amag_*`, `gmag_*`); the other
   fourteen are per-axis (`ax_*`, `az_*`, `gx_*`, …), so the learned model
   depends on how the IMU sits relative to the dog. In the sensor-transfer
   simulation a 90° rotation about one axis cut event recall from about 0.90 to
   about 0.63 (`ml/canine_alert/robustness.py`; current numbers in the paper).
   Mount the IMU in the training orientation, and mark it on the enclosure,
   until rotation augmentation or a magnitude-only model is shipped.
4. The buzzer chirps once when an alert is raised and, if the relay has not
   acknowledged it after 30 s (typically because the phone is out of range),
   repeats every 10 s until it does. If a person is nearby, that is the fastest
   route to help. There is no local silence button yet.
5. Keep the battery and charging circuit away from the dog's skin, and fuse the
   Li-Po. This is an animal welfare requirement, not an electrical preference.

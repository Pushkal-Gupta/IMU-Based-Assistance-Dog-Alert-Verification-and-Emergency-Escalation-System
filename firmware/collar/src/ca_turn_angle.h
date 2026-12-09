/* Turn-angle (TA) detector -- streaming C port of ml/canine_alert/turn_angle.py.
 *
 * A spin is net rotation about the vertical.  Per IMU sample:
 *
 *     g_hat(i) = unit vector of the trailing mean of the accelerometer over the
 *                last round(gravity_span_s * fs) samples (fewer at stream start)
 *     w_v(i)   = gyro(i) . g_hat(i)                       deg/s about the vertical
 *     Psi_T    = sum of w_v over the last round(T * fs) samples, divided by fs
 *
 * and at every window end (sample counts width, width + stride, ...: the same
 * instants at which the forest pipeline classifies a window) the detector
 * votes |Psi_T| >= Theta.  The vote goes through the shipped gate as a 1-of-1
 * policy (ca_verify_init_with(gate, 1, 1, 0.5, refractory)), exactly as the
 * Python reference reuses VerificationGate, so only the evidence differs.
 *
 * Fixed memory: two ring buffers sized at compile time (CA_TA_MAX_TURN_SAMPLES,
 * CA_TA_MAX_GRAVITY_SAMPLES), running sums, no dynamic allocation, O(1) work
 * per sample (plus an amortised O(1) exact resynchronisation, see the .c).
 * Single-precision ca_real, as on the ESP32's single-precision FPU.
 *
 * Portable C99; firmware/test/test_ta.c checks it against the Python reference
 * on all 78 recordings.
 */

#ifndef CA_TURN_ANGLE_H
#define CA_TURN_ANGLE_H

#include <stdbool.h>
#include <stdint.h>

#include "ca_features.h" /* ca_real, CA_N_CHANNELS */

#ifdef __cplusplus
extern "C" {
#endif

/* Fixed point (post hoc; seen in the exploratory probe), docs/12-analysis-plan.md. */
#define CA_TA_TURN_S 3.0
#define CA_TA_THETA_DEG 360.0
/* Gravity-estimate span: a fixed design choice of the reference, not tuned. */
#define CA_TA_GRAVITY_SPAN_S 1.0

/* Ring capacities.  The defaults hold T = 3 s and a 1 s gravity span at up to
 * ~53 Hz (154 and 51 samples at the collar's 51.2 Hz), with no slack spent on
 * the post-hoc T grid; build with -DCA_TA_MAX_TURN_SAMPLES=256 for T = 5 s. */
#ifndef CA_TA_MAX_TURN_SAMPLES
#define CA_TA_MAX_TURN_SAMPLES 160
#endif
#ifndef CA_TA_MAX_GRAVITY_SAMPLES
#define CA_TA_MAX_GRAVITY_SAMPLES 56
#endif

typedef struct {
    /* configuration, fixed by ca_ta_init */
    ca_real fs_hz;
    ca_real theta_deg;
    uint16_t turn_n;    /* round(T * fs) */
    uint16_t gravity_n; /* round(gravity_span_s * fs) */
    uint16_t window_n;  /* samples before the first vote */
    uint16_t stride_n;  /* samples between votes */
    bool resync;        /* periodic exact recompute of the running sums */

    /* gravity: trailing accelerometer samples and their running sum */
    ca_real acc[CA_TA_MAX_GRAVITY_SAMPLES][3];
    ca_real acc_sum[3];
    uint16_t acc_head;
    uint16_t acc_count;

    /* turn: trailing vertical rates and their running sum */
    ca_real rate[CA_TA_MAX_TURN_SAMPLES];
    ca_real rate_sum;
    uint16_t rate_head;
    uint16_t rate_count;

    uint32_t n_samples;  /* samples ever pushed (wraps after ~2.6 years) */
    uint32_t next_end;   /* sample count of the next window end */
} ca_turn_angle;

/* Configure.  fs and the spans are taken in double only here, once, so that the
 * sample counts are rounded exactly as Python's round() does (half to even).
 * Returns false, leaving the detector unusable, if a ring would overflow or a
 * count is zero. */
bool ca_ta_init(ca_turn_angle *ta, double fs_hz, double turn_s, double theta_deg,
                double gravity_span_s, uint16_t window_samples, uint16_t stride_samples);

/* Clear the history; keep the configuration. */
void ca_ta_reset(ca_turn_angle *ta);

/* Feed one sample (ax, ay, az, gx, gy, gz; accelerometer in any unit, gyro in
 * deg/s).  Returns true when this sample completes a window, and then writes
 * Psi_T in degrees to *psi_deg (if non-NULL). */
bool ca_ta_push(ca_turn_angle *ta, const ca_real *sample, ca_real *psi_deg);

/* The vote: 1 if |psi_deg| >= Theta, else 0, as a probability for the gate. */
ca_real ca_ta_vote(const ca_turn_angle *ta, ca_real psi_deg);

#ifdef __cplusplus
}
#endif

#endif /* CA_TURN_ANGLE_H */

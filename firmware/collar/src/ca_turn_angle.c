/* Turn-angle detector -- see ca_turn_angle.h.
 *
 * Why the running sums are resynchronised
 * ---------------------------------------
 * Both trailing quantities are sliding sums: add the new value, subtract the
 * one leaving the window.  In exact arithmetic the subtraction cancels the
 * earlier addition; in float32 each add and each subtract rounds, so the sum
 * carries a rounding error that is never removed, only added to.  The Python
 * reference does not have the problem in practice (float64 prefix sums over a
 * recording of minutes), but the collar is worn for days: at 51.2 Hz that is
 * 4.4 million add/subtract pairs a day, and the error performs a random walk
 * (or, if the signal has a bias, a drift) whose size grows with wear time,
 * not with the window.  An error in rate_sum is an error in Psi directly; an
 * error in acc_sum tilts g_hat.
 *
 * Fix: every time a ring wraps (once per n samples) the sum is recomputed
 * exactly from the ring contents.  That costs n adds per n samples, i.e. one
 * add per sample amortised, and bounds the error by that of one fresh n-term
 * sum plus at most n slide steps -- a bound that does not depend on how long
 * the collar has been on.  firmware/test/test_ta.c checks this over 24 h of
 * replayed data, with the resync on and off.
 *
 * Kahan (compensated) summation was the alternative.  It roughly doubles the
 * per-sample floating-point work, its compensation term is silently deleted by
 * any value-unsafe optimisation (-ffast-math, -fassociative-math), and its
 * error bound is still proportional to the sum of |x| over every value ever
 * added, which grows with wear time.  The resync is cheaper, cannot be
 * optimised away, and gives a bound independent of time.
 */

#include "ca_turn_angle.h"

#include <math.h>
#include <string.h>

void ca_ta_reset(ca_turn_angle *ta)
{
    memset(ta->acc, 0, sizeof(ta->acc));
    memset(ta->acc_sum, 0, sizeof(ta->acc_sum));
    memset(ta->rate, 0, sizeof(ta->rate));
    ta->rate_sum = 0.0f;
    ta->acc_head = ta->acc_count = 0u;
    ta->rate_head = ta->rate_count = 0u;
    ta->n_samples = 0u;
    ta->next_end = ta->window_n;
}

bool ca_ta_init(ca_turn_angle *ta, double fs_hz, double turn_s, double theta_deg,
                double gravity_span_s, uint16_t window_samples, uint16_t stride_samples)
{
    /* nearbyint in the default rounding mode is round-half-to-even, which is
     * what Python's round() does; the products are formed in double, as in
     * Python, so e.g. 3 * 51.2 = 153.60000000000002 rounds to the same 154. */
    const double turn_n = nearbyint(turn_s * fs_hz);
    double gravity_n = nearbyint(gravity_span_s * fs_hz);
    if (gravity_n < 1.0) {
        gravity_n = 1.0; /* max(1, ...) in gravity_direction() */
    }
    memset(ta, 0, sizeof(*ta));
    if (!(fs_hz > 0.0) || turn_n < 1.0 || turn_n > CA_TA_MAX_TURN_SAMPLES ||
        gravity_n > CA_TA_MAX_GRAVITY_SAMPLES || window_samples == 0u || stride_samples == 0u) {
        return false;
    }
    ta->fs_hz = (ca_real)fs_hz;
    ta->theta_deg = (ca_real)theta_deg;
    ta->turn_n = (uint16_t)turn_n;
    ta->gravity_n = (uint16_t)gravity_n;
    ta->window_n = window_samples;
    ta->stride_n = stride_samples;
    ta->resync = true;
    ca_ta_reset(ta);
    return true;
}

bool ca_ta_push(ca_turn_angle *ta, const ca_real *sample, ca_real *psi_deg)
{
    /* --- gravity: trailing mean of the accelerometer ------------------- */
    ca_real *slot = ta->acc[ta->acc_head];
    if (ta->acc_count == ta->gravity_n) {
        ta->acc_sum[0] -= slot[0];
        ta->acc_sum[1] -= slot[1];
        ta->acc_sum[2] -= slot[2];
    } else {
        ++ta->acc_count;
    }
    slot[0] = sample[0];
    slot[1] = sample[1];
    slot[2] = sample[2];
    ta->acc_sum[0] += sample[0];
    ta->acc_sum[1] += sample[1];
    ta->acc_sum[2] += sample[2];
    if (++ta->acc_head == ta->gravity_n) {
        ta->acc_head = 0u;
        if (ta->resync) { /* the ring is full here: acc_count == gravity_n */
            ca_real s0 = 0.0f, s1 = 0.0f, s2 = 0.0f;
            for (uint16_t i = 0u; i < ta->gravity_n; ++i) {
                s0 += ta->acc[i][0];
                s1 += ta->acc[i][1];
                s2 += ta->acc[i][2];
            }
            ta->acc_sum[0] = s0;
            ta->acc_sum[1] = s1;
            ta->acc_sum[2] = s2;
        }
    }

    /* g_hat = mean / max(|mean|, 1e-9) = sum / max(|sum|, count * 1e-9): the
     * 1/count of the mean cancels, which saves a divide per sample. */
    const ca_real sx = ta->acc_sum[0], sy = ta->acc_sum[1], sz = ta->acc_sum[2];
    ca_real norm = sqrtf(sx * sx + sy * sy + sz * sz);
    const ca_real floor_norm = (ca_real)ta->acc_count * 1e-9f;
    if (norm < floor_norm) {
        norm = floor_norm;
    }
    const ca_real w_v = (sample[3] * sx + sample[4] * sy + sample[5] * sz) / norm;

    /* --- turn: trailing sum of the vertical rate ----------------------- */
    if (ta->rate_count == ta->turn_n) {
        ta->rate_sum -= ta->rate[ta->rate_head];
    } else {
        ++ta->rate_count;
    }
    ta->rate[ta->rate_head] = w_v;
    ta->rate_sum += w_v;
    if (++ta->rate_head == ta->turn_n) {
        ta->rate_head = 0u;
        if (ta->resync) {
            ca_real s = 0.0f;
            for (uint16_t i = 0u; i < ta->turn_n; ++i) {
                s += ta->rate[i];
            }
            ta->rate_sum = s;
        }
    }

    /* --- window end ----------------------------------------------------- */
    /* Unsigned equality stays correct when both counters wrap at 2^32. */
    if (++ta->n_samples != ta->next_end) {
        return false;
    }
    ta->next_end += ta->stride_n;
    if (psi_deg != NULL) {
        *psi_deg = ta->rate_sum / ta->fs_hz;
    }
    return true;
}

ca_real ca_ta_vote(const ca_turn_angle *ta, ca_real psi_deg)
{
    return (fabsf(psi_deg) >= ta->theta_deg) ? 1.0f : 0.0f;
}

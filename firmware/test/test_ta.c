/* Host parity test of the turn-angle detector (ca_turn_angle.c).
 *
 * Reads ta_vectors.bin (ml/scripts/export_ta_vectors.py): for each of the 78
 * recordings the raw samples and the Python reference's Psi_T, alert times and
 * scorer outcome.  Streams the samples through ca_turn_angle + the shipped
 * gate (ca_verify, 1-of-1, 60 s refractory) and checks
 *
 *   1. the configuration: sample counts rounded as Python rounds them;
 *   2. Psi_T at every window end: max |C float32 - Python float64|, split into
 *      the part due to float32 input (a double-precision reference on the same
 *      float32 samples) and the part due to float32 arithmetic;
 *   3. the alert times, sample for sample;
 *   4. the scorer outcome (spins detected, episodes detected, false alarms,
 *      duplicates), re-scored here from the C alerts with the exported spans;
 *   5. long wear: the 78 recordings replayed back to back for 24 h, Psi_T from
 *      the float32 running sums with and without the periodic resync, against
 *      an exact double recomputation at every window end.
 *
 * Text goes to stdout (the Makefile writes it to ta_parity.log); the last line
 * is "RESULT {json}" for tools/esp32_cycle_estimate.py --turn-angle.
 *
 *   make ta
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../collar/src/ca_turn_angle.h"
#include "../collar/src/ca_verify.h"

#define PSI_TOLERANCE_DEG 0.5 /* far below any decision-relevant margin */
#define WEAR_HOURS 24.0

typedef struct {
    char id[128];
    double fs;
    uint32_t window_n, stride_n, turn_n, gravity_n;
    uint32_t n_samples;
    float *samples;
    uint32_t n_windows;
    uint32_t *end_index;
    double *psi;
    uint32_t n_alerts;
    double *alerts;
    uint32_t n_spins;
    double *spin_spans;
    uint32_t n_episodes;
    double *episode_spans;
    int32_t ref_outcome[4]; /* spins_detected, episodes_detected, FA, duplicates */
} record;

static FILE *g_in;

static void must_read(void *dst, size_t size, size_t count)
{
    if (count && fread(dst, size, count, g_in) != count) {
        fprintf(stderr, "ta_vectors.bin is truncated\n");
        exit(2);
    }
}

static void *must_alloc(size_t bytes)
{
    void *p = malloc(bytes ? bytes : 1u);
    if (!p) {
        fprintf(stderr, "out of memory\n");
        exit(2);
    }
    return p;
}

static uint32_t read_u32(void)
{
    uint32_t v;
    must_read(&v, sizeof v, 1);
    return v;
}

static double *read_f64s(uint32_t n)
{
    double *p = must_alloc(sizeof(double) * n);
    must_read(p, sizeof(double), n);
    return p;
}

static void read_record(record *r)
{
    uint32_t len = read_u32();
    if (len >= sizeof r->id) {
        fprintf(stderr, "record id too long\n");
        exit(2);
    }
    must_read(r->id, 1, len);
    r->id[len] = '\0';
    must_read(&r->fs, sizeof(double), 1);
    r->window_n = read_u32();
    r->stride_n = read_u32();
    r->turn_n = read_u32();
    r->gravity_n = read_u32();
    r->n_samples = read_u32();
    r->samples = must_alloc(sizeof(float) * 6u * r->n_samples);
    must_read(r->samples, sizeof(float), 6u * (size_t)r->n_samples);
    r->n_windows = read_u32();
    r->end_index = must_alloc(sizeof(uint32_t) * r->n_windows);
    must_read(r->end_index, sizeof(uint32_t), r->n_windows);
    r->psi = read_f64s(r->n_windows);
    r->n_alerts = read_u32();
    r->alerts = read_f64s(r->n_alerts);
    r->n_spins = read_u32();
    r->spin_spans = read_f64s(2u * r->n_spins);
    r->n_episodes = read_u32();
    r->episode_spans = read_f64s(2u * r->n_episodes);
    must_read(r->ref_outcome, sizeof(int32_t), 4);
}

/* Same rules as canine_alert.streaming.score_alerts (any overlap, closed
 * spans; first hit in an episode detects it, later hits are duplicates). */
static void score(const record *r, const double *alerts, uint32_t n, int32_t out[4])
{
    int32_t spins = 0, episodes = 0, fa = 0, dup = 0;
    for (uint32_t s = 0; s < r->n_spins; ++s) {
        for (uint32_t a = 0; a < n; ++a) {
            if (r->spin_spans[2 * s] <= alerts[a] && alerts[a] <= r->spin_spans[2 * s + 1]) {
                ++spins;
                break;
            }
        }
    }
    for (uint32_t e = 0; e < r->n_episodes; ++e) {
        int32_t hits = 0;
        for (uint32_t a = 0; a < n; ++a) {
            if (r->episode_spans[2 * e] <= alerts[a] && alerts[a] <= r->episode_spans[2 * e + 1]) {
                ++hits;
            }
        }
        if (hits) {
            ++episodes;
            dup += hits - 1;
        }
    }
    for (uint32_t a = 0; a < n; ++a) {
        int inside = 0;
        for (uint32_t e = 0; e < r->n_episodes && !inside; ++e) {
            inside = r->episode_spans[2 * e] <= alerts[a] && alerts[a] <= r->episode_spans[2 * e + 1];
        }
        fa += !inside;
    }
    out[0] = spins;
    out[1] = episodes;
    out[2] = fa;
    out[3] = dup;
}

/* Double-precision vertical rate on the float32 samples, by direct summation
 * (no running sums): the reference for the float32 arithmetic. */
static void exact_rate(const float *x, uint32_t n, uint32_t k, double *rate)
{
    for (uint32_t i = 0; i < n; ++i) {
        uint32_t lo = (i + 1u >= k) ? i + 1u - k : 0u;
        double m[3] = {0.0, 0.0, 0.0};
        for (uint32_t j = lo; j <= i; ++j) {
            m[0] += x[6 * j];
            m[1] += x[6 * j + 1];
            m[2] += x[6 * j + 2];
        }
        double c = (double)(i + 1u - lo);
        m[0] /= c; m[1] /= c; m[2] /= c;
        double norm = sqrt(m[0] * m[0] + m[1] * m[1] + m[2] * m[2]);
        if (norm < 1e-9) norm = 1e-9;
        rate[i] = (x[6 * i + 3] * m[0] + x[6 * i + 4] * m[1] + x[6 * i + 5] * m[2]) / norm;
    }
}

static double exact_psi(const double *rate, uint32_t end, uint32_t turn_n, double fs)
{
    uint32_t start = end > turn_n ? end - turn_n : 0u;
    double s = 0.0;
    for (uint32_t j = start; j < end; ++j) s += rate[j];
    return s / fs;
}

int main(int argc, char **argv)
{
    const char *path = argc > 1 ? argv[1] : "ta_vectors.bin";
    g_in = fopen(path, "rb");
    if (!g_in) {
        fprintf(stderr, "cannot open %s -- run: python ../../ml/scripts/export_ta_vectors.py\n", path);
        return 2;
    }
    char magic[4];
    must_read(magic, 1, 4);
    uint32_t version = read_u32(), n_rec = read_u32();
    double hdr[4]; /* turn_s, theta, gravity_span_s, refractory_s */
    must_read(hdr, sizeof(double), 4);
    if (memcmp(magic, "CATA", 4) != 0 || version != 1u) {
        fprintf(stderr, "bad ta_vectors.bin header\n");
        return 2;
    }

    record *recs = must_alloc(sizeof(record) * n_rec);
    uint64_t total_samples = 0;
    for (uint32_t r = 0; r < n_rec; ++r) {
        read_record(&recs[r]);
        total_samples += recs[r].n_samples;
    }
    fclose(g_in);

    printf("turn-angle detector, C (float32) vs ml/canine_alert/turn_angle.py (float64)\n");
    printf("T = %.1f s, Theta = %.0f deg, gravity span %.1f s, refractory %.0f s; %u recordings, %llu samples\n\n",
           hdr[0], hdr[1], hdr[2], hdr[3], n_rec, (unsigned long long)total_samples);

    int config_ok = 1, alerts_identical = 1, outcomes_identical = 1;
    double max_dpsi = 0.0, max_dpsi_input = 0.0, max_dpsi_arith = 0.0, min_margin = 1e300;
    const char *max_dpsi_id = "";
    uint32_t n_windows_total = 0, n_alerts_ref = 0, n_alerts_c = 0, n_vote_flips = 0;
    int32_t tot_ref[4] = {0, 0, 0, 0}, tot_c[4] = {0, 0, 0, 0};
    uint32_t tot_episodes = 0;
    size_t state_bytes = sizeof(ca_turn_angle);

    for (uint32_t r = 0; r < n_rec; ++r) {
        const record *rec = &recs[r];
        ca_turn_angle ta;
        if (!ca_ta_init(&ta, rec->fs, hdr[0], hdr[1], hdr[2], (uint16_t)rec->window_n,
                        (uint16_t)rec->stride_n) ||
            ta.turn_n != rec->turn_n || ta.gravity_n != rec->gravity_n) {
            printf("CONFIG MISMATCH %s: turn_n %u/%u gravity_n %u/%u\n", rec->id, ta.turn_n,
                   rec->turn_n, ta.gravity_n, rec->gravity_n);
            config_ok = 0;
            continue;
        }
        ca_verify_gate gate;
        ca_verify_init_with(&gate, 1, 1, 0.5f, (uint32_t)nearbyint(hdr[3] * 1000.0));

        double *rate = must_alloc(sizeof(double) * rec->n_samples);
        exact_rate(rec->samples, rec->n_samples, rec->gravity_n, rate);

        double *alerts = must_alloc(sizeof(double) * (rec->n_windows + 1u));
        uint32_t n_alerts = 0, w = 0;
        for (uint32_t i = 0; i < rec->n_samples; ++i) {
            ca_real psi;
            if (!ca_ta_push(&ta, &rec->samples[6u * i], &psi)) continue;
            const uint32_t end = i + 1u;
            if (w >= rec->n_windows || rec->end_index[w] != end) {
                printf("WINDOW MISMATCH %s: C window end %u, reference %u\n", rec->id, end,
                       w < rec->n_windows ? rec->end_index[w] : 0u);
                alerts_identical = 0;
                break;
            }
            const double ref = rec->psi[w];
            const double dbl = exact_psi(rate, end, rec->turn_n, rec->fs);
            const double d = fabs((double)psi - ref);
            if (d > max_dpsi) { max_dpsi = d; max_dpsi_id = rec->id; }
            if (fabs(dbl - ref) > max_dpsi_input) max_dpsi_input = fabs(dbl - ref);
            if (fabs((double)psi - dbl) > max_dpsi_arith) max_dpsi_arith = fabs((double)psi - dbl);
            const double margin = fabs(fabs(ref) - hdr[1]);
            if (margin < min_margin) min_margin = margin;
            const ca_real vote = ca_ta_vote(&ta, psi);
            if ((vote >= 0.5f) != (fabs(ref) >= hdr[1])) ++n_vote_flips;

            /* millis() stand-in: the window end on the collar's clock. */
            const uint32_t t_ms = (uint32_t)llround((double)end * 1000.0 / rec->fs);
            ca_alert alert;
            if (ca_verify_push(&gate, vote, t_ms, &alert)) {
                alerts[n_alerts++] = (double)end / rec->fs; /* = Python's ends_s */
            }
            ++w;
        }
        if (w != rec->n_windows) {
            printf("WINDOW COUNT %s: C %u, reference %u\n", rec->id, w, rec->n_windows);
            alerts_identical = 0;
        }
        n_windows_total += w;
        n_alerts_ref += rec->n_alerts;
        n_alerts_c += n_alerts;

        int same = n_alerts == rec->n_alerts;
        for (uint32_t a = 0; same && a < n_alerts; ++a) same = alerts[a] == rec->alerts[a];
        if (!same) {
            alerts_identical = 0;
            printf("ALERT MISMATCH %s: C", rec->id);
            for (uint32_t a = 0; a < n_alerts; ++a) printf(" %.4f", alerts[a]);
            printf(" | Python");
            for (uint32_t a = 0; a < rec->n_alerts; ++a) printf(" %.4f", rec->alerts[a]);
            printf("\n");
        }
        int32_t out_c[4], out_py_rescored[4];
        score(rec, alerts, n_alerts, out_c);
        score(rec, rec->alerts, rec->n_alerts, out_py_rescored);
        for (int k = 0; k < 4; ++k) {
            /* The C scorer must reproduce Python's on Python's alerts, or the
             * outcome comparison below would mean nothing. */
            if (out_py_rescored[k] != rec->ref_outcome[k] || out_c[k] != rec->ref_outcome[k]) {
                outcomes_identical = 0;
            }
            tot_ref[k] += rec->ref_outcome[k];
            tot_c[k] += out_c[k];
        }
        tot_episodes += rec->n_episodes;
        free(rate);
        free(alerts);
    }

    printf("configuration (turn_n, gravity_n vs Python round())   %s\n", config_ok ? "identical" : "MISMATCH");
    printf("windows compared                                      %u\n", n_windows_total);
    printf("max |Psi_C - Psi_Python|                              %.3e deg (%s)\n", max_dpsi, max_dpsi_id);
    printf("  of which float32 input (double C on float32 input)  %.3e deg\n", max_dpsi_input);
    printf("  of which float32 arithmetic (C vs double C)         %.3e deg\n", max_dpsi_arith);
    printf("closest | |Psi| - Theta | over all windows            %.3f deg\n", min_margin);
    printf("window votes differing                                %u\n", n_vote_flips);
    printf("alerts: C %u, Python %u, times identical              %s\n", n_alerts_c, n_alerts_ref,
           alerts_identical ? "yes" : "NO");
    printf("outcome C   : spins %d, episodes %d/%u, false alarms %d, duplicates %d\n", tot_c[0], tot_c[1],
           tot_episodes, tot_c[2], tot_c[3]);
    printf("outcome Py  : spins %d, episodes %d/%u, false alarms %d, duplicates %d\n", tot_ref[0],
           tot_ref[1], tot_episodes, tot_ref[2], tot_ref[3]);
    printf("per-recording outcomes identical                      %s\n", outcomes_identical ? "yes" : "NO");
    printf("state: sizeof(ca_turn_angle) = %zu bytes\n\n", state_bytes);

    /* ---- long wear: 24 h of the recordings back to back ----------------- */
    const record *r0 = &recs[0];
    const uint64_t wear_n = (uint64_t)llround(WEAR_HOURS * 3600.0 * r0->fs);
    const uint32_t k = r0->gravity_n, turn_n = r0->turn_n;
    ca_turn_angle on, off;
    ca_ta_init(&on, r0->fs, hdr[0], hdr[1], hdr[2], (uint16_t)r0->window_n, (uint16_t)r0->stride_n);
    off = on;
    off.resync = false;
    /* Exact double reference kept as rings of the last k samples and turn_n
     * rates, re-summed from scratch every sample / every window. */
    float acc_ring[CA_TA_MAX_GRAVITY_SAMPLES][3];
    double rate_ring[CA_TA_MAX_TURN_SAMPLES];
    uint32_t rec_i = 0, pos = 0;
    double max_on = 0.0, max_off = 0.0, max_on_last_h = 0.0, max_off_last_h = 0.0;
    double max_on_first_h = 0.0, max_off_first_h = 0.0;
    uint32_t flips_on = 0, flips_off = 0, wear_windows = 0;
    const uint64_t hour_n = (uint64_t)llround(3600.0 * r0->fs);
    for (uint64_t i = 0; i < wear_n; ++i) {
        while (pos >= recs[rec_i].n_samples) { rec_i = (rec_i + 1u) % n_rec; pos = 0; }
        const float *x = &recs[rec_i].samples[6u * pos++];
        memcpy(acc_ring[i % k], x, sizeof(float) * 3);
        const uint64_t c = i + 1 < k ? i + 1 : k;
        double m[3] = {0.0, 0.0, 0.0};
        for (uint64_t j = 0; j < c; ++j) {
            m[0] += acc_ring[j][0]; m[1] += acc_ring[j][1]; m[2] += acc_ring[j][2];
        }
        double norm = sqrt(m[0] * m[0] + m[1] * m[1] + m[2] * m[2]) / (double)c;
        if (norm < 1e-9) norm = 1e-9;
        rate_ring[i % turn_n] = (x[3] * m[0] + x[4] * m[1] + x[5] * m[2]) / (double)c / norm;

        ca_real p_on, p_off;
        const bool end_on = ca_ta_push(&on, x, &p_on);
        const bool end_off = ca_ta_push(&off, x, &p_off);
        if (!end_on || !end_off) continue;
        const uint64_t cnt = i + 1 < turn_n ? i + 1 : turn_n;
        double s = 0.0;
        for (uint64_t j = 0; j < cnt; ++j) s += rate_ring[j];
        const double ref = s / r0->fs;
        const double d_on = fabs((double)p_on - ref), d_off = fabs((double)p_off - ref);
        if (d_on > max_on) max_on = d_on;
        if (d_off > max_off) max_off = d_off;
        if (i < hour_n) {
            if (d_on > max_on_first_h) max_on_first_h = d_on;
            if (d_off > max_off_first_h) max_off_first_h = d_off;
        }
        if (i >= wear_n - hour_n) {
            if (d_on > max_on_last_h) max_on_last_h = d_on;
            if (d_off > max_off_last_h) max_off_last_h = d_off;
        }
        const int vref = fabs(ref) >= hdr[1];
        flips_on += (ca_ta_vote(&on, p_on) >= 0.5f) != vref;
        flips_off += (ca_ta_vote(&off, p_off) >= 0.5f) != vref;
        ++wear_windows;
    }
    printf("long wear: %.0f h of the recordings back to back (%llu samples, %u windows)\n", WEAR_HOURS,
           (unsigned long long)wear_n, wear_windows);
    printf("  max |Psi_f32 - Psi_exact|   resync on   first h %.3e, last h %.3e, all %.3e deg; votes differing %u\n",
           max_on_first_h, max_on_last_h, max_on, flips_on);
    printf("                              resync off  first h %.3e, last h %.3e, all %.3e deg; votes differing %u\n\n",
           max_off_first_h, max_off_last_h, max_off, flips_off);

    const int pass = config_ok && alerts_identical && outcomes_identical && max_dpsi <= PSI_TOLERANCE_DEG;
    printf("%s\n", pass ? "PASS" : "FAIL");
    printf("RESULT {\"n_recordings\": %u, \"n_samples\": %llu, \"n_windows\": %u, "
           "\"max_abs_dpsi_deg\": %.6e, \"max_abs_dpsi_from_float32_input_deg\": %.6e, "
           "\"max_abs_dpsi_from_float32_arithmetic_deg\": %.6e, \"min_abs_margin_to_theta_deg\": %.6f, "
           "\"window_votes_differing\": %u, \"config_identical\": %s, \"n_alerts\": %u, \"n_alerts_python\": %u, "
           "\"alerts_identical\": %s, \"outcomes_identical\": %s, "
           "\"outcome_c\": {\"spins_detected\": %d, \"episodes_detected\": %d, \"n_episodes\": %u, "
           "\"false_alarms\": %d, \"duplicate_alerts\": %d}, "
           "\"outcome_python\": {\"spins_detected\": %d, \"episodes_detected\": %d, \"n_episodes\": %u, "
           "\"false_alarms\": %d, \"duplicate_alerts\": %d}, "
           "\"state_bytes\": %zu, "
           "\"long_wear\": {\"hours\": %.1f, \"samples\": %llu, \"windows\": %u, "
           "\"resync_on\": {\"max_abs_dpsi_deg\": %.6e, \"first_hour_deg\": %.6e, \"last_hour_deg\": %.6e, \"votes_differing\": %u}, "
           "\"resync_off\": {\"max_abs_dpsi_deg\": %.6e, \"first_hour_deg\": %.6e, \"last_hour_deg\": %.6e, \"votes_differing\": %u}}, "
           "\"pass\": %s}\n",
           n_rec, (unsigned long long)total_samples, n_windows_total, max_dpsi, max_dpsi_input, max_dpsi_arith,
           min_margin, n_vote_flips, config_ok ? "true" : "false", n_alerts_c, n_alerts_ref,
           alerts_identical ? "true" : "false", outcomes_identical ? "true" : "false",
           tot_c[0], tot_c[1], tot_episodes, tot_c[2], tot_c[3],
           tot_ref[0], tot_ref[1], tot_episodes, tot_ref[2], tot_ref[3], state_bytes,
           WEAR_HOURS, (unsigned long long)wear_n, wear_windows,
           max_on, max_on_first_h, max_on_last_h, flips_on,
           max_off, max_off_first_h, max_off_last_h, flips_off, pass ? "true" : "false");
    return pass ? 0 : 1;
}

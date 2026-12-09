/* Host micro-benchmark of the turn-angle detector (ca_turn_angle.c).
 *
 * Streams the real samples of ta_vectors.bin through ca_ta_push (gravity
 * estimate, vertical rate, running turn sum, window-end Psi and vote) and
 * reports host ns per sample and per stride, and the detector's state size.
 * The host time is NOT an ESP32 time and is never reported as one; the ESP32
 * figure is estimated by tools/esp32_cycle_estimate.py --turn-angle.
 *
 *   make ta     (writes ta_bench.json, then ta_embedded.json)
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "../collar/src/ca_turn_angle.h"

#ifndef BENCH_PASSES
#define BENCH_PASSES 20
#endif
#ifndef BENCH_REPEATS
#define BENCH_REPEATS 7
#endif

static double now_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static int cmp_double(const void *a, const void *b)
{
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}

int main(int argc, char **argv)
{
    const char *in = argc > 1 ? argv[1] : "ta_vectors.bin";
    const char *out = argc > 2 ? argv[2] : "ta_bench.json";
    FILE *f = fopen(in, "rb");
    if (!f) {
        fprintf(stderr, "cannot open %s\n", in);
        return 2;
    }
    /* Pull every recording's samples into one stream; skip the rest. */
    char magic[4];
    uint32_t version, n_rec;
    double hdr[4];
    if (fread(magic, 1, 4, f) != 4 || fread(&version, 4, 1, f) != 1 || fread(&n_rec, 4, 1, f) != 1 ||
        fread(hdr, 8, 4, f) != 4 || memcmp(magic, "CATA", 4) != 0) {
        fprintf(stderr, "bad header\n");
        return 2;
    }
    float *all = NULL;
    size_t total = 0;
    double fs = 0.0;
    uint32_t window_n = 0, stride_n = 0;
    for (uint32_t r = 0; r < n_rec; ++r) {
        uint32_t len, cfg[4], n, m;
        char id[256];
        if (fread(&len, 4, 1, f) != 1 || len >= sizeof id || fread(id, 1, len, f) != len ||
            fread(&fs, 8, 1, f) != 1 || fread(cfg, 4, 4, f) != 4 || fread(&n, 4, 1, f) != 1) {
            fprintf(stderr, "truncated\n");
            return 2;
        }
        window_n = cfg[0];
        stride_n = cfg[1];
        all = realloc(all, sizeof(float) * 6u * (total + n));
        if (!all || fread(all + 6u * total, sizeof(float), 6u * (size_t)n, f) != 6u * (size_t)n) {
            fprintf(stderr, "truncated samples\n");
            return 2;
        }
        total += n;
        /* skip: windows (u32 + f64 each), alerts, spins, episodes, outcome */
        if (fread(&m, 4, 1, f) != 1) return 2;
        fseek(f, (long)m * 12, SEEK_CUR);
        if (fread(&m, 4, 1, f) != 1) return 2;
        fseek(f, (long)m * 8, SEEK_CUR);
        if (fread(&m, 4, 1, f) != 1) return 2;
        fseek(f, (long)m * 16, SEEK_CUR);
        if (fread(&m, 4, 1, f) != 1) return 2;
        fseek(f, (long)m * 16 + 16, SEEK_CUR);
    }
    fclose(f);

    ca_turn_angle ta;
    if (!ca_ta_init(&ta, fs, hdr[0], hdr[1], hdr[2], (uint16_t)window_n, (uint16_t)stride_n)) {
        fprintf(stderr, "init failed\n");
        return 2;
    }

    double ns[BENCH_REPEATS];
    volatile ca_real sink = 0.0f;
    unsigned long windows = 0, votes = 0;
    for (int rep = 0; rep < BENCH_REPEATS; ++rep) {
        ca_ta_reset(&ta);
        windows = votes = 0;
        const double t0 = now_s();
        for (int p = 0; p < BENCH_PASSES; ++p) {
            for (size_t i = 0; i < total; ++i) {
                ca_real psi;
                if (ca_ta_push(&ta, &all[6u * i], &psi)) {
                    ++windows;
                    ca_real v = ca_ta_vote(&ta, psi);
                    votes += v >= 0.5f;
                    sink += psi;
                }
            }
        }
        ns[rep] = (now_s() - t0) * 1e9 / ((double)total * BENCH_PASSES);
    }
    qsort(ns, BENCH_REPEATS, sizeof(double), cmp_double);
    const double median = ns[BENCH_REPEATS / 2];
    (void)sink;

    FILE *o = fopen(out, "w");
    if (!o) return 2;
    fprintf(o,
            "{\n"
            "  \"label\": \"host-measured (the machine that ran make ta); not an ESP32 time\",\n"
            "  \"compiler_flags\": \"-std=c99 -O2\",\n"
            "  \"samples_per_pass\": %zu,\n"
            "  \"passes\": %d,\n"
            "  \"repeats\": %d,\n"
            "  \"host_ns_per_sample_median\": %.3f,\n"
            "  \"host_ns_per_sample_min\": %.3f,\n"
            "  \"host_ns_per_sample_max\": %.3f,\n"
            "  \"host_us_per_stride\": %.4f,\n"
            "  \"stride_samples\": %u,\n"
            "  \"windows_per_pass\": %lu,\n"
            "  \"positive_votes_per_pass\": %lu,\n"
            "  \"state_bytes\": %zu,\n"
            "  \"turn_samples\": %u,\n"
            "  \"gravity_samples\": %u,\n"
            "  \"ring_capacity_turn\": %d,\n"
            "  \"ring_capacity_gravity\": %d\n"
            "}\n",
            total, BENCH_PASSES, BENCH_REPEATS, median, ns[0], ns[BENCH_REPEATS - 1],
            median * stride_n / 1e3, stride_n, windows / BENCH_PASSES, votes / BENCH_PASSES,
            sizeof(ca_turn_angle), ta.turn_n, ta.gravity_n, CA_TA_MAX_TURN_SAMPLES,
            CA_TA_MAX_GRAVITY_SAMPLES);
    fclose(o);
    printf("turn-angle bench: %.2f ns/sample (median of %d), %.3f us per stride, state %zu bytes -> %s\n",
           median, BENCH_REPEATS, median * stride_n / 1e3, sizeof(ca_turn_angle), out);
    free(all);
    return 0;
}

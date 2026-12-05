#!/usr/bin/env python3
"""Estimate the ESP32 cost of one classification window from the C core.

Writes firmware/test/esp32_cycles.json.  ESTIMATED FROM COMPILED CODE AND
OPERATION COUNTS; NOT MEASURED ON SILICON.  The PERF serial command in
firmware/collar/collar.ino measures the real number on a board, and replaces
this estimate as soon as one is available.

Method
------
1. Trip counts come from the loop bounds of firmware/collar/src/ca_features.c
   and ca_forest.c, with the constants read from model.h and ca_features.h
   (window length, signals, channels, rfft bins, pairs, trees).  The mean forest
   node visits per window come from firmware/test/bench.json, measured on the
   host over real windows (the walk is data dependent; nothing else is).
2. Instructions per iteration of each hot loop come from the disassembly of
   ca_features.c compiled with the Arduino-ESP32 toolchain
   (xtensa-esp32-elf-gcc -std=gnu99 -Os -mlongcalls, as the Arduino build
   uses).  Zero-overhead ``loop`` bodies are found and matched to source loops
   by their instruction mix.  Without the toolchain the script falls back to
   the counts recorded below from the same build, and says so in the output.
3. Library calls the FPU cannot do inline (__divsf3, sqrtf, logf, floorf,
   memcpy) are costed with stated cycle ranges, not measured.
4. Cycles = instructions x CPI (1.0-1.5 on the in-order Xtensa LX6: single
   issue, load-use and FP-latency stalls, taken-branch bubbles) + call costs
   + flash-cache refills (0 in the best case; every forest node array access
   and every code line missing in the worst case).

Usage:  python3 tools/esp32_cycle_estimate.py [--no-compile]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "firmware" / "collar" / "src"
OUT = REPO / "firmware" / "test" / "esp32_cycles.json"
BENCH = REPO / "firmware" / "test" / "bench.json"

CLOCK_MHZ = 240.0
OTHER_CLOCKS_MHZ = (80.0, 160.0)
CPI = (1.0, 1.5)

# Cycle cost ranges per library call, including the windowed call8/entry/retw
# overhead.  Assumptions, not measurements: the LX6 FPU has no single-cycle
# divide or square root, so GCC emits calls; __divsf3 uses the FPU's
# reciprocal-seed and Newton steps, sqrtf may fall back to an integer
# algorithm in newlib, logf is a polynomial with range reduction.
CALL_CYCLES = {
    "divsf3": (25, 60),
    "sqrtf": (30, 300),
    "logf": (60, 160),
    "floorf": (20, 60),
    "memcpy_532B": (140, 300),
}
# A 32-byte flash-cache line refill over 80 MHz QIO SPI is ~80 SPI clocks,
# i.e. ~1 us, which is 100-250 CPU cycles at 240 MHz depending on the mode.
CACHE_MISS_CYCLES = (100, 250)

# Instructions per iteration recorded from the -Os build (Arduino-ESP32 3.3.7,
# xtensa-esp32-elf-gcc).  Used when the toolchain is not installed.
RECORDED = {
    "dft_inner": 14,          # madd.s + msub.s, twiddle index (k*i) mod n
    "time_minmax_sum": 12,    # sum, sum of squares, running min and max
    "time_two_pass": 32,      # d, d^2, |d|, d^3, d^4, signbit crossing
    "freq_mean": 3,
    "freq_centre": 5,
    "corr_variance": 4,
    "corr_covariance": 8,
    "nan_clamp": 14,
    "derive_copy": 4,         # inner loop over the 6 channels
}
# Hand counts from the same disassembly for loops GCC did not turn into a
# zero-overhead ``loop`` (branch-closed), plus per-iteration overheads.
HAND = {
    "sort_step": 8,           # load, olt.s, bt, store, 3 index updates, bnez
    "sort_outer": 10,
    "corr_mean": 5,
    "derive_row_overhead": 20,  # two |.| computations and stores, per sample
    "dft_per_bin_overhead": 25,
    "entropy_per_bin": 20,
    "time_per_signal_overhead": 120,
    "freq_per_signal_overhead": 40,
    "percentile_call": 30,
    "prepare_per_feature": 8,
    "forest_per_visit": 10,
    "forest_per_tree": 8,
}

SIGNATURES = {
    # name: predicate over a Counter of mnemonics in the loop body
    "dft_inner": lambda c: c["madd.s"] >= 1 and c["msub.s"] >= 1,
    "time_two_pass": lambda c: c["abs.s"] >= 1 and c["madd.s"] >= 1,
    "time_minmax_sum": lambda c: c["movt.s"] >= 2,
    "corr_covariance": lambda c: c["sub.s"] == 2 and c["madd.s"] == 1,
    "corr_variance": lambda c: c["sub.s"] == 1 and c["madd.s"] == 1 and sum(c.values()) <= 5,
    "freq_centre": lambda c: c["sub.s"] == 1 and c["ssi"] == 1 and c["madd.s"] == 0,
    "freq_mean": lambda c: c["add.s"] == 1 and sum(c.values()) == 3,
    "nan_clamp": lambda c: c["ult.s"] >= 1,
    "derive_copy": lambda c: c["l32i.n"] == 1 and c["s32i.n"] == 1 and sum(c.values()) == 4,
}


def parse_header_int(text: str, name: str) -> int:
    m = re.search(rf"#define\s+{name}\s+(\d+)", text)
    if not m:
        raise SystemExit(f"{name} not found")
    return int(m.group(1))


def find_tool(name: str) -> str | None:
    for base in (Path.home() / "Library" / "Arduino15" / "packages" / "esp32" / "tools",
                 Path.home() / ".arduino15" / "packages" / "esp32" / "tools"):
        hits = sorted(base.glob(f"esp-x32/*/bin/{name}")) if base.exists() else []
        if hits:
            return str(hits[-1])
    return None


def disassemble() -> tuple[str, str] | None:
    gcc, objdump = find_tool("xtensa-esp32-elf-gcc"), find_tool("xtensa-esp32-elf-objdump")
    if not gcc or not objdump:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        obj = Path(tmp) / "ca_features.o"
        subprocess.run([gcc, "-std=gnu99", "-Os", "-mlongcalls", "-c", str(SRC / "ca_features.c"),
                        "-I", str(SRC), "-o", str(obj)], check=True)
        dis = subprocess.run([objdump, "-d", str(obj)], check=True, capture_output=True,
                             text=True).stdout
        version = subprocess.run([gcc, "--version"], check=True, capture_output=True,
                                 text=True).stdout.splitlines()[0]
    return dis, version


def loop_bodies(dis: str) -> list[Counter]:
    """Mnemonic counts of every zero-overhead ``loop``/``loopnez``/``loopgtz`` body."""
    insns: list[tuple[int, str, str]] = []
    for line in dis.splitlines():
        m = re.match(r"^\s*([0-9a-f]+):\s+[0-9a-f]+\s+(\S+)\s*(.*)$", line)
        if m and not m.group(2).startswith("."):
            insns.append((int(m.group(1), 16), m.group(2), m.group(3)))
    bodies = []
    for idx, (addr, mnem, ops) in enumerate(insns):
        if mnem in ("loop", "loopnez", "loopgtz"):
            end = int(re.search(r",\s*([0-9a-f]+)", ops).group(1), 16)
            body = Counter(mn for a, mn, _ in insns[idx + 1:] if a < end)
            bodies.append(body)
    return bodies


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-compile", action="store_true", help="use the recorded counts only")
    args = ap.parse_args()

    model = (SRC / "model.h").read_text()
    feats = (SRC / "ca_features.h").read_text()
    n = parse_header_int(model, "CA_WINDOW_SAMPLES")
    stride = parse_header_int(model, "CA_STRIDE_SAMPLES")
    n_trees = parse_header_int(model, "CA_N_TREES")
    n_selected = parse_header_int(model, "CA_N_FEATURES")
    n_all = parse_header_int(model, "CA_N_ALL_FEATURES")
    fs = float(re.search(r"#define\s+CA_SAMPLE_RATE_HZ\s+([\d.]+)", model).group(1))
    S = parse_header_int(feats, "CA_N_SIGNALS")
    C = parse_header_int(feats, "CA_N_CHANNELS")
    bins = n // 2  # rfft has n//2 + 1 bins; the loop starts at k = 1 (DC dropped)
    pairs = C * (C - 1) // 2
    visits = json.loads(BENCH.read_text())["mean_node_visits_per_window"]

    per_iter = dict(RECORDED)
    source = {k: "recorded -Os disassembly (toolchain not run)" for k in RECORDED}
    toolchain = None
    if not args.no_compile:
        got = disassemble()
        if got:
            dis, toolchain = got
            for body in loop_bodies(dis):
                for name, pred in SIGNATURES.items():
                    if pred(body) and source[name] != "disassembly":
                        per_iter[name] = sum(body.values())
                        source[name] = "disassembly"
                        break

    sort_avg = S * n * (n - 1) / 4
    sort_worst = S * n * (n - 1) / 2

    # (name, trip count, instructions/iteration, calls {kind: count}, note)
    stages = [
        ("derive_signals", n, C * per_iter["derive_copy"] + HAND["derive_row_overhead"],
         {"sqrtf": 2 * n}, "copy 6 channels, |accel| and |gyro| per sample"),
        ("time_minmax_sum", S * n, per_iter["time_minmax_sum"], {}, "first pass per signal"),
        ("time_two_pass_moments", S * n, per_iter["time_two_pass"], {},
         "second pass: deviations, moments, mean crossings"),
        ("time_sort", None, None, {"memcpy_532B": S, "floorf": 2 * S}, "insertion sort for median/IQR"),
        ("time_scalar", S, HAND["time_per_signal_overhead"] + 2 * HAND["percentile_call"],
         {"divsf3": 9 * S, "sqrtf": 2 * S}, "per-signal divides, std, rms, percentiles"),
        ("freq_mean_centre", S * n, per_iter["freq_mean"] + per_iter["freq_centre"],
         {"divsf3": 2 * S}, "centre the signal before the DFT"),
        ("dft_inner", S * bins * n, per_iter["dft_inner"], {}, "the dominant term"),
        ("dft_per_bin", S * bins, HAND["dft_per_bin_overhead"], {"divsf3": S * bins},
         "|X_k|^2 / n, running total and argmax"),
        ("spectral_entropy_centroid", S * bins, HAND["entropy_per_bin"],
         {"divsf3": S * bins, "logf": S * bins}, "p_k = P_k / total; -p log p"),
        ("freq_scalar", S, HAND["freq_per_signal_overhead"], {}, ""),
        ("corr_means_stds", C * n, HAND["corr_mean"] + per_iter["corr_variance"],
         {"divsf3": 2 * C, "sqrtf": C}, ""),
        ("corr_covariance", pairs * n, per_iter["corr_covariance"], {"divsf3": 2 * pairs},
         "15 channel pairs"),
        ("nan_clamp", n_all, per_iter["nan_clamp"], {}, "isfinite over the 159 features"),
        ("prepare_features", n_selected, HAND["prepare_per_feature"], {"divsf3": n_selected},
         "gather and standardise the selected features"),
        ("forest_walk", visits, HAND["forest_per_visit"], {"divsf3": 1},
         f"{visits} mean node visits over {n_trees} trees (bench.json, host-measured)"),
    ]

    out_stages = []
    total_lo = total_hi = 0.0
    total_insn_lo = total_insn_hi = 0.0
    for name, trips, ipi, calls, note in stages:
        if name == "time_sort":
            insn_lo = sort_avg * HAND["sort_step"] + S * (n - 1) * HAND["sort_outer"]
            insn_hi = sort_worst * HAND["sort_step"] + S * (n - 1) * HAND["sort_outer"]
            trips_repr = {"compares_average": sort_avg, "compares_worst": sort_worst}
            ipi_repr = HAND["sort_step"]
        else:
            insn_lo = insn_hi = trips * ipi
            if name == "forest_walk":
                insn_lo = insn_hi = trips * ipi + n_trees * HAND["forest_per_tree"]
            trips_repr, ipi_repr = trips, ipi
        call_lo = sum(CALL_CYCLES[k][0] * v for k, v in calls.items())
        call_hi = sum(CALL_CYCLES[k][1] * v for k, v in calls.items())
        lo = insn_lo * CPI[0] + call_lo
        hi = insn_hi * CPI[1] + call_hi
        total_lo += lo
        total_hi += hi
        total_insn_lo += insn_lo
        total_insn_hi += insn_hi
        out_stages.append({
            "stage": name,
            "trip_count": trips_repr,
            "instructions_per_iteration": ipi_repr,
            "instructions": [round(insn_lo), round(insn_hi)],
            "library_calls": calls,
            "cycles": [round(lo), round(hi)],
            "note": note,
        })

    # Flash-cache refills: forest arrays (feature, threshold, left/right, value)
    # live in flash .rodata; the core's code is in flash too.  Best case all
    # hits; worst case every node access misses and the code is refetched.
    code_lines = 3035 // 32 + 1  # core_code_bytes from esp32_build.json / 32-byte lines
    miss_worst = visits * 4 + n_trees + code_lines
    cache = [0, round(miss_worst * CACHE_MISS_CYCLES[1])]
    total_hi += cache[1]

    stride_s = stride / fs
    ms = lambda cyc, mhz: cyc / (mhz * 1e3)  # noqa: E731
    result = {
        "label": "estimated from compiled code / operation counts; not measured on silicon",
        "method": (
            "Trip counts from the C core's loop bounds (ca_features.c, ca_forest.c) with constants "
            "from model.h/ca_features.h; forest node visits from bench.json (host-measured over real "
            "windows). Instructions per iteration from the -Os -mlongcalls disassembly of "
            "ca_features.c (zero-overhead loop bodies matched by instruction mix), hand counts for "
            "branch-closed loops and per-call overheads. Cycles = instructions x CPI "
            f"{CPI[0]}-{CPI[1]} + library-call ranges + flash-cache refills (0 best, every forest "
            "node access and code line worst). Covers feature extraction, standardisation and the "
            "forest walk, i.e. what the firmware's PERF counter times (ring copy and gate excluded). "
            "Generated by tools/esp32_cycle_estimate.py."
        ),
        "toolchain": toolchain or "not run; recorded counts from an xtensa-esp32-elf-gcc -Os build",
        "instruction_count_source": source,
        "assumed_clock_mhz": CLOCK_MHZ,
        "cpi_range": list(CPI),
        "library_call_cycles_assumed": {k: list(v) for k, v in CALL_CYCLES.items()},
        "cache_miss_cycles_assumed": list(CACHE_MISS_CYCLES),
        "window_samples": n,
        "signals": S,
        "dft_bins_per_signal": bins,
        "dft_inner_iterations_per_window": S * bins * n,
        "stages": out_stages,
        "flash_cache_refill_cycles": cache,
        "instructions_per_window": [round(total_insn_lo), round(total_insn_hi)],
        "cycles_per_window": [round(total_lo), round(total_hi)],
        "ms_per_window_at_240mhz": [round(ms(total_lo, CLOCK_MHZ), 2), round(ms(total_hi, CLOCK_MHZ), 2)],
        "ms_per_window_at_other_clocks": {
            f"{int(mhz)}": [round(ms(total_lo, mhz), 2), round(ms(total_hi, mhz), 2)]
            for mhz in OTHER_CLOCKS_MHZ
        },
        "stride_seconds": round(stride_s, 4),
        "fraction_of_stride_at_240mhz": [
            round(ms(total_lo, CLOCK_MHZ) / 1e3 / stride_s, 5),
            round(ms(total_hi, CLOCK_MHZ) / 1e3 / stride_s, 5),
        ],
        "dft_share_of_cycles": [
            round(out_stages[6]["cycles"][0] / total_lo, 3),
            round(out_stages[6]["cycles"][1] / total_hi, 3),
        ],
        "not_covered": (
            "Interrupt and BLE-stack preemption on the same core, the sampler task, and the ring "
            "copy. The on-device PERF counter measures the real figure; none of the paper's "
            "conclusions depends on this estimate."
        ),
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in (
        "instruction_count_source", "cycles_per_window", "ms_per_window_at_240mhz",
        "fraction_of_stride_at_240mhz", "dft_share_of_cycles")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

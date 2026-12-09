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
        python3 tools/esp32_cycle_estimate.py --turn-angle [--no-compile]

``--turn-angle`` applies the same method to the streaming turn-angle detector
(firmware/collar/src/ca_turn_angle.c) and writes firmware/test/ta_embedded.json
together with its measured host parity and cost (``make -C firmware/test ta``);
it does not touch esp32_cycles.json, whose forest figures it reads for the
comparison.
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
    ap.add_argument("--turn-angle", action="store_true",
                    help="estimate the turn-angle detector and write ta_embedded.json")
    args = ap.parse_args()
    if args.turn_angle:
        return write_turn_angle(compile_=not args.no_compile)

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



# --------------------------------------------------------------------------- #
# Turn-angle detector (ca_turn_angle.c): same method, per sample, not per window
# --------------------------------------------------------------------------- #
TA_OUT = REPO / "firmware" / "test" / "ta_embedded.json"
TA_PARITY_LOG = REPO / "firmware" / "test" / "ta_parity.log"
TA_BENCH = REPO / "firmware" / "test" / "ta_bench.json"
BUILD = REPO / "firmware" / "test" / "esp32_build.json"

# Hand path counts from the -Os -mlongcalls disassembly of ca_ta_push (esp-14.2.0
# toolchain).  ca_ta_push has no zero-overhead loops: its two resync loops are
# branch-closed, so the loop bodies are found from back edges (below) and the
# straight-line paths are hand counts, as for the forest's branch-closed loops
# (all path counts were checked by walking the disassembly with the branch
# outcomes of each case).
TA_HAND = {
    # entry .. retw with both rings full, no ring wrap, no window end.
    "steady_path": 109,
    "call_overhead": 4,        # caller: argument setup + call8
    # extra on the wrap path outside the loop body, incl. the final loop test
    "gravity_resync_setup": 13,
    "turn_resync_setup": 9,
    "window_end_extra": 12,    # next_end += stride, Psi = rate_sum / fs, store
    "vote": 11,                # ca_ta_vote, whole function
}
# Recorded from the same build; used without the toolchain or if the back-edge
# scan disagrees.
TA_RECORDED = {"ca_ta_push_instructions": 163, "gravity_loop_body": 10, "turn_loop_body": 4,
               "text_bytes": 846, "literal_bytes": 92, "push_vote_code_bytes": 494}


def _function_insns(dis: str, name: str) -> list[tuple[int, str, str]]:
    out, inside = [], False
    for line in dis.splitlines():
        if re.match(rf"^[0-9a-f]+ <{name}>:", line):
            inside = True
            continue
        if inside and re.match(r"^[0-9a-f]+ <", line):
            break
        m = re.match(r"^\s*([0-9a-f]+):\s+[0-9a-f]+\s+(\S+)\s*(.*)$", line) if inside else None
        if m and not m.group(2).startswith("."):
            out.append((int(m.group(1), 16), m.group(2), m.group(3)))
    return out


def _back_edge_bodies(insns: list[tuple[int, str, str]]) -> list[int]:
    """Instruction counts of branch-closed loops: target .. backward branch."""
    bodies = []
    for idx, (addr, mnem, ops) in enumerate(insns):
        if mnem.startswith("b") and mnem not in ("break",):
            m = re.search(r"([0-9a-f]+)\s+<", ops)
            if m and int(m.group(1), 16) < addr:
                target = int(m.group(1), 16)
                bodies.append(sum(1 for a, _, _ in insns[: idx + 1] if a >= target))
    return bodies


def disassemble_ta() -> dict | None:
    gcc, objdump = find_tool("xtensa-esp32-elf-gcc"), find_tool("xtensa-esp32-elf-objdump")
    size = find_tool("xtensa-esp32-elf-size")
    if not gcc or not objdump or not size:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        obj = Path(tmp) / "ca_turn_angle.o"
        subprocess.run([gcc, "-std=gnu99", "-Os", "-mlongcalls", "-c", str(SRC / "ca_turn_angle.c"),
                        "-I", str(SRC), "-o", str(obj)], check=True)
        dis = subprocess.run([objdump, "-d", str(obj)], check=True, capture_output=True, text=True).stdout
        sizes = subprocess.run([size, "-A", str(obj)], check=True, capture_output=True, text=True).stdout
        version = subprocess.run([gcc, "--version"], check=True, capture_output=True,
                                 text=True).stdout.splitlines()[0]
    sec = {m.group(1): int(m.group(2)) for m in re.finditer(r"^(\.\S+)\s+(\d+)", sizes, re.M)}
    push = _function_insns(dis, "ca_ta_push")
    vote = _function_insns(dis, "ca_ta_vote")
    bodies = sorted(_back_edge_bodies(push), reverse=True)
    last = vote[-1][0] + 2 if vote else 0  # retw.n is 2 bytes
    return {
        "toolchain": version,
        "ca_ta_push_instructions": len(push),
        "gravity_loop_body": bodies[0] if len(bodies) == 2 else None,
        "turn_loop_body": bodies[1] if len(bodies) == 2 else None,
        "text_bytes": sec.get(".text"),
        "literal_bytes": sec.get(".literal"),
        "push_vote_code_bytes": last - push[0][0] if push and vote else None,
    }


def _parity_result() -> dict:
    for line in reversed(TA_PARITY_LOG.read_text().splitlines()):
        if line.startswith("RESULT "):
            return json.loads(line[len("RESULT "):])
    raise SystemExit(f"no RESULT line in {TA_PARITY_LOG}; run make -C firmware/test ta")


def write_turn_angle(compile_: bool = True) -> int:
    parity = _parity_result()
    bench = json.loads(TA_BENCH.read_text())
    forest = json.loads(OUT.read_text())
    build = json.loads(BUILD.read_text())
    forest_host = json.loads(BENCH.read_text())
    model = (SRC / "model.h").read_text()
    fs = float(re.search(r"#define\s+CA_SAMPLE_RATE_HZ\s+([\d.]+)", model).group(1))
    stride = parse_header_int(model, "CA_STRIDE_SAMPLES")
    gravity_n, turn_n = bench["gravity_samples"], bench["turn_samples"]

    counts, source, toolchain = dict(TA_RECORDED), "recorded -Os disassembly (toolchain not run)", None
    if compile_:
        got = disassemble_ta()
        if got:
            toolchain = got.pop("toolchain")
            if got["ca_ta_push_instructions"] != TA_RECORDED["ca_ta_push_instructions"]:
                print("warning: ca_ta_push changed since the hand path counts were taken; "
                      "re-derive TA_HAND from the disassembly")
            counts.update({k: v for k, v in got.items() if v is not None})
            source = "disassembly (loop bodies, sizes); hand path counts (straight-line paths)"

    H = TA_HAND
    resync = (counts["gravity_loop_body"] * gravity_n + H["gravity_resync_setup"]) / gravity_n + \
             (counts["turn_loop_body"] * turn_n + H["turn_resync_setup"]) / turn_n
    insn_sample = H["steady_path"] + H["call_overhead"] + resync
    calls_sample = {"sqrtf": 1, "divsf3": 1}
    calls_window = {"divsf3": 1}
    insn_window = H["window_end_extra"] + H["vote"] + H["call_overhead"]

    def cyc(insn, calls):
        return (insn * CPI[0] + sum(CALL_CYCLES[k][0] * v for k, v in calls.items()),
                insn * CPI[1] + sum(CALL_CYCLES[k][1] * v for k, v in calls.items()))

    per_sample = cyc(insn_sample, calls_sample)
    per_window = cyc(insn_window, calls_window)
    code_lines = -(-counts["push_vote_code_bytes"] // 32)
    cache_stride = code_lines * CACHE_MISS_CYCLES[1]
    per_stride = (per_sample[0] * stride + per_window[0],
                  per_sample[1] * stride + per_window[1] + cache_stride)
    us = lambda c, mhz=CLOCK_MHZ: c / mhz  # noqa: E731
    f_lo, f_hi = forest["cycles_per_window"]
    stride_s = stride / fs

    result = {
        "label": "parity and host cost measured on the host; ESP32 cycles ESTIMATED from compiled "
                 "code / operation counts, not measured on silicon",
        "detector": {
            "source": "firmware/collar/src/ca_turn_angle.{h,c}",
            "reference": "ml/canine_alert/turn_angle.py",
            "turn_s": 3.0, "theta_deg": 360.0, "gravity_span_s": 1.0, "refractory_s": 60.0,
            "gate": "ca_verify 1-of-1, vote threshold 0.5 (the shipped gate, as the Python reuses "
                    "VerificationGate)",
            "fs_hz": fs, "turn_samples": turn_n, "gravity_samples": gravity_n,
            "window_samples": parse_header_int(model, "CA_WINDOW_SAMPLES"), "stride_samples": stride,
            "precision": "float32 throughout (ca_real); sample counts rounded in double at init",
        },
        "parity": {
            "source": "make -C firmware/test ta -> ta_parity.log (test_ta.c vs ta_vectors.bin from "
                      "ml/scripts/export_ta_vectors.py)",
            **{k: parity[k] for k in (
                "n_recordings", "n_samples", "n_windows", "max_abs_dpsi_deg",
                "max_abs_dpsi_from_float32_input_deg", "max_abs_dpsi_from_float32_arithmetic_deg",
                "min_abs_margin_to_theta_deg", "window_votes_differing", "config_identical",
                "n_alerts", "n_alerts_python", "alerts_identical", "outcomes_identical",
                "outcome_c", "outcome_python", "pass")},
            "long_wear": parity["long_wear"],
        },
        "float32_vs_float64": (
            "The C core is float32 (the ESP32 FPU is single precision); the reference is float64. "
            f"Over {parity['n_windows']} windows the largest |dPsi| is {parity['max_abs_dpsi_deg']:.2e} deg, "
            f"almost all from float32 arithmetic ({parity['max_abs_dpsi_from_float32_arithmetic_deg']:.2e}); "
            f"rounding the input to float32 contributes {parity['max_abs_dpsi_from_float32_input_deg']:.2e}. "
            f"No window lies within {parity['min_abs_margin_to_theta_deg']:.2f} deg of Theta, so no vote "
            "can flip. Over 24 h of continuous replay the float32 running sums with the periodic exact "
            f"resync stay within {parity['long_wear']['resync_on']['max_abs_dpsi_deg']:.2e} deg of an exact "
            "double recomputation (first and last hour alike); without the resync the error grows "
            f"from {parity['long_wear']['resync_off']['first_hour_deg']:.2e} deg in the first hour to "
            f"{parity['long_wear']['resync_off']['last_hour_deg']:.2e} deg in the last."
        ),
        "cost_host": {
            "label": bench["label"],
            "compiler_flags": bench["compiler_flags"],
            "host_ns_per_sample": bench["host_ns_per_sample_median"],
            "host_us_per_stride": bench["host_us_per_stride"],
            "forest_host_us_per_window_total": forest_host["host_us_per_window_total"],
            "forest_over_ta_host_ratio": round(forest_host["host_us_per_window_total"]
                                               / bench["host_us_per_stride"], 1),
        },
        "memory": {
            "state_bytes": parity["state_bytes"],
            "state_bytes_note": f"sizeof(ca_turn_angle) on the host: rings of {bench['ring_capacity_turn']} "
                                f"rates and {bench['ring_capacity_gravity']} x 3 accelerations (float32) "
                                "plus sums and counters; the same layout on the 32-bit ESP32",
            "esp32_code_bytes_text": counts["text_bytes"],
            "esp32_literal_bytes": counts["literal_bytes"],
            "esp32_rodata_bytes": 0,
            "forest_sketch_buffers_bytes": build["sketch_core_buffers_total_bytes"],
            "forest_core_code_bytes": build["core_code_bytes"],
            "forest_core_rodata_bytes": build["core_rodata_bytes"],
        },
        "cost_esp32_estimate": {
            "label": "estimated from compiled code / operation counts; not measured on silicon",
            "method": (
                "Same method and constants as esp32_cycles.json: instructions from the -Os -mlongcalls "
                "disassembly of ca_turn_angle.c (resync loop bodies found from back edges; straight-line "
                "paths hand-counted), x CPI "
                f"{CPI[0]}-{CPI[1]}, + library calls at the same assumed cycle ranges (one sqrtf and one "
                "__divsf3 per sample, one __divsf3 per window), + flash-cache refills of the "
                "ca_ta_push/ca_ta_vote code once per stride in the worst case. The resync loops are "
                "amortised over their period (gravity_n and turn_n samples). Gate excluded, as for the "
                "forest. Generated by tools/esp32_cycle_estimate.py --turn-angle."
            ),
            "toolchain": toolchain or "not run; recorded counts from an xtensa-esp32-elf-gcc -Os build",
            "instruction_count_source": source,
            "instructions_static_ca_ta_push": counts["ca_ta_push_instructions"],
            "loop_bodies": {"gravity_resync": counts["gravity_loop_body"], "turn_resync": counts["turn_loop_body"]},
            "hand_counts": H,
            "instructions_per_sample": round(insn_sample, 1),
            "resync_instructions_per_sample_amortised": round(resync, 1),
            "library_calls_per_sample": calls_sample,
            "cycles_per_sample": [round(per_sample[0]), round(per_sample[1])],
            "us_per_sample_at_240mhz": [round(us(per_sample[0]), 3), round(us(per_sample[1]), 3)],
            "instructions_per_window_end": insn_window,
            "cycles_per_window_end": [round(per_window[0]), round(per_window[1])],
            "flash_cache_refill_cycles_per_stride": [0, cache_stride],
            "worst_case_refill_cycles_per_sample_if_code_misses_every_sample": code_lines * CACHE_MISS_CYCLES[1],
            "cycles_per_stride": [round(per_stride[0]), round(per_stride[1])],
            "ms_per_stride_at_240mhz": [round(us(per_stride[0]) / 1e3, 4), round(us(per_stride[1]) / 1e3, 4)],
            "fraction_of_stride_at_240mhz": [round(us(per_stride[0]) / 1e6 / stride_s, 6),
                                             round(us(per_stride[1]) / 1e6 / stride_s, 6)],
            "fraction_of_sample_period_at_240mhz": [round(us(per_sample[0]) * fs / 1e6, 6),
                                                    round(us(per_sample[1]) * fs / 1e6, 6)],
            "assumed_clock_mhz": CLOCK_MHZ,
        },
        "forest_per_window_for_comparison": {
            "source": "firmware/test/esp32_cycles.json (same method; estimate, not silicon)",
            "cycles_per_window": forest["cycles_per_window"],
            "ms_per_window_at_240mhz": forest["ms_per_window_at_240mhz"],
            "fraction_of_stride_at_240mhz": forest["fraction_of_stride_at_240mhz"],
            "forest_over_ta_cycles_ratio": [round(f_lo / per_stride[1], 1), round(f_hi / per_stride[0], 1)],
            "ratio_note": "forest window cost / TA cost per stride (67 samples + one window end); "
                          "low = forest best / TA worst, high = forest worst / TA best",
        },
        "not_covered": (
            "Interrupt and BLE-stack preemption, the sampler task's I2C read, the gate, and any effect of "
            "running ca_ta_push on core 0 next to the sampler. A board's PERF counter would replace this "
            "estimate; the TA path in collar.ino (CA_DETECTOR_TURN_ANGLE) is compiled, not executed."
        ),
    }
    TA_OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result["cost_esp32_estimate"][k] for k in (
        "instructions_per_sample", "cycles_per_sample", "cycles_per_stride", "ms_per_stride_at_240mhz")}
        | {"forest_over_ta": result["forest_per_window_for_comparison"]["forest_over_ta_cycles_ratio"]},
        indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

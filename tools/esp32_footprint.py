#!/usr/bin/env python3
"""Compile the collar firmware for the ESP32 and record its memory footprint.

Writes firmware/test/esp32_build.json with:

* the whole image (text = flash, data = static RAM), as arduino-cli reports it;
* the detection core alone (ca_features, ca_forest, ca_verify, ca_ring):
  code, read-only tables and static RAM, summed from the compiled objects;
* the static buffers the sketch allocates for the core (ring, window, scratch).

This needs no hardware, only arduino-cli and the esp32 board package.  Usage:

    python3 tools/esp32_footprint.py [--cli PATH] [--fqbn esp32:esp32:esp32]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SKETCH = REPO / "firmware" / "collar"
OUT = REPO / "firmware" / "test" / "esp32_build.json"
IDE_CLI = Path("/Applications/Arduino IDE.app/Contents/Resources/app/lib/backend/resources/arduino-cli")
CORE_OBJECTS = ("ca_features", "ca_forest", "ca_verify", "ca_ring")
SKETCH_BUFFERS = ("g_ring", "g_window", "g_scratch", "g_features", "g_gate")


def find_cli(explicit: str | None) -> str:
    for cand in (explicit, shutil.which("arduino-cli"), str(IDE_CLI)):
        if cand and Path(cand).exists():
            return cand
    raise SystemExit("arduino-cli not found; pass --cli")


def find_tool(name: str) -> str:
    root = Path.home() / "Library" / "Arduino15" / "packages" / "esp32" / "tools"
    for base in (root, Path.home() / ".arduino15" / "packages" / "esp32" / "tools"):
        hits = sorted(base.glob(f"**/bin/{name}")) if base.exists() else []
        if hits:
            return str(hits[-1])
    raise SystemExit(f"{name} not found in the esp32 board package")


def sections(size_tool: str, obj: Path) -> dict[str, int]:
    out = subprocess.run([size_tool, "-A", str(obj)], check=True, capture_output=True, text=True).stdout
    acc = {"code": 0, "rodata": 0, "ram": 0}
    for line in out.splitlines():
        m = re.match(r"^(\.\S+)\s+(\d+)\s+\d+", line)
        if not m:
            continue
        name, size = m.group(1), int(m.group(2))
        if name.startswith((".text", ".literal", ".iram")):
            acc["code"] += size
        elif name.startswith(".rodata"):
            acc["rodata"] += size
        elif name.startswith((".bss", ".data", ".dram")):
            acc["ram"] += size
    return acc


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli")
    ap.add_argument("--fqbn", default="esp32:esp32:esp32")
    args = ap.parse_args()
    cli = find_cli(args.cli)

    with tempfile.TemporaryDirectory() as tmp:
        build = Path(tmp)
        res = subprocess.run(
            [cli, "compile", "--fqbn", args.fqbn, "--build-path", str(build), "--json", str(SKETCH)],
            check=True, capture_output=True, text=True)
        br = json.loads(res.stdout)["builder_result"]
        image = {s["name"]: {"bytes": s["size"], "max_bytes": s["max_size"]} for s in br["executable_sections_size"]}

        size_tool = find_tool("xtensa-esp32-elf-size")
        nm_tool = find_tool("xtensa-esp32-elf-nm")
        core = {"code": 0, "rodata": 0, "ram": 0}
        for name in CORE_OBJECTS:
            for k, v in sections(size_tool, build / "sketch" / "src" / f"{name}.c.o").items():
                core[k] += v

        elf = next(build.glob("*.ino.elf"))
        nm = subprocess.run([nm_tool, "-S", "-C", str(elf)], check=True, capture_output=True, text=True).stdout
        buffers = {}
        for line in nm.splitlines():
            parts = line.split()
            if len(parts) == 4 and parts[3] in SKETCH_BUFFERS:
                buffers[parts[3]] = int(parts[1], 16)

    out = {
        "fqbn": args.fqbn,
        "board_platform": f"{br['board_platform']['id']} {br['board_platform']['version']}",
        "image_flash_bytes": image["text"]["bytes"],
        "image_flash_max_bytes": image["text"]["max_bytes"],
        "image_static_ram_bytes": image["data"]["bytes"],
        "image_static_ram_max_bytes": image["data"]["max_bytes"],
        "core_code_bytes": core["code"],
        "core_rodata_bytes": core["rodata"],
        "core_static_ram_bytes": core["ram"],
        "sketch_core_buffers_bytes": buffers,
        "sketch_core_buffers_total_bytes": sum(buffers.values()),
        "note": "Compiled, not executed: sizes are from the linker and the compiled objects.",
    }
    OUT.write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

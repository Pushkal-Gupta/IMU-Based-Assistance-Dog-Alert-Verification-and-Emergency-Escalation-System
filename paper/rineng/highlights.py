#!/usr/bin/env python3
"""Write paper/rineng/build/highlights.txt for the Results in Engineering submission.

Highlights are plain text (no LaTeX), 3-5 bullets of at most 85 characters
including spaces.  Numbers come from paper/generated/numbers.json like
everything else; the script fails if a bullet is too long or a key is missing.

    python paper/rineng/highlights.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAPER = HERE.parent
LIMIT = 85

HIGHLIGHTS = (
    "Collar-to-caregiver alert pipeline for assistance dogs, from IMU to acknowledged page",
    "Turn-angle detector with no learned weights; C port gives identical alerts to Python",
    "Comparable to a random forest on continuous data; verdict held over {rpt.nforest} forest seeds",
    "TLA+ model checking found two escalation-watchdog design flaws, both now fixed",
    "Weekly-page target ~{req.maxfah} FA/h needs {req.hours}+ h of alarm-free wear to demonstrate",
)


def main() -> int:
    numbers = json.loads((PAPER / "generated" / "numbers.json").read_text())
    out, bad = [], []
    for h in HIGHLIGHTS:
        text = h
        for key, value in numbers.items():
            text = text.replace("{" + key + "}", value.replace("{,}", ","))
        if "{" in text:
            bad.append(f"unresolved key: {text}")
        if len(text) > LIMIT:
            bad.append(f"{len(text)} > {LIMIT} characters: {text}")
        out.append(text)
    for line in bad:
        print(line, file=sys.stderr)
    if bad:
        return 1
    (HERE / "build").mkdir(exist_ok=True)
    (HERE / "build" / "highlights.txt").write_text("\n".join(f"- {t}" for t in out) + "\n")
    for t in out:
        print(f"{len(t):3d}  {t}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

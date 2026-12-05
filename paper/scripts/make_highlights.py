#!/usr/bin/env python3
"""Write paper/build/highlights.txt for the Elsevier submission.

Highlights are plain text (no LaTeX), 3-5 bullets of at most 85 characters
including spaces.  Numbers come from generated/numbers.json like everything
else; the build fails if a bullet is too long or a key is missing.

    python paper/scripts/make_highlights.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PAPER = Path(__file__).resolve().parents[1]
LIMIT = 85

HIGHLIGHTS = (
    "Turn-angle detection of a dog's spin alert from a collar IMU, with no learned weights",
    "Comparable to a learned pipeline on continuous recordings, with two parameters",
    "Net turn, not motion vigour, separates the alert; gravity projection adds little",
    "Invariant to a fixed collar rotation without training data; the forest was not",
    "Scenario target ~{req.maxfah} FA/h ({reqgrid.week.lo}-{reqgrid.week.hi}) for a weekly page; needs {req.hours}+ h of wear",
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
    (PAPER / "build").mkdir(exist_ok=True)
    (PAPER / "build" / "highlights.txt").write_text("\n".join(f"- {t}" for t in out) + "\n")
    for t in out:
        print(f"{len(t):3d}  {t}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

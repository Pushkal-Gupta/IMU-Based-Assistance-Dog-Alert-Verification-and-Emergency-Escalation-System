#!/usr/bin/env python3
"""Build and test the Java backend; write a summary the paper reads.

    python tools/backend_tests.py          # or: make backend-test

Runs ``mvn test`` on backend/pom.xml (``$MVN``, then ``mvn`` on the PATH, then
a Maven wrapper distribution under ~/.m2) and summarises the Surefire reports
into ``backend/test-results.json``: test counts, and the number of randomised
fault schedules the conformance test checks against the formal model.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
REPORTS = BACKEND / "target" / "surefire-reports"
OUT = BACKEND / "test-results.json"
CONFORMANCE = BACKEND / "src/test/java/ie/dcu/canine/alert/service/WatchdogConformanceTest.java"


def find_maven() -> str | None:
    if os.environ.get("MVN"):
        return os.environ["MVN"]
    if shutil.which("mvn"):
        return "mvn"
    for candidate in sorted((Path.home() / ".m2/wrapper/dists").glob("apache-maven-*/*/apache-maven-*/bin/mvn")):
        return str(candidate)
    return None


def conformance_episodes() -> int:
    src = CONFORMANCE.read_text()
    per_seed = int(re.search(r"EPISODES\s*=\s*(\d+)", src).group(1))
    seeds = re.search(r"@ValueSource\(longs\s*=\s*\{([^}]*)\}\)", src).group(1)
    return per_seed * len([s for s in seeds.split(",") if s.strip()])


def main() -> int:
    mvn = find_maven()
    if mvn is None:
        print("Maven not found; set MVN or install Maven", file=sys.stderr)
        return 2
    proc = subprocess.run([mvn, "-q", "-f", str(BACKEND / "pom.xml"), "test"], cwd=REPO)

    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    classes = []
    for report in sorted(REPORTS.glob("TEST-*.xml")):
        suite = ET.parse(report).getroot()
        for key in totals:
            totals[key] += int(suite.get(key, 0))
        classes.append(suite.get("name"))
    summary = {
        **totals,
        "passed": totals["tests"] - totals["failures"] - totals["errors"] - totals["skipped"],
        "conformance_episodes": conformance_episodes(),
        "suites": classes,
        "maven_exit_code": proc.returncode,
    }
    OUT.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"backend: {summary['passed']}/{summary['tests']} tests passed; wrote {OUT.relative_to(REPO)}")
    return 0 if proc.returncode == 0 and totals["failures"] + totals["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Run simulation checks and save a report under replays/verification.

Quick checks include seeded synthetic positions. Larger scopes require
the ranked replay corpus and fail when no frames can be compared.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Tuple

# Use the SAME python that invoked this runner, so children inherit the
# correct interpreter (avoids Python 3.9 vs 3.13 mismatch when the hook
# fires via /usr/bin/env python3 but the repo targets a newer Python via
# dataclass slots=True etc.).
PY = sys.executable

ROOT = Path(__file__).resolve().parent.parent.parent.parent  # repo root
SIM = Path(__file__).resolve().parent
REPORTS_DIR = ROOT / "replays" / "verification"
TIMING_CSV = REPORTS_DIR / "timing_history.csv"


def _run(cmd: list, label: str, timeout: int = 600) -> Tuple[bool, float, str]:
    """Run a subprocess; return (ok, wall_s, tail_of_output)."""
    t0 = time.perf_counter()
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout, cwd=ROOT)
        dt = time.perf_counter() - t0
        tail = (cp.stdout[-1000:] + "\n---stderr:\n" + cp.stderr[-500:]).strip()
        return (cp.returncode == 0, dt, tail)
    except subprocess.TimeoutExpired:
        dt = time.perf_counter() - t0
        return (False, dt, f"[TIMEOUT after {timeout}s] {label}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope", choices=("quick", "short", "full", "heavy"),
                     default="quick")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    steps: List[Tuple[str, list, int]] = []

    # Always: dtype propagation + dual-mode parity
    steps.append((
        "float32_propagation",
        [PY, "-m", "algos.athena.sim.tests.test_float32_propagation"],
        60,
    ))
    steps.append((
        "mode_parity",
        [PY, "-m", "algos.athena.sim.tests.test_mode_parity"],
        300,
    ))

    # Public checkout has no ranked replay corpus; always exercise both
    # execution modes on seeded synthetic positions instead of passing zero turns.
    steps.append(("synthetic_dual_mode_120", [PY, "-m", "algos.athena.sim.fuzz",
                  "--n", "120", "--seed", str(args.seed)], 120))

    if args.scope in ("short", "full", "heavy"):
        steps.append((
            "validator",
            [PY, "algos/athena/sim/validate.py", "--full"],
            300,
        ))
        steps.append((
            "metamorphic_120",
            [PY, "-m", "algos.athena.sim.metamorphic",
             "--fuzz-n", "120", "--seed", str(args.seed)],
            120,
        ))

    if args.scope in ("full", "heavy"):
        steps.append((
            "fuzz_10k",
            [PY, "-m", "algos.athena.sim.fuzz",
             "--n", "10000", "--seed", str(args.seed)],
            300,
        ))
        steps.append((
            "metamorphic_1200",
            [PY, "-m", "algos.athena.sim.metamorphic",
             "--fuzz-n", "1200", "--seed", str(args.seed)],
            300,
        ))

    if args.scope == "heavy":
        steps.append((
            "fuzz_100k",
            [PY, "-m", "algos.athena.sim.fuzz",
             "--n", "100000", "--seed", str(args.seed)],
            1200,
        ))

    REPORTS_DIR.mkdir(parents=True,exist_ok=True)
    today = datetime.date.today().isoformat()
    report_path = REPORTS_DIR / f"{today}_{args.scope}_{time.time_ns()}.md"

    results = []
    any_fail = False
    for label, cmd, timeout in steps:
        print(f"==> {label}")
        ok, dt, tail = _run(cmd, label, timeout=timeout)
        status = "FAIL" if not ok else "SKIP" if tail.startswith("SKIP") else "PASS"
        print(f"    {status}  {dt:.1f}s")
        results.append((label, status, dt, tail))
        if not ok:
            any_fail = True

    # Report
    lines = [f"# Parity report — {today}", ""]
    lines.append(f"Scope: `{args.scope}`, seed: `{args.seed}`")
    lines.append("")
    lines.append("| Gate | Result | Wall | ")
    lines.append("|---|---|---|")
    for label, status, dt, _ in results:
        lines.append(f"| {label} | {status} | {dt:.1f}s |")
    lines.append("")
    lines.append(f"**Overall: {'PASS' if not any_fail else 'FAIL'}**")
    lines.append("")
    for label, ok, dt, tail in results:
        lines.append(f"## {label}")
        lines.append("```")
        lines.append(tail)
        lines.append("```")
    report_path.write_text("\n".join(lines))
    print()
    print(f"Report: {report_path}")

    # One row per check keeps the columns stable across scopes.
    new_file = not TIMING_CSV.exists()
    with TIMING_CSV.open("a", newline="") as stream:
        writer = csv.writer(stream)
        if new_file:
            writer.writerow(("date", "scope", "seed", "check", "status", "seconds"))
        for label, status, dt, _ in results:
            writer.writerow((today, args.scope, args.seed, label, status, round(dt, 3)))

    return 0 if not any_fail else 1


if __name__ == "__main__":
    sys.exit(main())

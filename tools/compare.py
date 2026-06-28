"""Compare Python and Rust from the same synthetic positions or replay turns."""

from __future__ import annotations

import argparse
from pathlib import Path

from agent.policy.sim_eval import CONFIG_PATH, native_simulator, py_state_to_dict
from agent.sim.config import SimConfig
from agent.sim.pysim import simulate_action_phase

from .positions import positions
from .validate import _close_hp, replay_turns


def _compare_final_states(py_state, rs_state, *, tol_ulp: int = 1) -> list[str]:
    """Compare every field in the search state, including creation order."""
    expected = py_state_to_dict(py_state)
    diffs = []
    for field in ("turn", "p1", "p2"):
        if expected[field] != rs_state[field]:
            diffs.append(f"{field}: py={expected[field]} rs={rs_state[field]}")
    for group in ("structures", "mobiles"):
        py, rs = expected[group], rs_state[group]
        if len(py) != len(rs):
            diffs.append(f"{group} count: py={len(py)} rs={len(rs)}")
        for idx, (a, b) in enumerate(zip(py, rs)):
            for field, value in a.items():
                actual = b[field]
                if field in ("xy", "spawn_xy"):
                    actual = list(actual)
                if group == "mobiles" and field in ("hp", "shield"):
                    equal = _close_hp(value, actual, tol_ulp)
                else:
                    equal = value == actual
                if not equal:
                    diffs.append(f"{group}[{idx}].{field}: py={value} rs={actual}")
    return diffs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--positions", type=int, default=0, help="Number of synthetic positions")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("replays", nargs="*", type=Path)
    args = parser.parse_args()
    if args.positions < 0 or args.seed < 0 or not (args.positions or args.replays):
        parser.error("Supply replay files or a positive --positions count and a nonnegative seed")

    native = native_simulator(CONFIG_PATH)
    if native is None:
        parser.error("Build the Rust module first with python -m pip install ./simulator")
    config = SimConfig.load()

    def cases():
        yield from positions(args.positions, args.seed)
        for path in args.replays:
            for turn, state, _, _ in replay_turns(path, config):
                yield f"{path.name} turn {turn}", state

    total = mismatches = 0
    for name, state in cases():
        # Rust builds its own board. The Python reference mutates its input.
        result = native.simulate(py_state_to_dict(state))
        simulate_action_phase(state, config)
        total += 1
        differences = _compare_final_states(state, result)
        if differences:
            if not mismatches:
                print(f"{name}: {differences[0]}")
            mismatches += 1
    print(f"{total:,} positions compared, {mismatches} mismatches")
    return int(not total or mismatches > 0)


if __name__ == "__main__":
    raise SystemExit(main())

"""Compare the Python simulation with the 23 fields recorded in each Java action frame.

The full comparison checks six player stats, eight unit lists and nine event
buckets. Every column and frame count must agree after the float32 and
event ordering rules are applied.
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from agent.sim.config import (
    IDX_REMOVE,
    IDX_UPGRADE,
    MOBILE_TYPES,
    STRUCTURE_TYPES,
    SimConfig,
)
from agent.sim.pysim import (
    apply_deploy_actions,
    simulate_action_phase_iter,
)
from agent.sim.state import PlayerStats, SimState, Structure

from .event_canonical import CANONICAL_KEYS, bucket_keys


def _build_state_from_deploy_frame(df: dict, config: SimConfig) -> SimState:
    """Upgrade markers disambiguate damaged structures with less than base HP."""
    state = SimState(
        turn=df["turnInfo"][1],
        structures={},
        mobiles=[],
        p1=PlayerStats(*map(np.float32, df["p1Stats"][:3])),
        p2=PlayerStats(*map(np.float32, df["p2Stats"][:3])),
    )
    structures = []
    for player, key in ((1, "p1Units"), (2, "p2Units")):
        units = df[key]
        upgraded = {str(entry[3]) for entry in units[IDX_UPGRADE]}
        # The health slot of a removal marker holds the remaining delay.
        remaining = {(x, y): int(delay) for x, y, delay, _ in units[IDX_REMOVE]}
        for type_idx in STRUCTURE_TYPES:
            for x, y, hp, uid in units[type_idx]:
                xy = (x, y)
                unit = Structure(
                    xy, type_idx, str(uid) in upgraded, np.float32(hp), str(uid), player
                )
                if xy in remaining:
                    spec = config.structure_spec(type_idx, unit.upgraded)
                    unit.turn_start_removal = (
                        state.turn + remaining[xy] - spec.turns_required_to_remove
                    )
                    state.pending_removal_xys.add(xy)
                structures.append(unit)
    # A replay groups units by type and player. IDs recover global creation order.
    state.structures = {s.xy: s for s in sorted(structures, key=lambda unit: int(unit.uid))}
    return state


STAT_COLS = ("p1_hp", "p2_hp", "p1_sp", "p2_sp", "p1_mp", "p2_mp")
UNIT_COLS = (
    "p1_structures",
    "p1_mobiles",
    "p1_removal_pseudo",
    "p1_upgrade_pseudo",
    "p2_structures",
    "p2_mobiles",
    "p2_removal_pseudo",
    "p2_upgrade_pseudo",
)
EVENT_COLS = (
    "event_attack",
    "event_breach",
    "event_damage",
    "event_death",
    "event_melee",
    "event_move",
    "event_selfDestruct",
    "event_shield",
    "event_spawn",
)
ALL_COLS = STAT_COLS + UNIT_COLS + EVENT_COLS


@dataclass
class FrameDiff:
    replay: str
    turn: int
    frame: int
    # Mismatches: {col_name: (sim_value, replay_value)}; omit cols that match.
    mismatches: dict[str, tuple[Any, Any]] = field(default_factory=dict)


# The replay writes Java floats as short decimal strings. Round only the
# damage, shield and health fields back to single precision before comparing.
_EVENT_FLOAT_SLOT = {"attack": 2, "breach": 1, "damage": 1, "selfDestruct": 2, "shield": 2}


def _normalize(entries: list, slot: int) -> list:
    return [[*e[:slot], np.float32(e[slot]), *e[slot + 1 :]] for e in entries]


def _close_hp(a, b, tol_ulp: int) -> bool:
    """For nonnegative float32 health, adjacent bit patterns are one ULP apart."""
    a, b = np.float32(a), np.float32(b)
    if not (np.isfinite(a) and np.isfinite(b)):
        return False
    return a == b or abs(int(a.view(np.int32)) - int(b.view(np.int32))) <= tol_ulp


def _cmp_unit_lists(sv: list, rv: list, tol_ulp: int = 0) -> bool:
    """Only mobiles allow reordering and a one-ULP difference in health plus shield."""
    if len(sv) != len(rv):
        return False
    if sv == rv:
        return True
    if not tol_ulp:
        return _normalize(sv, 2) == _normalize(rv, 2)

    def identity(e):
        return e[3], e[0], e[1]

    for a, b in zip(sorted(sv, key=identity), sorted(rv, key=identity)):
        if identity(a) != identity(b) or not _close_hp(a[2], b[2], tol_ulp):
            return False
    return True


def _cmp_event_lists(sv: list, rv: list, bucket: str) -> bool:
    if sv == rv:
        return True
    if len(sv) != len(rv):
        return False
    if bucket in _EVENT_FLOAT_SLOT:
        slot = _EVENT_FLOAT_SLOT[bucket]
        sv, rv = _normalize(sv, slot), _normalize(rv, slot)
    if bucket in CANONICAL_KEYS:
        return bucket_keys(bucket, sv) == bucket_keys(bucket, rv)
    return sv == rv


def _diff_frame(sim_frame: dict, rep_frame: dict) -> dict[str, tuple[Any, Any]]:
    """Retain the first mismatched unit type in each reported unit group."""
    out = {}
    for player in ("p1", "p2"):
        sim = sim_frame[player + "Stats"]
        replay = rep_frame[player + "Stats"]
        for idx, stat in enumerate(("hp", "sp", "mp")):
            if np.float32(sim[idx]) != np.float32(replay[idx]):
                out[f"{player}_{stat}"] = (sim[idx], replay[idx])

        sim = sim_frame[player + "Units"]
        replay = rep_frame[player + "Units"]
        # Each type has its own list. Flattening hides units that changed type.
        for name, types, tolerance in (
            ("structures", STRUCTURE_TYPES, 0),
            ("mobiles", MOBILE_TYPES, 1),
            ("removal_pseudo", (IDX_REMOVE,), 0),
            ("upgrade_pseudo", (IDX_UPGRADE,), 0),
        ):
            for idx in types:
                if not _cmp_unit_lists(sim[idx], replay[idx], tolerance):
                    out[f"{player}_{name}"] = (sim[idx], replay[idx])
                    break

    for column in EVENT_COLS:
        bucket = column.removeprefix("event_")
        sv = sim_frame["events"].get(bucket, [])
        rv = rep_frame["events"].get(bucket, [])
        if not _cmp_event_lists(sv, rv, bucket):
            out[column] = (sv, rv)
    return out


def _turn_frames(path: Path):
    """Read one turn at a time and reject gaps or duplicates in its frame sequence."""
    deploy = None
    actions = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            frame = json.loads(line)
            if "unitInformation" in frame:
                continue
            info = frame["turnInfo"]
            if info[0] == 2:
                break
            if info[0] == 0 and info[2] == -1:
                if deploy is not None:
                    if not actions or info[1] != deploy["turnInfo"][1] + 1:
                        raise ValueError(f"{path} has a missing or duplicate turn before {info}")
                    yield deploy, actions
                deploy, actions = frame, []
            elif deploy is not None and info[:3] == [1, deploy["turnInfo"][1], len(actions)]:
                actions.append(frame)
            else:
                raise ValueError(f"{path} has an unexpected frame at {info}")
    if not deploy or not actions:
        raise ValueError(f"{path} has missing deploy or action frames")
    yield deploy, actions


def replay_turns(path: Path, config: SimConfig):
    """Rebuild each turn independently so a mismatch cannot affect later turns."""
    for deploy, observed in _turn_frames(path):
        state = _build_state_from_deploy_frame(deploy, config)
        # Placement order and replacement IDs affect subsequent attacks.
        ordered = [
            (player, [x, y, type_idx, uid])
            for (x, y), type_idx, uid, player in observed[0]["events"].get("spawn", [])
        ]
        events = []
        apply_deploy_actions(state, config, ordered_events=ordered, events=events)
        yield state.turn, state, events, observed


def validate_replay(path: Path, config: SimConfig) -> tuple[list[FrameDiff], dict[str, int]]:
    all_diffs = []
    total_turns = total_frames = frame_count_mismatches = 0
    for turn, state, events, observed in replay_turns(path, config):
        total_turns += 1
        simulated = simulate_action_phase_iter(
            state,
            config,
            total_frame_start=observed[0]["turnInfo"][3],
            seed_events=events,
        )
        count = 0
        for count, frame in enumerate(simulated, start=1):
            if count <= len(observed):
                mismatches = _diff_frame(frame, observed[count - 1])
                if mismatches:
                    all_diffs.append(FrameDiff(str(path), turn, count - 1, mismatches))
        matched = min(count, len(observed))
        total_frames += matched
        if count != len(observed):
            frame_count_mismatches += 1
            all_diffs.append(
                FrameDiff(str(path), turn, matched, {"frame_count": (count, len(observed))})
            )
    return all_diffs, {
        "total_turns": total_turns,
        "total_frames": total_frames,
        "frame_count_mismatches": frame_count_mismatches,
    }


CASCADE_COLS = {"p1_mobiles", "p2_mobiles", "event_damage", "event_selfDestruct"}


def validate_corpus(paths, config: SimConfig) -> dict:
    t0 = time.perf_counter()
    all_diffs: list[FrameDiff] = []
    total_turns_all = 0
    total_frames_all = 0
    frame_count_mismatches_all = 0
    for p in paths:
        diffs, stats = validate_replay(p, config)
        all_diffs.extend(diffs)
        if not stats["total_frames"]:
            raise ValueError(f"{p} contains no comparable action frames")
        total_turns_all += stats["total_turns"]
        total_frames_all += stats["total_frames"]
        frame_count_mismatches_all += stats["frame_count_mismatches"]
    t1 = time.perf_counter()
    wall = t1 - t0

    # Per-column aggregation.
    col_nonzero_frames: dict[str, int] = {c: 0 for c in ALL_COLS}
    col_nonzero_replays: dict[str, set] = {c: set() for c in ALL_COLS}
    # First example: {col: (replay, turn, frame, sim_val, rep_val)}
    col_first_example: dict[str, tuple] = {}
    frame_count_nonzero_replays: set = set()

    for d in all_diffs:
        for col, (sv, rv) in d.mismatches.items():
            if col == "frame_count":
                frame_count_nonzero_replays.add(d.replay)
                continue
            if col in col_nonzero_frames:
                col_nonzero_frames[col] += 1
                col_nonzero_replays[col].add(d.replay)
                if col not in col_first_example:
                    col_first_example[col] = (d.replay, d.turn, d.frame, sv, rv)

    return {
        "timing": {
            "wall_s": wall,
            "total_turns": total_turns_all,
            "total_frames": total_frames_all,
            "frames_per_s": total_frames_all / max(1e-6, wall),
            "sims_per_s": total_turns_all / max(1e-6, wall),
        },
        "columns": {
            c: {
                "nonzero_frames": col_nonzero_frames[c],
                "nonzero_replays": len(col_nonzero_replays[c]),
                "first_example": col_first_example.get(c),
            }
            for c in ALL_COLS
        },
        # A single frame can differ in several columns. Count its exposure once.
        "cascade_frames": sum(not CASCADE_COLS.isdisjoint(d.mismatches) for d in all_diffs),
        "frame_count_nonzero_replays": sorted(frame_count_nonzero_replays),
        "frame_count_mismatches_total": frame_count_mismatches_all,
    }


def print_report(report: dict) -> bool:
    timing = report["timing"]
    frames = timing["total_frames"]
    if not frames:
        print("No comparable action frames.")
        return False
    print(f"{timing['total_turns']} turns, {frames:,} action frames, {len(ALL_COLS)} fields")
    print(f"{timing['sims_per_s']:.1f} turns/s")
    frame_errors = report["frame_count_mismatches_total"]
    if frame_errors:
        print(f"{frame_errors} turns with different frame counts")
    exact = frame_errors == 0
    for name, column in report["columns"].items():
        if column["nonzero_frames"]:
            print(
                f"{name} differs in {column['nonzero_frames']} frames. First difference {column['first_example']!r}"
            )
            exact = False
    # Count each frame once even when several order-sensitive fields differ.
    residual = report["cascade_frames"]
    print(f"{residual} frames with differences in order-sensitive fields")
    return exact and residual == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replays", nargs="+", type=Path)
    args = parser.parse_args()
    report = validate_corpus(args.replays, SimConfig.load())
    return 0 if print_report(report) else 1


if __name__ == "__main__":
    raise SystemExit(main())

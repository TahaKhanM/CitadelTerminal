#!/usr/bin/env python3
"""Evaluate one agent against a panel, playing each opponent on both sides."""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from match_runner import (
    CONFIG_JSON,
    ENGINE_JAR,
    REPO_ROOT,
    positive_int,
    resolve_algo,
    run_series,
    summarize_results,
)

DEFAULT_OPPONENTS = (
    "C1GamesStarterKit-master/python-algo",
    "algos/baselines/heuristic_v1",
    "algos/baselines/heuristic_v2",
    "algos/baselines/v13_second_ring",
)


def _percentile(values, p):
    """Linearly interpolate between sorted samples at rank (n - 1) p / 100."""
    if not values:
        return None
    ordered = sorted(values)
    rank = (len(ordered) - 1) * p / 100
    lo = int(rank)
    hi = min(lo + 1, len(ordered) - 1)
    return round(ordered[lo] + (rank - lo) * (ordered[hi] - ordered[lo]), 2)


def _rate(wins, games):
    return round(wins / games, 4) if games else None


def evaluate_matchup(
    algo_path: Path, opp_path: Path, n: int, out_dir: Path, workers: int, timeout_sec: int
):
    results = run_series(algo_path, opp_path, out_dir, n, workers, timeout_sec)
    summary = summarize_results(results, n)
    times, turns, deltas = [], [], []
    side_games = {"p1": 0, "p2": 0}
    side_wins = {"p1": 0, "p2": 0}
    for game in results:
        side, other = ("p1", "p2") if game["game_id"] <= n else ("p2", "p1")
        game["algo_side"] = side.upper()
        if "error" in game:
            continue
        winner = game["winner"]
        game["result"] = "tie" if winner == "tie" else "win" if winner == side else "loss"
        side_games[side] += 1
        side_wins[side] += int(winner == side)
        game["hp_delta"] = game[side + "_hp"] - game[other + "_hp"]
        deltas.append(game["hp_delta"])
        if game.get("turns") is not None:
            turns.append(game["turns"])
        times.extend(game.get("turn_times_ms", {}).get(side, {}).values())

    p1, p2 = (_rate(side_wins[s], side_games[s]) for s in ("p1", "p2"))
    interval = [round(summary[k], 4) for k in ("ci_low", "ci_high")]
    return {
        "name": opp_path.name,
        "path": str(opp_path),
        "games": summary["completed"],
        "attempted": summary["total"],
        "wins": summary["a_wins"],
        "losses": summary["b_wins"],
        "ties": summary["ties"],
        "win_rate": _rate(summary["a_wins"], summary["completed"]),
        "wilson_ci": interval if summary["completed"] else None,
        "mean_hp_delta": round(mean(deltas), 2) if deltas else None,
        "mean_turns": round(mean(turns), 2) if turns else None,
        "crashes": summary["errors"],
        "complete": summary["complete"],
        "wr_algo_as_p1": p1,
        "wr_algo_as_p2": p2,
        "mirror_balance_flag": abs(p1 - p2) > 0.2 if p1 is not None and p2 is not None else None,
        "turn_times_ms": times,
        "games_detail": results,
    }


def render_markdown(report):
    overall = report["overall"]
    lines = [f"# Evaluation of `{report['algo']}`", ""]
    if not overall["complete"]:
        lines.append(
            "**Incomplete evaluation.** Review failed and missing matches before comparing agents."
        )
    if overall["total_games"]:
        lines.append(
            f"{overall['total_games']} completed games, {overall['overall_wr']:.1%} wins including ties in the denominator."
        )
    else:
        lines.append("No games completed. Win rate unavailable.")
    lines.extend(
        [
            "",
            "| Opponent | Played / planned | W–L–T | Win rate | Nominal Wilson 95% | Mean ΔHP | Mean turns | Errors |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in report["opponents"]:
        rate = f"{row['win_rate']:.1%}" if row["games"] else "—"
        interval = " – ".join(f"{v:.1%}" for v in row["wilson_ci"]) if row["games"] else "—"
        hp = f"{row['mean_hp_delta']:+.1f}" if row["games"] else "—"
        turns = row["mean_turns"] if row["mean_turns"] is not None else "—"
        lines.append(
            f"| `{row['name']}` | {row['games']} / {row['attempted']} | "
            f"{row['wins']}–{row['losses']}–{row['ties']} | {rate} | "
            f"{interval} | {hp} | {turns} | {row['crashes']} |"
        )
    lines.extend(["", "Fixed opponents and repeated seeds can produce dependent outcomes."])
    if report["skipped"]:
        lines.append("Missing opponents include " + ", ".join(report["skipped"]) + ".")
    for row in report["opponents"]:
        if row["mirror_balance_flag"]:
            lines.append(
                f"Side imbalance against `{row['name']}` "
                f"({row['wr_algo_as_p1']:.1%} as P1 and {row['wr_algo_as_p2']:.1%} as P2)."
            )
    times = report["compute"]
    if times["p50_turn_ms"] is not None:
        lines.append(
            f"Turn times were {times['p50_turn_ms']} ms at p50, {times['p95_turn_ms']} ms "
            f"at p95 and {times['p99_turn_ms']} ms at p99."
        )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("algo")
    parser.add_argument(
        "--opponents", default="", help="Additional comma-separated opponent directories"
    )
    parser.add_argument(
        "--replace-opponents", action="store_true", help="Use only explicitly named opponents"
    )
    parser.add_argument("--n", type=positive_int, default=10, help="Games per side per opponent")
    parser.add_argument(
        "--out", type=Path, help="JSON path, defaults to the run's replay directory"
    )
    parser.add_argument("--workers", default="auto")
    parser.add_argument("--timeout", type=positive_int, default=480, help="Seconds per match")
    args = parser.parse_args(argv)
    if not ENGINE_JAR.is_file() or not CONFIG_JSON.is_file():
        parser.error(f"Local evaluation requires {ENGINE_JAR} and {CONFIG_JSON}")
    try:
        algo = resolve_algo(args.algo)
        workers = (
            min(os.cpu_count() or 1, 2 * args.n)
            if args.workers == "auto"
            else positive_int(args.workers)
        )
    except (ValueError, FileNotFoundError, argparse.ArgumentTypeError) as exc:
        parser.error(str(exc))

    opponents = {}
    skipped = []
    explicit = [name.strip() for name in args.opponents.split(",") if name.strip()]
    defaults = [] if args.replace_opponents else list(DEFAULT_OPPONENTS)
    for name in defaults + explicit:
        try:
            path = resolve_algo(name)
        except FileNotFoundError:
            skipped.append(name)
            continue
        if path == algo and name not in explicit:
            continue
        if path.name in opponents and opponents[path.name] != path:
            parser.error(f"Opponent directory names must be unique: {path.name}")
        opponents[path.name] = path
    if not opponents:
        parser.error("No valid opponents selected")

    started = time.monotonic()
    directory = REPO_ROOT / "replays" / f"evaluate_{algo.name}_{time.time_ns()}"
    directory.mkdir(parents=True)
    output = args.out or directory / "summary.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    rows, times, details = [], [], {}
    for name, path in opponents.items():
        print(f"Evaluating {algo.name} against {name}", file=sys.stderr)
        row = evaluate_matchup(algo, path, args.n, directory / f"vs_{name}", workers, args.timeout)
        times.extend(row.pop("turn_times_ms"))
        details[name] = row.pop("games_detail")
        rows.append(row)
    completed = sum(row["games"] for row in rows)
    failed = any(not row["complete"] for row in rows)
    complete = not skipped and not failed and completed > 0
    report = {
        "algo": str(algo.relative_to(REPO_ROOT)) if algo.is_relative_to(REPO_ROOT) else str(algo),
        "algo_path": str(algo),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "n_per_opponent": args.n,
        "wall_seconds": round(time.monotonic() - started, 2),
        "workers": workers,
        "opponents": rows,
        "games_detail": details,
        "overall": {
            "total_games": completed,
            "overall_wr": _rate(sum(row["wins"] for row in rows), completed),
            "any_crashes": failed,
            "complete": complete,
        },
        "compute": {f"p{p}_turn_ms": _percentile(times, p) for p in (50, 95, 99)},
        "skipped": skipped,
        "replays_dir": str(directory),
    }
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(f"Saved {output}", file=sys.stderr)
    print(render_markdown(report))
    return int(not complete)


if __name__ == "__main__":
    raise SystemExit(main())

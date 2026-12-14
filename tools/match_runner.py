"""Isolated engine execution and validated replay outcomes for local evaluation."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import signal
import subprocess
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_JAR = REPO_ROOT / "C1GamesStarterKit-master/engine.jar"
CONFIG_JSON = REPO_ROOT / "configs/competition-game-configs.json"


def resolve_algo(name: str) -> Path:
    for path in (Path(name), REPO_ROOT / name, REPO_ROOT / "algos" / name):
        if path.is_dir() and (path / "run.sh").is_file():
            return path.resolve()
    raise FileNotFoundError(f"Cannot find an algo with run.sh: {name}")


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def replay_outcome(path: Path) -> dict:
    """Read one sample per turn and require a clean engine terminal frame."""
    final = None
    times = {"p1": {}, "p2": {}}
    turns = set()
    with path.open() as stream:
        for line in stream:
            if not line.strip():
                continue
            final = json.loads(line)
            if not isinstance(final, dict):
                raise ValueError("invalid replay frame")
            info = final.get("turnInfo") or []
            # The deploy frame still carries the previous turn's time. The
            # first action frame includes the current decision, even on the
            # last turn when there will be no subsequent deploy frame.
            if len(info) < 3 or info[0] != 1 or info[2] != 0:
                continue
            turn = info[1]
            turns.add(turn)
            for side, samples in times.items():
                stats = final.get(side + "Stats") or []
                if len(stats) > 3 and isinstance(stats[3], (int, float)):
                    if math.isfinite(stats[3]) and stats[3] >= 0:
                        samples[turn] = stats[3]

    if not final or (final.get("turnInfo") or [None])[0] != 2:
        raise ValueError("replay has no terminal frame")
    try:
        hp = [float(final[key][0]) for key in ("p1Stats", "p2Stats")]
    except (TypeError, KeyError, IndexError) as exc:
        raise ValueError("invalid terminal HP") from exc
    if not all(math.isfinite(value) for value in hp):
        raise ValueError("non-finite terminal HP")
    end = final.get("endStats")
    if (
        not isinstance(end, dict)
        or type(end.get("winner")) is not int
        or end["winner"] not in (0, 1, 2)
    ):
        raise ValueError("terminal frame has no valid engine winner")
    for player in ("player1", "player2"):
        stats = end.get(player, {})
        if not isinstance(stats, dict) or stats.get("crashed") or stats.get("timeout_death"):
            raise ValueError(f"{player} crashed or timed out")
    return {
        "winner": {0: "tie", 1: "p1", 2: "p2"}[end["winner"]],
        "p1_hp": hp[0],
        "p2_hp": hp[1],
        "engine_stats": end,
        "turns": len(turns) or None,
        "turn_times_ms": times,
    }


def run_one_match(task):
    """Pickleable worker used by bestof, tournament and evaluate.

    task = (p1_dir, p2_dir, out_dir, game_id, timeout_seconds).
    A worker owns its config and replay directory. Failures retain diagnostic
    tails and never receive a winner. On timeout kill the whole Java/bot group.
    """
    p1, p2, output, game_id, timeout = task
    p1, p2, output = Path(p1), Path(p2), Path(output)
    started = time.monotonic()
    result = {"game_id": game_id, "p1": p1.name, "p2": p2.name}
    try:
        with tempfile.TemporaryDirectory(prefix="cit_match_") as scratch:
            scratch = Path(scratch)
            shutil.copyfile(CONFIG_JSON, scratch / "game-configs.json")
            (scratch / "replays").mkdir()
            command = [
                "java",
                "-jar",
                str(ENGINE_JAR),
                "work",
                str(p1 / "run.sh"),
                str(p2 / "run.sh"),
            ]
            proc = subprocess.Popen(
                command,
                cwd=scratch,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                # Supported local platforms are macOS and Linux/WSL.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                stdout, stderr = proc.communicate()
                result["error"] = f"timeout after {timeout}s"
            result["returncode"] = proc.returncode
            result["stdout_tail"] = stdout.splitlines()[-8:]
            result["stderr_tail"] = stderr.splitlines()[-8:]
            replays = sorted((scratch / "replays").glob("*.replay"))
            if replays:
                output.mkdir(parents=True, exist_ok=True)
                dest = output / f"game_{game_id:03d}_{p1.name}_vs_{p2.name}.replay"
                shutil.copyfile(replays[-1], dest)
                result["replay"] = str(dest)
            if "error" not in result:
                if proc.returncode != 0:
                    result["error"] = f"engine exited with status {proc.returncode}"
                elif len(replays) != 1:
                    result["error"] = f"expected one replay, found {len(replays)}"
                else:
                    result.update(replay_outcome(dest))
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    result["duration"] = time.monotonic() - started
    return result


def wilson_interval(wins: int, total: int, z: float = 1.96):
    """Nominal Bernoulli interval; repeated deterministic fixtures are not iid."""
    if not (0 <= wins <= total) or not math.isfinite(z) or z <= 0:
        raise ValueError("require 0 <= wins <= total and z > 0")
    if total == 0:
        return 0.0, 1.0
    p = wins / total
    denom = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def summarize_results(results, n):
    """A is P1 for games 1..n and P2 thereafter; errors are unobserved games."""
    if n <= 0:
        raise ValueError("games per side must be positive")
    ids = [r["game_id"] for r in results]
    if len(ids) != len(set(ids)) or any(i < 1 or i > 2 * n for i in ids):
        raise ValueError("duplicate or out-of-range game id")
    wins_a = wins_b = ties = 0
    errors = 2 * n - len(ids)
    for result in results:
        if "error" in result:
            errors += 1
        elif result.get("winner") not in ("p1", "p2", "tie"):
            raise ValueError("unknown match winner")
        elif result["winner"] == "tie":
            ties += 1
        elif (result["winner"] == "p1") == (result["game_id"] <= n):
            wins_a += 1
        else:
            wins_b += 1
    completed = wins_a + wins_b + ties
    lo, hi = wilson_interval(wins_a, completed)
    return {
        "n": n,
        "total": 2 * n,
        "completed": completed,
        "a_wins": wins_a,
        "b_wins": wins_b,
        "ties": ties,
        "errors": errors,
        "a_rate": wins_a / completed if completed else None,
        "ci_low": lo,
        "ci_high": hi,
        "complete": errors == 0,
    }


def run_series(a: Path, b: Path, output: Path, n: int, workers: int, timeout: int):
    """Use a fixed side schedule and retain worker failures alongside outcomes."""
    tasks = [(a, b, output, i + 1, timeout) for i in range(n)]
    tasks += [(b, a, output, n + i + 1, timeout) for i in range(n)]
    if workers == 1:
        return [run_one_match(task) for task in tasks]
    results = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        pending = {pool.submit(run_one_match, task): task[3] for task in tasks}
        for future in as_completed(pending):
            try:
                results.append(future.result())
            except Exception as exc:
                results.append({"game_id": pending[future], "error": f"worker failure: {exc}"})
    return sorted(results, key=lambda row: row["game_id"])


def main():
    parser = argparse.ArgumentParser(description="Run one isolated Terminal match.")
    default = str(REPO_ROOT / "C1GamesStarterKit-master/python-algo")
    parser.add_argument("algo_a", nargs="?", default=default)
    parser.add_argument("algo_b", nargs="?", default=default)
    args = parser.parse_args()
    first, second = resolve_algo(args.algo_a), resolve_algo(args.algo_b)
    output = REPO_ROOT / "replays" / f"match_{time.time_ns()}"
    result = run_one_match((str(first), str(second), str(output), 1, 480))
    output.mkdir(parents=True, exist_ok=True)
    (output / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 1 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())

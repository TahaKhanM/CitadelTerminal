"""Run a plan with a fixed ruleset. Each rollout gets fresh board state."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

CONFIG_PATH = str(Path(__file__).resolve().parents[1] / "data" / "game-configs.json")


@lru_cache(maxsize=4)
def native_simulator(config_path: str):
    """Parse the snapshot once per match, outside the search loop."""
    try:
        from sim_rs import Simulator
    except ImportError:
        return None
    return Simulator(config_path)


def simulate(state: dict, config_path: str = CONFIG_PATH) -> dict:
    native = native_simulator(config_path)
    if native is not None:
        return native.simulate(state)
    return simulate_python(state, config_path)


@lru_cache(maxsize=4)
def _load_config(path):
    from ..sim.config import SimConfig

    return SimConfig.load(Path(path))


def simulate_python(state_dict: dict, config_path: str = CONFIG_PATH) -> dict:
    from ..sim.pysim import simulate_action_phase

    config = _load_config(config_path)
    state = _dict_to_sim_state(state_dict)
    simulate_action_phase(state, config)
    return py_state_to_dict(state)


def py_state_to_dict(state) -> dict[str, Any]:
    """Convert the reference simulator state to the format used by Rust and search."""
    return {
        "turn": int(state.turn),
        "p1": {"hp": float(state.p1.hp), "sp": float(state.p1.sp), "mp": float(state.p1.mp)},
        "p2": {"hp": float(state.p2.hp), "sp": float(state.p2.sp), "mp": float(state.p2.mp)},
        "structures": [
            {
                "xy": list(s.xy),
                "type_idx": int(s.type_idx),
                "upgraded": bool(s.upgraded),
                "hp": float(s.hp),
                "uid": str(s.uid),
                "player": int(s.player),
                "turn_start_removal": s.turn_start_removal,
            }
            for s in state.structures.values()
        ],
        "mobiles": [
            {
                "xy": list(m.xy),
                "type_idx": int(m.type_idx),
                "hp": float(m.hp),
                "shield": float(m.shield),
                "uid": str(m.uid),
                "player": int(m.player),
                "spawn_xy": list(m.spawn_xy),
                "target_edge": int(m.target_edge),
                "steps_taken": int(m.steps_taken),
                "move_buildup": float(m.move_buildup),
                "last_move": int(m.last_move),
                "finished_navigating": bool(m.finished_navigating),
                "reached_target": bool(m.reached_target),
                "breached": bool(m.breached),
            }
            for m in state.mobiles
        ],
    }


def _dict_to_sim_state(data: dict):
    """Preserve unit creation order and float32 precision across the two backends."""
    import numpy as np

    from ..sim.map import edge_tiles
    from ..sim.pathfinder import make_pathfinders
    from ..sim.state import Mobile, PlayerStats, SimState, Structure

    def stats(player):
        return PlayerStats(*(np.float32(player[key]) for key in ("hp", "sp", "mp")))

    structures = {}
    for unit in data["structures"]:
        xy = tuple(unit["xy"])
        structures[xy] = Structure(
            xy=xy,
            type_idx=unit["type_idx"],
            upgraded=unit["upgraded"],
            hp=np.float32(unit["hp"]),
            uid=unit["uid"],
            player=unit["player"],
            turn_start_removal=unit.get("turn_start_removal"),
        )

    mobiles = [
        Mobile(
            xy=tuple(unit["xy"]),
            type_idx=unit["type_idx"],
            hp=np.float32(unit["hp"]),
            shield=np.float32(unit["shield"]),
            uid=unit["uid"],
            player=unit["player"],
            spawn_xy=tuple(unit["spawn_xy"]),
            target_edge=unit["target_edge"],
            steps_taken=unit.get("steps_taken", 0),
            move_buildup=np.float32(unit.get("move_buildup", 0)),
            last_move=unit.get("last_move", 0),
            finished_navigating=unit.get("finished_navigating", False),
            reached_target=unit.get("reached_target", False),
            breached=unit.get("breached", False),
        )
        for unit in data["mobiles"]
    ]
    state = SimState(
        turn=data["turn"],
        structures=structures,
        mobiles=mobiles,
        p1=stats(data["p1"]),
        p2=stats(data["p2"]),
        pending_removal_xys={
            xy for xy, s in structures.items() if s.turn_start_removal is not None
        },
    )
    state.pathfinders = make_pathfinders(
        dimension=28, walls=list(structures), edge_to_perfects={e: edge_tiles(e) for e in range(4)}
    )
    return state

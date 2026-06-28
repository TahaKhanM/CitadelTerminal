"""Translate a deployment frame to the simulator's wire format."""

from ..sim.map import spawn_tile_target_edge
from .constants import MP_RES, SP_RES, unit_indices


def copy_state(s: dict) -> dict:
    """Copy the mutable fields touched by a trial deployment."""
    return {
        "turn": s["turn"],
        "p1": dict(s["p1"]),
        "p2": dict(s["p2"]),
        "structures": [{**ss, "xy": list(ss["xy"])} for ss in s["structures"]],
        "mobiles": [
            {**mm, "xy": list(mm["xy"]), "spawn_xy": list(mm.get("spawn_xy", mm["xy"]))}
            for mm in s["mobiles"]
        ],
    }


def mobile_record(xy, type_idx, hp, uid, player):
    return {
        "xy": list(xy),
        "type_idx": type_idx,
        "hp": float(hp),
        "uid": str(uid),
        "player": player,
        "shield": 0.0,
        "spawn_xy": list(xy),
        "target_edge": spawn_tile_target_edge(xy),
        "steps_taken": 0,
        "move_buildup": 0.0,
        "last_move": 0,
        "finished_navigating": False,
        "reached_target": False,
        "breached": False,
    }


def adapt_game_state(game_state) -> dict:
    """Keep the engine's creation order for targeting ties and removal timing."""

    def balances(index, health):
        return {
            "hp": float(health),
            "sp": float(game_state.get_resource(SP_RES, index)),
            "mp": float(game_state.get_resource(MP_RES, index)),
        }

    indices = unit_indices(game_state.config)
    structures, mobiles = [], []
    units = [unit for cell in game_state.game_map.cells.values() for unit in cell]
    # Synthetic boards may omit IDs. Allocate those after all real units.
    next_id = max((int(u.unit_id) for u in units if u.unit_id is not None), default=0) + 1
    for unit in units:
        uid = unit.unit_id
        if uid is None:
            uid = next_id
            next_id += 1
        xy = (unit.x, unit.y)
        idx = indices[unit.unit_type]
        owner = unit.player_index + 1
        if unit.stationary:
            structures.append(
                {
                    "xy": list(xy),
                    "type_idx": idx,
                    "hp": float(unit.health),
                    "uid": str(uid),
                    "player": owner,
                    "upgraded": unit.upgraded,
                    "turn_start_removal": unit.turn_start_removal,
                }
            )
        else:
            mobiles.append(mobile_record(xy, idx, unit.health, uid, owner))

    return {
        "turn": game_state.turn_number,
        "p1": balances(0, game_state.my_health),
        "p2": balances(1, game_state.enemy_health),
        "structures": sorted(structures, key=lambda u: int(u["uid"])),
        "mobiles": sorted(mobiles, key=lambda u: int(u["uid"])),
    }

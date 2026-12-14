"""Translate the starter game state to the simulator's wire format."""

from .constants import ARENA_DIM, ARENA_HALF_Y, MP_RES, SP_RES, STRUCTURE_IDXS, starting_hp_for_idx

_SHORTHAND_TO_IDX = {
    name: i
    for names in (
        ("FF", "EF", "DF", "PI", "EI", "SI"),
        ("WALL", "SUPPORT", "TURRET", "SCOUT", "DEMOLISHER", "INTERCEPTOR"),
    )
    for i, name in enumerate(names)
}


def _spawn_to_target_edge(x: int, y: int, player: int) -> int:
    """Target the diagonally opposite edge. The engine labels TR, TL, BL, BR as 0–3."""
    if y < ARENA_HALF_Y:
        return 0 if x < ARENA_HALF_Y else 1
    return 3 if x < ARENA_HALF_Y else 2


def adapt_game_state(game_state, *, my_player: int = 1, turn: int | None = None) -> dict:
    """Keep the engine's creation order for targeting ties and removal timing."""
    if my_player not in (1, 2):
        raise ValueError("my_player must be 1 or 2")
    enemy = 3 - my_player

    def balances(index, health):
        return {
            "hp": float(health),
            "sp": float(game_state.get_resource(SP_RES, index)),
            "mp": float(game_state.get_resource(MP_RES, index)),
        }

    structures, mobiles = [], []
    seen = set()
    next_id = 1_000_000
    board = game_state.game_map
    for x in range(ARENA_DIM):
        for y in range(ARENA_DIM):
            if not board.in_arena_bounds([x, y]):
                continue
            for unit in board[x, y]:
                idx = _SHORTHAND_TO_IDX.get(str(unit.unit_type).upper())
                if idx is None:
                    continue
                owner = my_player if unit.player_index == 0 else enemy
                upgraded = bool(getattr(unit, "upgraded", False))
                hp = getattr(unit, "health", None)
                if hp is None:
                    hp = starting_hp_for_idx(game_state.config, idx, upgraded)
                uid = str(getattr(unit, "unit_id", ""))
                if not uid.isdigit() or uid in seen:
                    # Synthetic boards can omit the engine ID.
                    while str(next_id) in seen:
                        next_id += 1
                    uid = str(next_id)
                    next_id += 1
                seen.add(uid)
                record = {
                    "xy": [x, y],
                    "type_idx": idx,
                    "hp": float(hp),
                    "uid": uid,
                    "player": owner,
                }
                if idx in STRUCTURE_IDXS:
                    structures.append(
                        dict(
                            record,
                            upgraded=upgraded,
                            turn_start_removal=getattr(unit, "turn_start_removal", None),
                        )
                    )
                else:
                    mobiles.append(
                        dict(
                            record,
                            shield=0.0,
                            spawn_xy=[x, y],
                            target_edge=_spawn_to_target_edge(x, y, owner),
                            steps_taken=0,
                            move_buildup=0.0,
                            last_move=0,
                            finished_navigating=False,
                            reached_target=False,
                            breached=False,
                        )
                    )

    return {
        "turn": int(game_state.turn_number if turn is None else turn),
        f"p{my_player}": balances(0, game_state.my_health),
        f"p{enemy}": balances(1, game_state.enemy_health),
        "structures": sorted(structures, key=lambda u: int(u["uid"])),
        "mobiles": sorted(mobiles, key=lambda u: int(u["uid"])),
    }

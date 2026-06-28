"""Deterministic positions for comparing the Python and Rust action phases."""

from __future__ import annotations

from itertools import count

import numpy as np

from agent.sim.config import (
    IDX_DEMOLISHER,
    IDX_INTERCEPTOR,
    IDX_SCOUT,
    IDX_SUPPORT,
    IDX_TURRET,
    IDX_WALL,
    MOBILE_TYPES,
    STRUCTURE_TYPES,
    SimConfig,
)
from agent.sim.map import (
    ARENA,
    EDGE_BOTTOM_LEFT,
    EDGE_BOTTOM_RIGHT,
    HALF,
    edge_tiles,
    on_diamond,
    spawn_tile_target_edge,
    tile_owner,
)
from agent.sim.state import Mobile, PlayerStats, SimState, Structure

_BOTTOM = [(x, y) for y in range(HALF) for x in range(ARENA) if on_diamond(x, y)]
_SPAWNS = edge_tiles(EDGE_BOTTOM_LEFT) + edge_tiles(EDGE_BOTTOM_RIGHT)
_CASES = (
    "empty_board",
    "single_mobile",
    "wall_maze",
    "turret_wall_mix",
    "support_heavy",
    "support_upgraded",
    "scout_swarm",
    "demo_column",
    "interceptor_mass",
    "self_destruct_dead_end",
    "edge_corner_spawn",
    "max_budget",
    "refund",
    "lethal_breach",
)


def _opposite(tile):
    return ARENA - 1 - tile[0], ARENA - 1 - tile[1]


def _position(name, rng, config):
    def player():
        return PlayerStats(np.float32(40), np.float32(50), np.float32(20))

    state = SimState(5, {}, [], player(), player())
    # Restart IDs per board so replaying a seed is independent of previous runs.
    ids = count(1)

    def place(tile, kind, upgraded=False):
        spec = config.structure_spec(kind, upgraded)
        unit = Structure(tile, kind, upgraded, spec.hp, str(next(ids)), tile_owner(tile[1]))
        state.structures[tile] = unit
        return unit

    def deploy(tile, kind, amount=1):
        spec = config.mobile_spec(kind)
        for _ in range(amount):
            state.mobiles.append(
                Mobile(
                    tile,
                    kind,
                    spec.hp,
                    np.float32(0),
                    str(next(ids)),
                    tile_owner(tile[1]),
                    tile,
                    spawn_tile_target_edge(tile),
                )
            )

    def pick(options):
        return options[rng.integers(len(options))]

    def scatter(amount, kinds, player=1, upgraded=False):
        candidates = _BOTTOM if player == 1 else list(map(_opposite, _BOTTOM))
        free = [tile for tile in candidates if tile not in state.structures and tile not in spawns]
        for i in rng.choice(len(free), size=amount, replace=False):
            place(free[i], pick(kinds), upgraded)

    start = pick(_SPAWNS)
    reply = _opposite(pick(_SPAWNS))
    spawns = {start, reply}
    if name == "empty_board":
        return state
    if name == "single_mobile":
        deploy(start, pick(MOBILE_TYPES))
    elif name == "wall_maze":
        scatter(rng.integers(5, 30), [IDX_WALL])
        deploy(start, IDX_SCOUT)
    elif name == "turret_wall_mix":
        for player in (1, 2):
            scatter(rng.integers(5, 20), [IDX_TURRET, IDX_WALL], player, bool(rng.integers(2)))
        deploy(start, IDX_SCOUT, 4)
        deploy(reply, IDX_DEMOLISHER, 2)
    elif name in ("support_heavy", "support_upgraded"):
        scatter(rng.integers(5, 20), [IDX_SUPPORT], upgraded=name == "support_upgraded")
        scatter(8, [IDX_TURRET], player=2)
        deploy(start, IDX_SCOUT, rng.integers(1, 5))
    elif name == "scout_swarm":
        deploy(start, IDX_SCOUT, rng.integers(5, 20))
        deploy(_opposite(start), IDX_SCOUT, 5)
    elif name == "demo_column":
        scatter(rng.integers(3, 10), [IDX_WALL, IDX_TURRET], player=2)
        deploy(start, IDX_DEMOLISHER, rng.integers(2, 8))
    elif name == "interceptor_mass":
        deploy(start, IDX_INTERCEPTOR, rng.integers(3, 10))
        deploy(reply, IDX_SCOUT, 4)
    elif name == "self_destruct_dead_end":
        # A solid row cuts off the target edge. Interceptors cannot shoot a gap.
        for x in range(ARENA):
            place((x, HALF), IDX_TURRET if x == ARENA - 1 else IDX_WALL)
        deploy((0, HALF - 1), IDX_INTERCEPTOR, rng.integers(3, 6))
    elif name == "edge_corner_spawn":
        deploy(pick([(13, 0), (14, 0), (0, 13), (27, 13)]), IDX_SCOUT, rng.integers(1, 5))
    elif name == "max_budget":
        state.turn = 20
        for player in (1, 2):
            scatter(50, STRUCTURE_TYPES, player)
        deploy(start, IDX_SCOUT, rng.integers(5, 15))
        deploy(reply, IDX_DEMOLISHER, 3)
    elif name == "refund":
        for i in rng.choice(len(_BOTTOM), size=3, replace=False):
            s = place(_BOTTOM[i], pick(STRUCTURE_TYPES), bool(rng.integers(2)))
            spec = config.structure_spec(s.type_idx, s.upgraded)
            s.hp *= np.float32(rng.uniform(0.2, 1))
            s.turn_start_removal = state.turn - spec.turns_required_to_remove
            state.pending_removal_xys.add(s.xy)
    elif name == "lethal_breach":
        # End early with a mobile still on the board to compare its navigation state.
        state.p2.hp = np.float32(1)
        deploy(start, IDX_SCOUT)
        deploy(start, IDX_INTERCEPTOR)
    return state


def positions(n: int, seed: int):
    config = SimConfig.load()
    for i in range(n):
        name = _CASES[i % len(_CASES)]
        rng = np.random.default_rng((seed, i))
        yield f"{name} #{i}", _position(name, rng, config)

"""Action-phase rules and replay observations for the competition snapshot."""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from .config import (
    IDX_REMOVE,
    IDX_SUPPORT,
    IDX_TURRET,
    IDX_UPGRADE,
    MOBILE_TYPES,
    STRUCTURE_TYPES,
    SimConfig,
)
from .map import ARENA, HALF, edge_tiles, on_diamond, spawn_tile_target_edge, tile_owner
from .pathfinder import _HORIZONTAL, _VERTICAL, make_pathfinders
from .state import ActionResult, Mobile, SimState, Structure, Tile

FP32 = np.float32
_MOVE_THRESHOLD = FP32(0.9999)
_F32_ZERO = FP32(0)
_F32_TEN = FP32(10)
_F32_DEATH_EPS = FP32(0.001)


def _round01(x) -> np.float32:
    """Round in float32 to the nearest tenth, breaking ties toward positive infinity."""
    x32 = FP32(x)
    # Java Math.round breaks ties toward positive infinity. Convert to
    # a Python float only after scaling at the engine's float32 precision.
    return FP32(math.floor(float(x32 * _F32_TEN) + 0.5)) / _F32_TEN


_EDGES = {edge: edge_tiles(edge) for edge in range(4)}
_EDGE_SETS = {edge: frozenset(tiles) for edge, tiles in _EDGES.items()}


def _grouped_events(p1_spawns, p1_upgrades, p2_spawns, p2_upgrades):
    """Without a replay, apply structures for both players before upgrades and mobiles."""
    spawns = ((1, p1_spawns), (2, p2_spawns))
    for player, placements in spawns:
        for loc in placements:
            if int(loc[2]) in STRUCTURE_TYPES:
                yield player, loc
    for player, upgrades in ((1, p1_upgrades), (2, p2_upgrades)):
        for x, y, uid in upgrades:
            yield player, (x, y, IDX_UPGRADE, uid)
    for player, placements in spawns:
        for loc in placements:
            if int(loc[2]) in MOBILE_TYPES:
                yield player, loc


def apply_deploy_actions(
    state: SimState,
    config: SimConfig,
    p1_spawns: Sequence[list] = (),
    p1_upgrades: Sequence[list] = (),
    p2_spawns: Sequence[list] = (),
    p2_upgrades: Sequence[list] = (),
    ordered_events: list | None = None,
    events: list[dict] | None = None,
) -> None:
    """Use the replay's placement order and IDs when available."""
    actions = (
        ordered_events
        if ordered_events is not None
        else _grouped_events(p1_spawns, p1_upgrades, p2_spawns, p2_upgrades)
    )
    for player, loc in actions:
        x, y, type_idx = map(int, loc[:3])
        uid = str(loc[3])
        xy = (x, y)
        placer = state.player_stats(player)
        if type_idx in STRUCTURE_TYPES:
            if not on_diamond(x, y) or tile_owner(y) != player or xy in state.structures:
                continue
            spec = config.structure_spec(type_idx, upgraded=False)
            placer.sp = _round01(placer.sp - spec.cost_sp)
            state.add_structure(Structure(xy, type_idx, False, spec.hp, uid, player))
        elif type_idx == IDX_UPGRADE:
            s = state.structures.get(xy)
            if s is None or s.player != player or s.upgraded:
                continue
            base = config.structure_spec(s.type_idx, upgraded=False)
            upgraded = config.structure_spec(s.type_idx, upgraded=True)
            placer.sp = _round01(placer.sp - upgraded.cost_sp)
            # An upgrade replaces the object in creation order. Only damage carries over.
            hp = min(upgraded.hp, s.hp + (upgraded.hp - base.hp))
            del state.structures[xy]
            state.pending_removal_xys.discard(xy)
            state.structures[xy] = Structure(xy, s.type_idx, True, hp, uid, player)
        elif type_idx in MOBILE_TYPES:
            spec = config.mobile_spec(type_idx)
            placer.mp = _round01(placer.mp - spec.cost_mp)
            state.mobiles.append(
                Mobile(
                    xy, type_idx, spec.hp, _F32_ZERO, uid, player, xy, spawn_tile_target_edge(xy)
                )
            )
        elif type_idx == IDX_REMOVE:
            s = state.structures.get(xy)
            if s is not None and s.player == player and s.turn_start_removal is None:
                s.turn_start_removal = state.turn
                state.pending_removal_xys.add(xy)
        else:
            continue
        if events is not None:
            events.append(
                {"type": "spawn", "xy": xy, "type_idx": type_idx, "uid": uid, "player": player}
            )


def system_move(state: SimState, config: SimConfig, events: list[dict]) -> None:
    """Accumulate fractional speed and move once the balance reaches 0.9999.
    A same-tile step ends navigation. Only the designated edge permits a breach."""
    if state.pathfinders is None:
        state.pathfinders = make_pathfinders(ARENA, list(state.structures), _EDGES)
    step_cache = state._move_step_cache
    for m in state.mobiles:
        if m.hp <= 0 or m.finished_navigating:
            continue
        m.move_buildup += config.mobile_spec(m.type_idx).speed
        if m.move_buildup < _MOVE_THRESHOLD:
            continue
        m.move_buildup -= FP32(1)
        key = (m.target_edge, m.xy, m.last_move)
        if key not in step_cache:
            step_cache[key] = state.pathfinders[m.target_edge].get_step(*m.xy, m.last_move)
        nx, ny = step_cache[key]
        m.last_move = _HORIZONTAL if ny == m.xy[1] else _VERTICAL
        if (nx, ny) == m.xy:
            m.finished_navigating = True
            m.reached_target = m.xy in _EDGE_SETS[m.target_edge]
            continue
        prev = m.xy
        m.xy = (nx, ny)
        m.steps_taken += 1
        events.append({"type": "move", "uid": m.uid, "from": prev, "to": m.xy})


def system_collision(state: SimState) -> None:
    """The competition rules apply no collision damage."""


def system_shield_decay(state: SimState, config: SimConfig) -> None:
    """Both support types have zero shield decay in the competition snapshot."""


def system_shield_give(state: SimState, config: SimConfig, events: list[dict]) -> None:
    """Each support shields a given mobile at most once in an action phase."""
    for s in state.structures.values():
        if s.type_idx != IDX_SUPPORT or s.hp <= 0:
            continue
        spec = config.structure_spec(s.type_idx, s.upgraded)
        if spec.shield_per_unit <= 0:
            continue
        r = spec.shield_range
        y = s.xy[1]
        # The shield bonus is symmetric about the centre line.
        y_factor = FP32(min(y, ARENA - 1 - y))
        shield_amount = spec.shield_per_unit + y_factor * spec.shield_bonus_per_y
        for m in state.mobiles:
            if m.hp <= 0 or m.player != s.player:
                continue
            if m.uid in s.shielded_already:
                continue
            if math.dist(s.xy, m.xy) > r + 1e-9:
                continue
            m.shield += shield_amount
            s.shielded_already.add(m.uid)
            # Positions can change before the event is serialised.
            events.append(
                {
                    "type": "shield",
                    "support_uid": s.uid,
                    "target_uid": m.uid,
                    "amount": shield_amount,
                    "src_xy": s.xy,
                    "tgt_xy": m.xy,
                    "src_type_idx": s.type_idx,
                    "src_player": s.player,
                }
            )


def _death(unit: Mobile | Structure, *, removed: bool = False) -> dict:
    return {
        "type": "death",
        "xy": unit.xy,
        "uid": unit.uid,
        "type_idx": unit.type_idx,
        "player": unit.player,
        "removed": removed,
    }


def system_breach(state: SimState, config: SimConfig, events: list[dict]) -> None:
    """Only a mobile finishing on its assigned edge can score."""
    for m in state.mobiles:
        if m.hp <= 0 or not (m.finished_navigating and m.reached_target):
            continue
        spec = config.mobile_spec(m.type_idx)
        enemy = state.player_stats(state.enemy_player(m.player))
        enemy.hp = FP32(enemy.hp - spec.breach_damage)
        own = state.player_stats(m.player)
        own.sp = _round01(own.sp + spec.metal_for_breach)
        events.append(_death(m))
        events.append(
            {
                "type": "breach",
                "xy": m.xy,
                "dmg": spec.breach_damage,
                "attacker_type": m.type_idx,
                "attacker_uid": m.uid,
                "attacker_player": m.player,
            }
        )
        m.breached = True
        m.hp = m.shield = _F32_ZERO


def _apply_damage(target: Mobile | Structure, damage: np.float32) -> bool:
    """Absorb damage with shields and report the first hit that kills the target."""
    if target.hp <= 0 or damage <= 0:
        return False
    if isinstance(target, Mobile):
        if target.shield >= damage:
            target.shield -= damage
            return False
        damage -= target.shield
        target.shield = _F32_ZERO
    target.hp -= damage
    if target.hp > _F32_DEATH_EPS:
        return False
    target.hp = _F32_ZERO
    return True


def system_self_destruct(state: SimState, config: SimConfig, events: list[dict]) -> None:
    """A stranded unit always dies. It damages its neighbours only after enough steps."""
    for m in state.mobiles:
        if not m.finished_navigating or m.reached_target or m.breached:
            continue
        spec = config.mobile_spec(m.type_idx)
        if m.steps_taken >= spec.self_destruct_steps_required:
            # Java captures collisions before any blast. Overlapping blasts all
            # report damage, even if the first one already killed the victim.
            hits = {}
            for targets, damage in (
                (state.mobiles, spec.self_destruct_damage_walker),
                (state.structures.values(), spec.self_destruct_damage_tower),
            ):
                locations = hits.setdefault(damage, [])
                for target in targets:
                    if (
                        target.player == m.player
                        or math.dist(m.xy, target.xy) > spec.self_destruct_range
                    ):
                        continue
                    locations.append(target.xy)
                    events.append(
                        {
                            "type": "damage",
                            "xy": target.xy,
                            "dmg": damage,
                            "victim_uid": target.uid,
                            "source_uid": m.uid,
                        }
                    )
                    if _apply_damage(target, damage):
                        events.append(_death(target))
            # Equal walker and structure damage share a single replay event.
            for damage, locations in hits.items():
                events.append(
                    {
                        "type": "selfDestruct",
                        "xy": m.xy,
                        "uid": m.uid,
                        "player": m.player,
                        "type_idx": m.type_idx,
                        "target_locations": locations,
                        "damage": damage,
                    }
                )
        events.append(_death(m))
        m.hp = m.shield = _F32_ZERO


def _pick_target(attacker, candidates, range_squared):
    """Prefer the nearest, weakest enemy, then the one closest to our starting
    row, farthest from the centre line and finally the one with the largest ID."""
    ax, ay = attacker.xy
    best = best_key = None
    for target in candidates:
        if target.hp <= 0:
            continue
        x, y = target.xy
        distance = (x - ax) ** 2 + (y - ay) ** 2
        if distance > range_squared:
            continue
        hp = target.hp + target.shield if isinstance(target, Mobile) else target.hp
        depth = y if attacker.player == 1 else ARENA - y
        try:
            uid = int(target.uid)
        except (TypeError, ValueError):
            uid = -1
        key = (distance, hp, depth, -abs(x - (HALF - 0.5)), -uid)
        if best_key is None or key < best_key:
            best, best_key = target, key
    return best


def system_attack(state: SimState, config: SimConfig, events: list[dict]) -> None:
    """Resolve turrets in creation order across both sides, followed by mobiles."""
    # A unit killed this frame retains its shot, including a turret destroyed
    # by a blast. Only a breach disables its attacker before cleanup.
    attackers = []
    structures = {1: [], 2: []}
    mobiles = {1: [], 2: []}
    for s in state.structures.values():
        structures[s.player].append(s)
        if s.type_idx == IDX_TURRET:
            attackers.append((s, config.structure_spec(s.type_idx, s.upgraded)))
    for m in state.mobiles:
        if not m.breached:
            mobiles[m.player].append(m)
            attackers.append((m, config.mobile_spec(m.type_idx)))

    for attacker, spec in attackers:
        enemy = state.enemy_player(attacker.player)
        range_squared = spec.attack_range * spec.attack_range
        # Select again after each hit. A dead unit can fire but cannot be targeted.
        for candidates, damage in (
            (mobiles[enemy], spec.attack_damage_walker),
            (structures[enemy], spec.attack_damage_tower),
        ):
            if damage <= 0:
                continue
            target = _pick_target(attacker, candidates, range_squared)
            if target is None:
                continue
            events.append(
                {
                    "type": "attack",
                    "attacker_uid": attacker.uid,
                    "victim_uid": target.uid,
                    "dmg": damage,
                    "from_xy": attacker.xy,
                    "to_xy": target.xy,
                }
            )
            if _apply_damage(target, damage):
                events.append(_death(target))
            break


def system_remove_own_unit(
    state: SimState, config: SimConfig, events: list[dict], current_turn: int
) -> None:
    """Remove structures whose countdown has expired and credit a refund
    proportional to remaining health and the total build cost."""
    if not state.pending_removal_xys:
        return
    # Refund in creation order because each credit rounds the balance to tenths.
    pending = [s for s in state.structures.values() if s.turn_start_removal is not None]
    for s in pending:
        spec = config.structure_spec(s.type_idx, s.upgraded)
        if s.hp <= 0 or s.turn_start_removal + spec.turns_required_to_remove > current_turn:
            continue
        base = config.structure_spec(s.type_idx, upgraded=False)
        total_cost = base.cost_sp + (spec.cost_sp if s.upgraded else _F32_ZERO)
        hp_pct = s.hp / spec.hp if spec.hp > _F32_ZERO else _F32_ZERO
        refund = total_cost * hp_pct * spec.refund_pct
        placer = state.player_stats(s.player)
        placer.sp = _round01(placer.sp + refund)
        events.append(_death(s, removed=True))
        state.remove_structure(s)


def clear_destroyed(state: SimState, events: list[dict] | None = None) -> None:
    """Remove casualties after the last shot and reopen their tiles."""
    dead = [s for s in state.structures.values() if s.hp <= 0]
    for s in dead:
        state.remove_structure(s)
    state.mobiles = [m for m in state.mobiles if m.hp > 0]


def _frames(state, config, max_frames, seed_events=()):
    """Both entry points advance and stop at exactly the same frame boundaries."""
    for frame in range(max_frames):
        events = list(seed_events) if frame == 0 and seed_events else []
        system_move(state, config, events)
        system_collision(state)
        system_shield_decay(state, config)
        system_shield_give(state, config, events)
        system_breach(state, config, events)
        system_self_destruct(state, config, events)
        system_attack(state, config, events)
        clear_destroyed(state)
        system_remove_own_unit(state, config, events, state.turn)
        yield events
        if state.p1.hp <= 0 or state.p2.hp <= 0 or not state.mobiles:
            break


def simulate_action_phase(
    state: SimState,
    config: SimConfig,
    max_frames: int = 200,
) -> ActionResult:
    """Run complete frames until a player dies, no mobiles remain or the cap is reached."""
    p1_start_hp = state.p1.hp
    p2_start_hp = state.p2.hp

    frame_events: list[dict] = []
    f = 0
    for f, events in enumerate(_frames(state, config, max_frames), start=1):
        frame_events.extend(events)

    p1_dmg = max(0.0, p2_start_hp - state.p2.hp)
    p2_dmg = max(0.0, p1_start_hp - state.p1.hp)

    return ActionResult(
        final_state=state,
        p1_damage_dealt=p1_dmg,
        p2_damage_dealt=p2_dmg,
        structure_damage_by_player={1: 0.0, 2: 0.0},
        frame_events=frame_events,
        frame_count=f,
    )


_EVENT_BUCKETS = (
    "attack",
    "breach",
    "damage",
    "death",
    "melee",
    "move",
    "selfDestruct",
    "shield",
    "spawn",
)


def _view_xy(xy: Tile, perspective: int) -> list[int]:
    if perspective == 1:
        return list(xy)
    return [ARENA - 1 - xy[0], ARENA - 1 - xy[1]]


def _translate_events_to_buckets(
    flat_events: list[dict],
    state: SimState,
    perspective: int = 1,
    dead_lookup: dict[str, tuple[int, int]] | None = None,
) -> dict[str, list]:
    """Group events in replay order. Player one is always the viewer."""
    buckets = {name: [] for name in _EVENT_BUCKETS}
    if not flat_events:
        return buckets

    def xy(tile):
        return _view_xy(tile, perspective)

    def pid(player):
        return 1 if player == perspective else 2

    # Surviving units and this frame's deaths both appear in attack and move events.
    units = dict(dead_lookup or {})
    for unit in state.structures.values():
        units[unit.uid] = (unit.type_idx, unit.player)
    for unit in state.mobiles:
        units[unit.uid] = (unit.type_idx, unit.player)
    for event in flat_events:
        if event["type"] == "death":
            units[event["uid"]] = (event["type_idx"], event["player"])

    for e in flat_events:
        kind = e["type"]
        if kind == "move":
            unit_type, player = units[e["uid"]]
            buckets[kind].append(
                [xy(e["from"]), xy(e["to"]), xy((0, 0)), unit_type, e["uid"], pid(player)]
            )
        elif kind in ("attack", "damage"):
            victim = e["victim_uid"]
            damage = float(e["dmg"])
            if kind == "attack":
                attacker = e["attacker_uid"]
                unit_type, player = units[attacker]
                hit = xy(e["to_xy"])
                buckets["attack"].append(
                    [xy(e["from_xy"]), hit, damage, unit_type, attacker, victim, pid(player)]
                )
            else:
                hit = xy(e["xy"])
            unit_type, player = units[victim]
            buckets["damage"].append([hit, damage, unit_type, victim, pid(player)])
        elif kind in ("death", "spawn"):
            entry = [xy(e["xy"]), e["type_idx"], e["uid"], pid(e["player"])]
            if kind == "death":
                entry.append(e["removed"])
            buckets[kind].append(entry)
        elif kind == "breach":
            buckets[kind].append(
                [
                    xy(e["xy"]),
                    float(e["dmg"]),
                    e["attacker_type"],
                    e["attacker_uid"],
                    pid(e["attacker_player"]),
                ]
            )
        elif kind == "selfDestruct":
            buckets[kind].append(
                [
                    xy(e["xy"]),
                    [xy(loc) for loc in e["target_locations"]],
                    float(e["damage"]),
                    e["type_idx"],
                    e["uid"],
                    pid(e["player"]),
                ]
            )
        elif kind == "shield":
            buckets[kind].append(
                [
                    xy(e["src_xy"]),
                    xy(e["tgt_xy"]),
                    float(e["amount"]),
                    e["src_type_idx"],
                    e["support_uid"],
                    e["target_uid"],
                    pid(e["src_player"]),
                ]
            )
    return buckets


def _snapshot_units(
    state: SimState, config: SimConfig | None = None, perspective: int = 1
) -> tuple[list, list]:
    """Encode live units, upgrade markers and pending removals in replay order."""
    own, enemy = ([[] for _ in range(8)] for _ in range(2))
    for s in state.structures.values():
        if s.hp <= 0:
            continue
        x, y = _view_xy(s.xy, perspective)
        bucket = own if s.player == perspective else enemy
        bucket[s.type_idx].append([x, y, float(s.hp), s.uid])
        if s.turn_start_removal is not None:
            remaining = 0
            if config is not None:
                spec = config.structure_spec(s.type_idx, s.upgraded)
                remaining = s.turn_start_removal + spec.turns_required_to_remove - state.turn
            bucket[IDX_REMOVE].append([x, y, float(remaining), s.uid])
        if s.upgraded:
            bucket[IDX_UPGRADE].append([x, y, 0.0, s.uid])
    for m in state.mobiles:
        if m.hp > 0:
            x, y = _view_xy(m.xy, perspective)
            bucket = own if m.player == perspective else enemy
            bucket[m.type_idx].append([x, y, float(m.hp + m.shield), m.uid])
    return own, enemy


def build_frame_observation(
    state: SimState,
    flat_events: list[dict],
    frame_idx: int,
    turn: int,
    total_frame_number: int,
    perspective: int = 1,
    dead_lookup: dict[str, tuple[int, int]] | None = None,
    config: SimConfig | None = None,
) -> dict:
    """Build one replay-compatible action frame after cleanup."""
    p1u, p2u = _snapshot_units(state, config=config, perspective=perspective)
    ev = _translate_events_to_buckets(flat_events, state, perspective, dead_lookup)
    p1, p2 = (state.p1, state.p2) if perspective == 1 else (state.p2, state.p1)
    return {
        "turnInfo": [1, turn, frame_idx, total_frame_number],
        "p1Stats": [float(p1.hp), float(p1.sp), float(p1.mp)],
        "p2Stats": [float(p2.hp), float(p2.sp), float(p2.mp)],
        "p1Units": p1u,
        "p2Units": p2u,
        "events": ev,
    }


def simulate_action_phase_iter(
    state: SimState,
    config: SimConfig,
    max_frames: int = 200,
    perspective: int = 1,
    total_frame_start: int = 0,
    seed_events: list[dict] | None = None,
):
    """Yield one observation per frame, including the final frame of an empty turn.
    Deployment events are included only in the first observation."""
    for frame, events in enumerate(_frames(state, config, max_frames, seed_events)):
        yield build_frame_observation(
            state,
            events,
            frame_idx=frame,
            turn=state.turn,
            total_frame_number=total_frame_start + frame,
            perspective=perspective,
            config=config,
        )

"""Python reference for the action phase.
Both entry points use the same movement, shielding, damage and removal rules.
The iterator also emits the state and events after each frame."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple  # noqa: F401

import numpy as np

from .config import (
    IDX_DEMOLISHER,
    IDX_INTERCEPTOR,
    IDX_SCOUT,
    IDX_SUPPORT,
    IDX_TURRET,
    IDX_WALL,
    MOBILE_TYPES,
    STRUCTURE_TYPES,
    MobileSpec,
    SimConfig,
    StructureSpec,
)
from .map import (
    ARENA,
    EDGE_BOTTOM_LEFT,
    EDGE_BOTTOM_RIGHT,
    EDGE_TOP_LEFT,
    EDGE_TOP_RIGHT,
    HALF,
    edge_tiles,
    euclidean,
    on_diamond,
    spawn_tile_target_edge,
)
from .pathfinder import PathFinder, make_pathfinders, _HORIZONTAL, _VERTICAL, _SPAWNED
from .state import (
    ActionResult,
    Mobile,
    PlayerStats,
    SimState,
    Structure,
)

_MOVE_THRESHOLD = 0.9999  # engine's accumulator threshold

# Keep the constants at the same precision as the engine’s resource and health values.
FP32 = np.float32
_F32_ZERO = FP32(0.0)
_F32_TEN = FP32(10.0)
_F32_ONE_TENTH = FP32(0.1)
_F32_13_5 = FP32(13.5)
_F32_DEATH_EPS = FP32(0.001)  # HealthComponent.java:75/83 "<= 0.001f" gate


def _round01(x) -> np.float32:
    """Round in float32 to the nearest tenth, breaking ties toward positive infinity."""
    x32 = FP32(x)
    # Java Math.round breaks ties toward positive infinity. Convert to
    # a Python float only after scaling at the engine's float32 precision.
    return FP32(math.floor(float(x32 * _F32_TEN) + 0.5)) / _F32_TEN


def _is_structure(type_idx: int) -> bool:
    return type_idx in STRUCTURE_TYPES


def _edge_set(edge: int) -> frozenset:
    return frozenset(edge_tiles(edge))


# precompute edge sets once — used in hot path
_EDGE_SET_CACHE = {e: _edge_set(e) for e in (EDGE_TOP_RIGHT, EDGE_TOP_LEFT, EDGE_BOTTOM_LEFT, EDGE_BOTTOM_RIGHT)}
_EDGE_LISTS_CACHE = {e: edge_tiles(e) for e in (EDGE_TOP_RIGHT, EDGE_TOP_LEFT, EDGE_BOTTOM_LEFT, EDGE_BOTTOM_RIGHT)}


def _distance(a: Tuple[int, int], b: Tuple[int, int]) -> float:
    dx = a[0] - b[0]; dy = a[1] - b[1]
    return math.sqrt(dx * dx + dy * dy)


def _target_edges_mobile(player: int) -> Tuple[int, int]:
    if player == 1:
        return (EDGE_TOP_LEFT, EDGE_TOP_RIGHT)
    return (EDGE_BOTTOM_LEFT, EDGE_BOTTOM_RIGHT)


def _blocked_set(state: SimState) -> Set[Tuple[int, int]]:
    return set(state.structures.keys())


def _ensure_pathfinders(state: SimState) -> None:
    """Initialize 4 per-edge PathFinder instances from current structures."""
    if state.pathfinders is not None:
        return
    walls = [s.xy for s in state.structures.values()]
    state.pathfinders = make_pathfinders(
        dimension=ARENA,
        walls=walls,
        edge_to_perfects=_EDGE_LISTS_CACHE,
    )


# ----------------------------------------------------------------- deploy

def apply_deploy_actions(state: SimState, config: SimConfig,
                         p1_spawns: List[list], p1_upgrades: List[list],
                         p2_spawns: List[list], p2_upgrades: List[list],
                         ordered_events: Optional[List] = None,
                         events: Optional[List[dict]] = None) -> None:
    """Apply deploy events in engine order, preserving IDs for replay comparisons.
    The ordered stream preserves interleaved upgrades and placements. Without
    it, grouped actions are applied by type. Optional events seed frame zero."""
    if ordered_events is not None:
        # Single-pass: handle every event in its engine-issued position.
        for player, loc in ordered_events:
            x, y, tidx = int(loc[0]), int(loc[1]), int(loc[2])
            uid = str(loc[3])
            xy = (x, y)
            placer = state.p1 if player == 1 else state.p2
            if tidx in STRUCTURE_TYPES:
                if not on_diamond(x, y):
                    continue
                owner = 1 if y < HALF else 2
                if owner != player:
                    continue
                if xy in state.structures:
                    continue
                spec = config.structure_spec(tidx, upgraded=False)
                # Deduct SP cost. Engine: SpawnUnitsSystem.attemptSpawn:146
                # → PlayerStats.playerUseResources(metalCost, foodCost)
                # subtracts the BASE unit-config cost from metal (SP).
                # Round to 0.1 to mirror engine's PlayerStats.roundDecimals.
                placer.sp = _round01(placer.sp - spec.cost_sp)
                state.structures[xy] = Structure(
                    xy=xy, type_idx=tidx, upgraded=False,
                    hp=spec.hp, uid=uid, player=player,
                )
                if state.pathfinders is not None:
                    for pf in state.pathfinders.values():
                        pf.put(x, y)
                if events is not None:
                    # Engine: SpawnUnitsSystem.java:158 emits GlobalSpawn
                    # for structure/mobile placements (tidx 0..5).
                    events.append({
                        "type": "spawn", "xy": xy, "type_idx": tidx,
                        "uid": uid, "player": player,
                    })
            elif tidx == 7:  # UPGRADE
                s = state.structures.get(xy)
                if s is None or s.player != player or s.upgraded:
                    continue
                base_spec = config.structure_spec(s.type_idx, upgraded=False)
                upg_spec = config.structure_spec(s.type_idx, upgraded=True)
                # Upgrade costs inherit any omitted fields from the base unit.
                placer.sp = _round01(placer.sp - upg_spec.cost_sp)
                s.upgraded = True
                s.hp = min(upg_spec.hp, s.hp + (upg_spec.hp - base_spec.hp))
                s.uid = uid  # new uid assigned by engine on upgrade
                # Upgrades create a new object. Its predecessor’s removal order expires.
                if s.turn_start_removal is not None:
                    state.pending_removal_xys.discard(xy)
                s.turn_start_removal = None
                # Re-insert at end of dict to match gameObjects order
                # (engine destroys old Gameobject, appends new one to
                # game.gameObjects — see Gameobject.java:57-60 with
                # autoAdd=true from SpawnUnitsSystem.java:147).
                del state.structures[xy]
                state.structures[xy] = s
                if events is not None:
                    # Engine: SpawnUnitsSystem.java:160 emits GlobalSpawn
                    # with type_id=7 for upgrades, carrying the new uid.
                    events.append({
                        "type": "spawn", "xy": xy, "type_idx": 7,
                        "uid": uid, "player": player,
                    })
            elif tidx in MOBILE_TYPES:
                mspec = config.mobile_spec(tidx)
                # Deduct MP cost. Engine: the same playerUseResources call
                # deducts the mobile UnitConfig's foodCost from food (MP).
                placer.mp = _round01(placer.mp - mspec.cost_mp)
                target_edge = spawn_tile_target_edge(xy)
                state.mobiles.append(Mobile(
                    xy=xy, type_idx=tidx,
                    hp=mspec.hp, shield=_F32_ZERO,
                    uid=uid, player=player,
                    spawn_xy=xy, target_edge=target_edge,
                ))
                if events is not None:
                    # Engine: SpawnUnitsSystem.java:158 emits GlobalSpawn
                    # for mobile placements (same code path as structures).
                    events.append({
                        "type": "spawn", "xy": xy, "type_idx": tidx,
                        "uid": uid, "player": player,
                    })
            elif tidx == 6:  # REMOVE
                # A repeated removal request leaves the original countdown in place.
                s = state.structures.get(xy)
                if (s is not None
                        and s.player == player
                        and s.turn_start_removal is None):
                    s.turn_start_removal = state.turn
                    state.pending_removal_xys.add(xy)
                if events is not None:
                    events.append({
                        "type": "spawn", "xy": xy, "type_idx": 6,
                        "uid": uid, "player": player,
                    })
        return

    # Fallback: no ordered_events. Structure, upgrade, mobile — each in its
    # own pass. Used only by callers that lack per-event ordering.
    for player, spawns in ((1, p1_spawns), (2, p2_spawns)):
        placer = state.p1 if player == 1 else state.p2
        for loc in spawns:
            x, y, tidx = int(loc[0]), int(loc[1]), int(loc[2])
            if tidx not in STRUCTURE_TYPES:
                continue
            if not on_diamond(x, y):
                continue
            owner = 1 if y < HALF else 2
            if owner != player:
                continue
            xy = (x, y)
            if xy in state.structures:
                continue
            uid = str(loc[3])
            spec = config.structure_spec(tidx, upgraded=False)
            placer.sp = _round01(placer.sp - spec.cost_sp)
            state.structures[xy] = Structure(
                xy=xy, type_idx=tidx, upgraded=False,
                hp=spec.hp, uid=uid, player=player,
            )
            if state.pathfinders is not None:
                for pf in state.pathfinders.values():
                    pf.put(x, y)

    for player, ups in ((1, p1_upgrades), (2, p2_upgrades)):
        placer = state.p1 if player == 1 else state.p2
        for loc in ups:
            x, y = int(loc[0]), int(loc[1])
            xy = (x, y)
            s = state.structures.get(xy)
            if s is None or s.player != player or s.upgraded:
                continue
            base_spec = config.structure_spec(s.type_idx, upgraded=False)
            upg_spec = config.structure_spec(s.type_idx, upgraded=True)
            placer.sp = _round01(placer.sp - upg_spec.cost_sp)
            s.upgraded = True
            s.hp = min(upg_spec.hp, s.hp + (upg_spec.hp - base_spec.hp))
            s.uid = str(loc[2])
            del state.structures[xy]
            state.structures[xy] = s

    for player, spawns in ((1, p1_spawns), (2, p2_spawns)):
        placer = state.p1 if player == 1 else state.p2
        for loc in spawns:
            x, y, tidx = int(loc[0]), int(loc[1]), int(loc[2])
            if tidx not in MOBILE_TYPES:
                continue
            uid = str(loc[3])
            mspec = config.mobile_spec(tidx)
            placer.mp = _round01(placer.mp - mspec.cost_mp)
            target_edge = spawn_tile_target_edge((x, y))
            state.mobiles.append(Mobile(
                xy=(x, y), type_idx=tidx,
                hp=mspec.hp, shield=_F32_ZERO,
                uid=uid, player=player,
                spawn_xy=(x, y), target_edge=target_edge,
            ))


# -------------------------------------------------------- per-frame systems

def system_move(state: SimState, config: SimConfig, events: List[dict]) -> None:
    """Accumulate fractional speed and move once the balance reaches 0.9999.
    A same-tile step ends navigation. Only the designated edge permits a breach."""
    _ensure_pathfinders(state)
    pathfinders = state.pathfinders
    assert pathfinders is not None  # _ensure_pathfinders populates
    # Perf: direct-index lookup replaces mobile_spec(type_idx) branch
    # tower in the hot path. _mobile_specs is populated at SimConfig
    # construction; None for non-mobile type_idx (never hit here since
    # state.mobiles only contains IDX_SCOUT/DEMOLISHER/INTERCEPTOR).
    mobile_specs = config._mobile_specs
    # A step depends on the target edge, tile and last direction. Changing
    # the blocked tiles invalidates the cached paths.
    step_cache = state._move_step_cache
    cache_gen = state._structure_gen
    if step_cache is None or step_cache.get("_gen") != cache_gen:
        step_cache = {"_gen": cache_gen}
        state._move_step_cache = step_cache
    for m in state.mobiles:
        if m.hp <= 0 or m.finished_navigating:
            continue
        spec = mobile_specs[m.type_idx]
        m.move_buildup += spec.speed
        if m.move_buildup < _MOVE_THRESHOLD:
            continue
        m.move_buildup -= 1.0
        pf: PathFinder = pathfinders[m.target_edge]
        step_key = (m.target_edge, m.xy, m.last_move)
        cached = step_cache.get(step_key)
        if cached is None:
            nx, ny = pf.get_step(m.xy[0], m.xy[1], m.last_move)
            step_cache[step_key] = (nx, ny)
        else:
            nx, ny = cached
        # lastMove: horizontal=1 if y unchanged, else vertical=2
        m.last_move = _HORIZONTAL if ny == m.xy[1] else _VERTICAL
        dx = nx - m.xy[0]
        dy = ny - m.xy[1]
        if dx == 0 and dy == 0:
            m.finished_navigating = True
            # reached_target iff current position is in the SPECIFIC
            # nav-targets list for this mobile's assigned edge (matches
            # NavigateToEdgeSystem.java:50-54 — only the unit's own
            # `navigationTargetLocations`, not the union of p's two edges).
            m.reached_target = m.xy in _EDGE_SET_CACHE[m.target_edge]
            continue
        prev = m.xy
        m.xy = (nx, ny)
        m.steps_taken += 1
        events.append({"type": "move", "uid": m.uid, "from": prev, "to": m.xy})


def system_collision(state: SimState) -> None:
    """Collision bookkeeping has no direct damage effect in the competition rules."""
    pass


def system_shield_decay(state: SimState, config: SimConfig) -> None:
    """ShieldSystem.processShieldDecay. Citadel config has shieldDecay=0 —
    no-op. Hook preserved for future rule changes."""
    # Engine iterates all HealthComponents and applies shieldDecayPerFrame
    # to each shield layer. Our model collapses shields into a single float
    # so decay would just subtract from m.shield. For now shield_decay is 0.
    pass


def system_shield_give(state: SimState, config: SimConfig, events: List[dict]) -> None:
    """Each support shields a given mobile at most once in an action phase."""
    support_base, support_upg = config._struct_specs[IDX_SUPPORT]
    for s in state.structures.values():
        if s.type_idx != IDX_SUPPORT or s.hp <= 0:
            continue
        spec = support_upg if s.upgraded else support_base
        if spec.shield_per_unit <= 0:
            continue
        r = spec.shield_range
        y = s.xy[1]
        # The shield bonus is symmetric about the centre line.
        y_factor = FP32(_F32_13_5 - FP32(abs(13.5 - y)))
        shield_amount = spec.shield_per_unit + y_factor * spec.shield_bonus_per_y
        for m in state.mobiles:
            if m.hp <= 0 or m.player != s.player:
                continue
            if m.uid in s.shielded_already:
                continue
            if _distance(s.xy, m.xy) > r + 1e-9:
                continue
            m.shield = m.shield + shield_amount  # both FP32, stays FP32
            s.shielded_already.add(m.uid)
            # Positions can change before the event is serialised.
            events.append({"type": "shield", "support_uid": s.uid,
                           "target_uid": m.uid, "amount": shield_amount,
                           "src_xy": s.xy, "tgt_xy": m.xy,
                           "src_type_idx": s.type_idx, "src_player": s.player})


def system_breach(state: SimState, config: SimConfig, events: List[dict]) -> None:
    """Apply player damage and award metal to units that reached their assigned edge."""
    mobile_specs = config._mobile_specs
    for m in state.mobiles:
        if m.hp <= 0:
            continue
        if not (m.finished_navigating and m.reached_target):
            continue
        spec = mobile_specs[m.type_idx]
        enemy = state.player_stats(state.enemy_player(m.player))
        # Engine: PlayerStats.dealDamage subtracts damage from totalHP
        # (Java float). SimCore keeps the same float32 precision.
        enemy.hp = FP32(enemy.hp - spec.breach_damage)
        own = state.player_stats(m.player)
        # Engine: PlayerStats.addToMetal(metalForBreach) applies
        # roundDecimals after the add, so SP stays snapped to 0.1.
        own.sp = _round01(own.sp + spec.metal_for_breach)
        events.append({"type": "death", "xy": m.xy, "uid": m.uid,
                       "type_idx": m.type_idx, "player": m.player,
                       "removed": False})
        events.append({"type": "breach", "xy": m.xy, "dmg": spec.breach_damage,
                       "attacker_type": m.type_idx, "attacker_uid": m.uid,
                       "attacker_player": m.player})
        # Engine disables the breacher (BreachSystem.java:28) — this flag
        # is what system_attack's snapshot filter uses to exclude
        # breachers (they have hp=0 like SDers + attack-killed mobiles
        # but should NOT fire, unlike the other two).
        m.breached = True
        m.hp = _F32_ZERO  # destroyed on same frame; clear_destroyed pops before yield


def _apply_damage(target_hp, target_shield, dmg) -> Tuple[np.float32, np.float32, bool]:
    """Absorb damage with shields first. Emit a death only on the first crossing
    of the engine’s 0.001 health threshold."""
    # Hot path: assume np.float32 inputs from sim state / config.
    if dmg <= _F32_ZERO:
        return target_hp, target_shield, False
    old_hp = target_hp
    if target_shield >= dmg:
        return target_hp, target_shield - dmg, False
    new_hp = target_hp - (dmg - target_shield)
    died = bool(new_hp <= _F32_DEATH_EPS and old_hp > _F32_ZERO)
    return new_hp, _F32_ZERO, died


def system_self_destruct(state: SimState, config: SimConfig, events: List[dict]) -> None:
    """Resolve stopped units outside their target edge. Area damage requires
    the minimum step count. Units stopped earlier disappear without a blast."""
    # Self-destruction is decided by navigation state, even for units hit this frame.
    mobile_specs = config._mobile_specs
    for m in state.mobiles:
        if not (m.finished_navigating and not m.reached_target):
            continue
        if m.breached:
            # Breachers have reachedTarget=True so they already failed the
            # gate above, but defensive check in case of future
            # refactoring: breachers were disabled by BreachSystem
            # (engine: BreachSystem.java:28) and don't SD.
            continue
        spec = mobile_specs[m.type_idx]
        if m.steps_taken >= spec.self_destruct_steps_required:
            r = spec.self_destruct_range
            dmg_walker = spec.self_destruct_damage_walker
            dmg_tower = spec.self_destruct_damage_tower
            # Track victim locations per category for the GlobalSelfDestruct
            # payload. Engine's SelfDestructSystem.java:36-40 appends to
            # attackedLocationsWalkers / attackedLocationsTowers during the
            # hit loop.
            walker_locs: List[Tuple[int, int]] = []
            tower_locs: List[Tuple[int, int]] = []
            for other in state.mobiles:
                if other is m or other.hp <= 0 or other.player == m.player:
                    continue
                if _distance(m.xy, other.xy) > r + 1e-9:
                    continue
                new_hp, new_sh, died = _apply_damage(other.hp, other.shield, dmg_walker)
                other.hp, other.shield = new_hp, new_sh
                walker_locs.append(other.xy)
                events.append({"type": "damage", "xy": other.xy, "dmg": dmg_walker,
                               "victim_uid": other.uid, "source_uid": m.uid})
                if died:
                    events.append({"type": "death", "xy": other.xy, "uid": other.uid,
                                   "type_idx": other.type_idx, "player": other.player,
                                   "removed": False})
            for s in list(state.structures.values()):
                if s.hp <= 0 or s.player == m.player:
                    continue
                if _distance(m.xy, s.xy) > r + 1e-9:
                    continue
                # Structures have no shield. Use _F32_ZERO not bare 0.0 to
                # prevent _apply_damage upcasting on a Python-float literal.
                new_hp, _sh, died = _apply_damage(s.hp, _F32_ZERO, dmg_tower)
                s.hp = new_hp
                tower_locs.append(s.xy)
                events.append({"type": "damage", "xy": s.xy, "dmg": dmg_tower,
                               "victim_uid": s.uid, "source_uid": m.uid})
                if died:
                    events.append({"type": "death", "xy": s.xy, "uid": s.uid,
                                   "type_idx": s.type_idx, "player": s.player,
                                   "removed": False})
            # The engine combines both victim lists when damage amounts agree.
            if dmg_walker == dmg_tower:
                events.append({
                    "type": "selfDestruct", "xy": m.xy, "uid": m.uid,
                    "player": m.player, "type_idx": m.type_idx,
                    "target_locations": list(walker_locs) + list(tower_locs),
                    "damage": dmg_walker,
                })
            else:
                events.append({
                    "type": "selfDestruct", "xy": m.xy, "uid": m.uid,
                    "player": m.player, "type_idx": m.type_idx,
                    "target_locations": list(walker_locs),
                    "damage": dmg_walker,
                })
                events.append({
                    "type": "selfDestruct", "xy": m.xy, "uid": m.uid,
                    "player": m.player, "type_idx": m.type_idx,
                    "target_locations": list(tower_locs),
                    "damage": dmg_tower,
                })
        # SDer is always destroyed, even if steps_taken < minimumSteps
        # (engine: SelfDestructSystem.java:58-60).
        events.append({"type": "death", "xy": m.xy, "uid": m.uid,
                       "type_idx": m.type_idx, "player": m.player,
                       "removed": False})
        m.hp = _F32_ZERO


def _pick_target_walker(attacker_xy: Tuple[int, int], attacker_player: int,
                        candidates: list):
    """Break distance ties by health plus shield, proximity to the attacker’s
    starting edge, distance from the centre line and finally numeric ID."""
    if not candidates:
        return None
    start_pos = 0.0 if attacker_player == 1 else 28.0
    ax = attacker_xy[0]
    ay = attacker_xy[1]
    closest_distance = 1.0e10
    closest_health = 1.0e10
    distance_to_player_start = 1.0e10
    distance_to_center = 0.0
    target_gid_int = -1
    has_winner = False
    best = None
    for cand in candidates:
        hp = cand.hp
        if hp <= 0.0:
            continue
        cxy = cand.xy
        dx = cxy[0] - ax
        dy = cxy[1] - ay
        new_dist = (dx * dx + dy * dy) ** 0.5
        closer = new_dist < closest_distance
        equal_distance = new_dist == closest_distance
        new_hp = hp + cand.shield
        less_hp = new_hp < closest_health
        equal_hp = new_hp == closest_health
        new_dist_start = abs(cxy[1] - start_pos)
        closer_to_start = new_dist_start < distance_to_player_start
        equal_to_start = new_dist_start == distance_to_player_start
        new_dist_center = abs(cxy[0] - 13.5)
        farther_from_center = new_dist_center > distance_to_center
        equal_from_center = new_dist_center == distance_to_center
        first_cond = (closer
                      or (equal_distance and less_hp)
                      or (equal_distance and equal_hp and closer_to_start)
                      or (equal_distance and equal_hp and equal_to_start and farther_from_center))
        if first_cond:
            best = cand
            closest_distance = new_dist
            closest_health = new_hp
            distance_to_player_start = new_dist_start
            distance_to_center = new_dist_center
            try:
                target_gid_int = int(cand.uid)
            except (TypeError, ValueError):
                target_gid_int = -1
            has_winner = True
            continue
        # Tiebreaker on gameObjectID requires all priors equal.
        if not (equal_distance and equal_hp and equal_to_start and equal_from_center):
            continue
        if not has_winner:
            # No previous winner — take this candidate.
            best = cand
            closest_distance = new_dist
            closest_health = new_hp
            distance_to_player_start = new_dist_start
            distance_to_center = new_dist_center
            try:
                target_gid_int = int(cand.uid)
            except (TypeError, ValueError):
                target_gid_int = -1
            has_winner = True
            continue
        try:
            cand_gid_int = int(cand.uid)
        except (TypeError, ValueError):
            cand_gid_int = -1
        if cand_gid_int > target_gid_int:
            best = cand
            closest_distance = new_dist
            closest_health = new_hp
            distance_to_player_start = new_dist_start
            distance_to_center = new_dist_center
            target_gid_int = cand_gid_int
    return best


def _pick_target_tower(attacker_xy: Tuple[int, int], attacker_player: int,
                       candidates: list):
    """Structure-specialized port of TargetAndAttackSystem.pickUnit.

    Structures have no shield; new_hp = hp. Saves a `getattr` probe per
    candidate relative to the unified picker."""
    if not candidates:
        return None
    start_pos = 0.0 if attacker_player == 1 else 28.0
    ax = attacker_xy[0]
    ay = attacker_xy[1]
    closest_distance = 1.0e10
    closest_health = 1.0e10
    distance_to_player_start = 1.0e10
    distance_to_center = 0.0
    target_gid_int = -1
    has_winner = False
    best = None
    for cand in candidates:
        hp = cand.hp
        if hp <= 0.0:
            continue
        cxy = cand.xy
        dx = cxy[0] - ax
        dy = cxy[1] - ay
        new_dist = (dx * dx + dy * dy) ** 0.5
        closer = new_dist < closest_distance
        equal_distance = new_dist == closest_distance
        new_hp = hp  # structures have no shield
        less_hp = new_hp < closest_health
        equal_hp = new_hp == closest_health
        new_dist_start = abs(cxy[1] - start_pos)
        closer_to_start = new_dist_start < distance_to_player_start
        equal_to_start = new_dist_start == distance_to_player_start
        new_dist_center = abs(cxy[0] - 13.5)
        farther_from_center = new_dist_center > distance_to_center
        equal_from_center = new_dist_center == distance_to_center
        first_cond = (closer
                      or (equal_distance and less_hp)
                      or (equal_distance and equal_hp and closer_to_start)
                      or (equal_distance and equal_hp and equal_to_start and farther_from_center))
        if first_cond:
            best = cand
            closest_distance = new_dist
            closest_health = new_hp
            distance_to_player_start = new_dist_start
            distance_to_center = new_dist_center
            try:
                target_gid_int = int(cand.uid)
            except (TypeError, ValueError):
                target_gid_int = -1
            has_winner = True
            continue
        if not (equal_distance and equal_hp and equal_to_start and equal_from_center):
            continue
        if not has_winner:
            best = cand
            closest_distance = new_dist
            closest_health = new_hp
            distance_to_player_start = new_dist_start
            distance_to_center = new_dist_center
            try:
                target_gid_int = int(cand.uid)
            except (TypeError, ValueError):
                target_gid_int = -1
            has_winner = True
            continue
        try:
            cand_gid_int = int(cand.uid)
        except (TypeError, ValueError):
            cand_gid_int = -1
        if cand_gid_int > target_gid_int:
            best = cand
            closest_distance = new_dist
            closest_health = new_hp
            distance_to_player_start = new_dist_start
            distance_to_center = new_dist_center
            target_gid_int = cand_gid_int
    return best


def _pick_target(attacker_xy: Tuple[int, int], attacker_player: int,
                 candidates: list):
    """Back-compat dispatcher — kept for tools that import `_pick_target`
    directly (tests, fuzz harnesses, invariants). Hot SimCore paths go
    through _pick_target_walker / _pick_target_tower."""
    if not candidates:
        return None
    first = candidates[0]
    # All candidates in a given call are the same category (system_attack
    # never mixes). Dispatch on the first's presence of a .shield slot.
    if hasattr(first, "shield"):
        return _pick_target_walker(attacker_xy, attacker_player, candidates)
    return _pick_target_tower(attacker_xy, attacker_player, candidates)


def system_attack(state: SimState, config: SimConfig, events: List[dict]) -> None:
    """Fire turrets in creation order, then mobiles. Walkers take targeting
    priority over structures. A breach disables its attacker immediately."""
    # Breaching disables an attacker immediately. Other mobiles retain their
    # last shot, so the target list and the attacker list have different lifetimes.
    turret_base_spec, turret_upg_spec = config._struct_specs[IDX_TURRET]

    # Targets can be partitioned by side, but the replay emits attacks
    # in creation order across both sides. Grouping turrets by player
    # reverses events whenever an older P2 turret fires alongside P1.
    turrets = []
    structs_p1 = []
    structs_p2 = []
    for s in state.structures.values():
        if s.hp <= 0:
            continue
        if s.type_idx == IDX_TURRET:
            turrets.append(s)
        if s.player == 1:
            structs_p1.append(s)
        else:
            structs_p2.append(s)

    # Live mobiles per owning player.
    mobiles_p1: list = []
    mobiles_p2: list = []
    for m in state.mobiles:
        if m.hp <= 0:
            continue
        if m.player == 1:
            mobiles_p1.append(m)
        else:
            mobiles_p2.append(m)

    # Per-turret enemy-struct-in-range cache. Keyed on turret xy; value
    # is a list of enemy structures that, when last computed, were
    # within the turret's attack range. Rebuilt lazily below when the
    # structure generation changes.
    struct_cache = state._attack_struct_cache
    cache_gen = state._structure_gen
    if struct_cache is None or struct_cache.get("_gen") != cache_gen:
        struct_cache = {"_gen": cache_gen}
        state._attack_struct_cache = struct_cache

    for s in turrets:
        enemy_mobiles = mobiles_p2 if s.player == 1 else mobiles_p1
        enemy_structs = structs_p2 if s.player == 1 else structs_p1
        spec = turret_upg_spec if s.upgraded else turret_base_spec
        dmg_walker = spec.attack_damage_walker
        dmg_tower = spec.attack_damage_tower
        if dmg_walker <= 0 and dmg_tower <= 0:
            continue
        att_xy = s.xy
        att_player = s.player
        att_uid = s.uid
        r = spec.attack_range
        r_sq = r * r + 1e-9
        ax = att_xy[0]
        ay = att_xy[1]
        # Walker candidates — HIGH priority.
        walker_candidates = []
        if dmg_walker > 0:
            for other in enemy_mobiles:
                if other.hp <= 0:
                    continue
                dx = other.xy[0] - ax
                dy = other.xy[1] - ay
                if dx * dx + dy * dy > r_sq:
                    continue
                walker_candidates.append(other)
        target = None
        is_walker = False
        if walker_candidates:
            target = _pick_target_walker(att_xy, att_player, walker_candidates)
            is_walker = True
        if target is None and dmg_tower > 0:
            # Cache each turret’s reach until a structure is added or removed.
            turret_key = id(s)
            in_range_structs = struct_cache.get(turret_key)
            if in_range_structs is None:
                in_range_structs = []
                for es in enemy_structs:
                    dx = es.xy[0] - ax
                    dy = es.xy[1] - ay
                    if dx * dx + dy * dy > r_sq:
                        continue
                    in_range_structs.append(es)
                struct_cache[turret_key] = in_range_structs
            struct_candidates = []
            for es in in_range_structs:
                if es.hp > 0:
                    struct_candidates.append(es)
            target = _pick_target_tower(att_xy, att_player, struct_candidates)
            is_walker = False
        if target is None:
            continue
        if is_walker:
            dmg = dmg_walker
            new_hp, new_sh, died = _apply_damage(target.hp, target.shield, dmg)
            target.hp, target.shield = new_hp, new_sh
        else:
            dmg = dmg_tower
            new_hp, _sh, died = _apply_damage(target.hp, _F32_ZERO, dmg)
            target.hp = new_hp
        events.append({"type": "attack", "attacker_uid": att_uid,
                       "victim_uid": target.uid, "dmg": dmg,
                       "from_xy": att_xy, "to_xy": target.xy})
        if died:
            events.append({"type": "death", "xy": target.xy, "uid": target.uid,
                           "type_idx": target.type_idx, "player": target.player,
                           "removed": False})

    # Mobile attackers (iterate ALL mobiles, breachers excluded). The
    # `not m.breached` filter on the snapshot above already excludes
    # breachers; re-check .breached below in case a mobile breached this
    # frame between the snapshot and here (defensive, matches prior).
    mobile_specs = config._mobile_specs
    for m in state.mobiles:
        if m.breached:
            continue
        mspec = mobile_specs[m.type_idx]
        dmg_walker = mspec.attack_damage_walker
        dmg_tower = mspec.attack_damage_tower
        if dmg_walker <= 0 and dmg_tower <= 0:
            continue
        att_xy = m.xy
        att_player = m.player
        att_uid = m.uid
        r = mspec.attack_range
        r_sq = r * r + 1e-9
        ax = att_xy[0]
        ay = att_xy[1]
        enemy_mobiles = mobiles_p2 if att_player == 1 else mobiles_p1
        enemy_structs = structs_p2 if att_player == 1 else structs_p1
        walker_candidates = []
        if dmg_walker > 0:
            for other in enemy_mobiles:
                if other is m:
                    continue
                if other.hp <= 0:
                    continue
                dx = other.xy[0] - ax
                dy = other.xy[1] - ay
                if dx * dx + dy * dy > r_sq:
                    continue
                walker_candidates.append(other)
        target = None
        is_walker = False
        if walker_candidates:
            target = _pick_target_walker(att_xy, att_player, walker_candidates)
            is_walker = True
        if target is None and dmg_tower > 0:
            struct_candidates = []
            for es in enemy_structs:
                if es.hp <= 0:
                    continue
                dx = es.xy[0] - ax
                dy = es.xy[1] - ay
                if dx * dx + dy * dy > r_sq:
                    continue
                struct_candidates.append(es)
            target = _pick_target_tower(att_xy, att_player, struct_candidates)
            is_walker = False
        if target is None:
            continue
        if is_walker:
            dmg = dmg_walker
            new_hp, new_sh, died = _apply_damage(target.hp, target.shield, dmg)
            target.hp, target.shield = new_hp, new_sh
        else:
            dmg = dmg_tower
            new_hp, _sh, died = _apply_damage(target.hp, _F32_ZERO, dmg)
            target.hp = new_hp
        events.append({"type": "attack", "attacker_uid": att_uid,
                       "victim_uid": target.uid, "dmg": dmg,
                       "from_xy": att_xy, "to_xy": target.xy})
        if died:
            events.append({"type": "death", "xy": target.xy, "uid": target.uid,
                           "type_idx": target.type_idx, "player": target.player,
                           "removed": False})


def system_remove_own_unit(state: SimState, config: SimConfig,
                             events: List[dict], current_turn: int) -> None:
    """Remove structures whose countdown has expired and credit a refund
    proportional to remaining health and the total build cost."""
    pending = state.pending_removal_xys
    if not pending:
        return
    to_refund = []
    for xy in list(pending):
        s = state.structures.get(xy)
        if s is None or s.turn_start_removal is None or s.hp <= 0.0:
            # Stale entry (structure died from combat this frame or
            # earlier); scrub.
            pending.discard(xy)
            continue
        spec = config.structure_spec(s.type_idx, upgraded=s.upgraded)
        if s.turn_start_removal + spec.turns_required_to_remove > current_turn:
            continue
        to_refund.append((xy, s, spec))
    for xy, s, spec in to_refund:
        base_spec = config.structure_spec(s.type_idx, upgraded=False)
        # The refund includes the cost of any upgrade.
        total_cost = base_spec.cost_sp + (spec.cost_sp if s.upgraded else _F32_ZERO)
        hp_pct = s.hp / spec.hp if spec.hp > _F32_ZERO else _F32_ZERO
        refund_metal = total_cost * hp_pct * spec.refund_pct
        placer = state.p1 if s.player == 1 else state.p2
        placer.sp = _round01(placer.sp + refund_metal)
        events.append({
            "type": "death", "xy": xy, "uid": s.uid,
            "type_idx": s.type_idx, "player": s.player,
            "removed": True,
        })
        # Pop from state + pathfinders (engine: set hp=-1 + queue destroy;
        # SimCore collapses to direct pop — same observable effect since
        # engine's next clearDestroyed at start-of-gameEngineLoop would
        # have done this anyway).
        state.structures.pop(xy, None)
        state._structure_gen += 1
        pending.discard(xy)
        if state.pathfinders is not None:
            for pf in state.pathfinders.values():
                pf.remove(xy[0], xy[1])


def clear_destroyed(state: SimState, events: Optional[List[dict]] = None) -> None:
    """Drop dead units and open their tiles in the pathfinders.
    The attacks that killed them have already emitted their death events."""
    to_kill = [xy for xy, s in state.structures.items() if s.hp <= 0]
    if to_kill:
        state._structure_gen += 1
    for xy in to_kill:
        state.structures.pop(xy)
        if state.pathfinders is not None:
            for pf in state.pathfinders.values():
                pf.remove(xy[0], xy[1])
    state.mobiles = [m for m in state.mobiles if m.hp > 0]


# --------------------------------------------------------------- top-level

def simulate_action_phase(
    state: SimState,
    config: SimConfig,
    max_frames: int = 200,
) -> ActionResult:
    """Run complete frames until a player dies, no mobiles remain or the cap is reached."""
    p1_start_hp = state.p1.hp
    p2_start_hp = state.p2.hp
    p1_start_sp = state.p1.sp
    p2_start_sp = state.p2.sp

    frame_events: List[dict] = []
    f = 0
    turn = state.turn
    # Check for terminal health and remaining mobiles after processing the frame.
    while f < max_frames:
        system_move(state, config, frame_events)
        # system_collision and system_shield_decay are no-ops in Citadel
        # (shield_decay=0, collisions tracked-but-no-effect). Skipping
        # the function-call overhead saves ~200ns/frame × 70 frames.
        system_shield_give(state, config, frame_events)
        system_breach(state, config, frame_events)
        system_self_destruct(state, config, frame_events)
        system_attack(state, config, frame_events)
        clear_destroyed(state)
        system_remove_own_unit(state, config, frame_events, turn)

        # Termination gates (mirror simulate_action_phase_iter):
        #   1. processEndGame(false) — GameMain.runLoop:301: either
        #      player at 0 HP ends the action phase after the emit.
        #   2. walkersAlive — GameMain.runLoop:296-300.
        if state.p1.hp <= 0.0 or state.p2.hp <= 0.0:
            f += 1
            break
        if not state.mobiles:
            f += 1
            break
        f += 1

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


# Translate per-frame events into the nine replay buckets.

# Bucket names, fixed engine order (don't reorder — we gate on equality).
_EVENT_BUCKETS = ("attack", "breach", "damage", "death", "melee",
                  "move", "selfDestruct", "shield", "spawn")


def _empty_buckets() -> Dict[str, list]:
    return {k: [] for k in _EVENT_BUCKETS}


def _pid_persp(player: int, perspective: int) -> int:
    """Engine's samePlayerToPlayerID: returns 1 if actor pid matches viewer, else 2."""
    return 1 if player == perspective else 2


def _unit_type_by_uid(state: SimState, uid) -> int:
    """Map unit IDs to the metadata required by replay events."""
    for s in state.structures.values():
        if s.uid == uid:
            return s.type_idx
    for m in state.mobiles:
        if m.uid == uid:
            return m.type_idx
    return -1


def _unit_player_by_uid(state: SimState, uid) -> int:
    for s in state.structures.values():
        if s.uid == uid:
            return s.player
    for m in state.mobiles:
        if m.uid == uid:
            return m.player
    return 0


def _translate_events_to_buckets(
    flat_events: List[dict],
    state: SimState,
    perspective: int = 1,
    dead_lookup: Optional[Dict[str, Tuple[int, int]]] = None,
) -> Dict[str, list]:
    """Group flat events by replay type and convert IDs to the requested perspective."""
    buckets = _empty_buckets()
    for e in flat_events:
        if not isinstance(e, dict):
            continue
        t = e.get("type")
        if t == "move":
            uid = e.get("uid")
            # lookup type + player from surviving state
            tid = _unit_type_by_uid(state, uid)
            ply = _unit_player_by_uid(state, uid)
            if tid < 0 and dead_lookup is not None:
                tid, ply = dead_lookup.get(str(uid), (-1, 0))
            old = e.get("from") or (0, 0)
            new = e.get("to") or (0, 0)
            buckets["move"].append([
                [int(old[0]), int(old[1])],
                [int(new[0]), int(new[1])],
                [0, 0],
                int(tid),
                str(uid),
                _pid_persp(ply, perspective),
            ])
        elif t == "attack":
            src_uid = e.get("attacker_uid")
            tgt_uid = e.get("victim_uid")
            tid = _unit_type_by_uid(state, src_uid)
            ply = _unit_player_by_uid(state, src_uid)
            if tid < 0 and dead_lookup is not None:
                tid, ply = dead_lookup.get(str(src_uid), (-1, 0))
            src_xy = e.get("from_xy") or (0, 0)
            tgt_xy = e.get("to_xy") or (0, 0)
            buckets["attack"].append([
                [int(src_xy[0]), int(src_xy[1])],
                [int(tgt_xy[0]), int(tgt_xy[1])],
                float(e.get("dmg") or 0.0),
                int(tid),
                str(src_uid),
                str(tgt_uid),
                _pid_persp(ply, perspective),
            ])
            # Each attack also generates a damage event.
            v_tid = _unit_type_by_uid(state, tgt_uid)
            v_ply = _unit_player_by_uid(state, tgt_uid)
            if v_tid < 0 and dead_lookup is not None:
                v_tid, v_ply = dead_lookup.get(str(tgt_uid), (-1, 0))
            buckets["damage"].append([
                [int(tgt_xy[0]), int(tgt_xy[1])],
                float(e.get("dmg") or 0.0),
                int(v_tid),
                str(tgt_uid),
                _pid_persp(v_ply, perspective),
            ])
        elif t == "damage":
            # SD hit on a victim
            v_uid = e.get("victim_uid")
            v_tid = _unit_type_by_uid(state, v_uid)
            v_ply = _unit_player_by_uid(state, v_uid)
            if v_tid < 0 and dead_lookup is not None:
                v_tid, v_ply = dead_lookup.get(str(v_uid), (-1, 0))
            xy = e.get("xy") or (0, 0)
            buckets["damage"].append([
                [int(xy[0]), int(xy[1])],
                float(e.get("dmg") or 0.0),
                int(v_tid),
                str(v_uid),
                _pid_persp(v_ply, perspective),
            ])
        elif t == "death":
            # Preserve the victim’s type and owner after cleanup.
            xy = e.get("xy") or (0, 0)
            # NOTE: use `get(k, default)` NOT `get(k) or default` — walls
            # have type_idx==0 which is falsy, and `0 or -1` evaluates to
            # -1 (this bug persisted across several commits until Cluster D
            # finally surfaced it via inlined wall-death emission).
            buckets["death"].append([
                [int(xy[0]), int(xy[1])],
                int(e.get("type_idx", -1)),
                str(e.get("uid")),
                _pid_persp(int(e.get("player", 0)), perspective),
                bool(e.get("removed", False)),
            ])
        elif t == "breach":
            xy = e.get("xy") or (0, 0)
            buckets["breach"].append([
                [int(xy[0]), int(xy[1])],
                float(e.get("dmg") or 0.0),
                int(e.get("attacker_type") or -1),
                str(e.get("attacker_uid")),
                _pid_persp(int(e.get("attacker_player") or 0), perspective),
            ])
        elif t == "selfDestruct":
            # Engine's GlobalSelfDestruct wire format (inPerspective):
            # [[src_xy], [target_xys], damage, typeID, srcID, srcPID_in_persp]
            # Fields are now carried on the flat event directly (populated
            # by system_self_destruct per SelfDestructSystem.java:47-56).
            xy = e.get("xy") or (0, 0)
            uid = str(e.get("uid"))
            tid = int(e.get("type_idx", -1))
            locs = e.get("target_locations") or []
            buckets["selfDestruct"].append([
                [int(xy[0]), int(xy[1])],
                [[int(l[0]), int(l[1])] for l in locs],
                float(e.get("damage", 0.0)),
                tid,
                uid,
                _pid_persp(int(e.get("player", 0)), perspective),
            ])
        elif t == "shield":
            # Look up the source before discarding its last known position.
            s_xy = e.get("src_xy") or (0, 0)
            t_xy = e.get("tgt_xy") or (0, 0)
            buckets["shield"].append([
                [int(s_xy[0]), int(s_xy[1])],
                [int(t_xy[0]), int(t_xy[1])],
                float(e.get("amount") or 0.0),
                int(e.get("src_type_idx", -1)),
                str(e.get("support_uid")),
                str(e.get("target_uid")),
                _pid_persp(int(e.get("src_player", 0)), perspective),
            ])
        elif t == "spawn":
            # Emitted by apply_deploy_actions for structure / upgrade /
            # mobile placements (mirrors SpawnUnitsSystem.java:158/160).
            # Engine wire format: [[x,y], typeID, uid, srcPID_in_persp]
            xy = e.get("xy") or (0, 0)
            tidx = int(e.get("type_idx") or 0)
            uid = str(e.get("uid"))
            ply = int(e.get("player") or 0)
            buckets["spawn"].append([
                [int(xy[0]), int(xy[1])],
                tidx,
                uid,
                _pid_persp(ply, perspective),
            ])
        # `melee` is not emitted by SimCore (Citadel has no melee units).
    return buckets


def _snapshot_units(state: SimState, config: Optional[SimConfig] = None,
                     perspective: int = 1) -> Tuple[list, list]:
    """Encode live units, upgrade markers and pending removals in replay order."""
    p1w: list = []; p1s: list = []; p1t: list = []; p1sc: list = []
    p1d: list = []; p1i: list = []; p1rm: list = []; p1up: list = []
    p2w: list = []; p2s: list = []; p2t: list = []; p2sc: list = []
    p2d: list = []; p2i: list = []; p2rm: list = []; p2up: list = []
    p1_by_type = (p1w, p1s, p1t, p1sc, p1d, p1i, p1rm, p1up)
    p2_by_type = (p2w, p2s, p2t, p2sc, p2d, p2i, p2rm, p2up)
    turn = state.turn
    for s in state.structures.values():
        if s.hp <= 0.0:
            continue
        x, y = s.xy
        uid = s.uid
        bucket = p1_by_type if s.player == 1 else p2_by_type
        bucket[s.type_idx].append([x, y, s.hp, uid])
        if s.turn_start_removal is not None:
            if config is not None:
                spec = config.structure_spec(s.type_idx, upgraded=s.upgraded)
                hp_slot = float(spec.turns_required_to_remove - (turn - s.turn_start_removal))
            else:
                hp_slot = 0.0
            bucket[6].append([x, y, hp_slot, uid])
        if s.upgraded:
            bucket[7].append([x, y, 0.0, uid])
    for m in state.mobiles:
        if m.hp <= 0.0:
            continue
        x, y = m.xy
        bucket = p1_by_type if m.player == 1 else p2_by_type
        bucket[m.type_idx].append([x, y, m.hp + m.shield, m.uid])
    return list(p1_by_type), list(p2_by_type)


_EMPTY_EV: Dict[str, list] = {}


def build_frame_observation(
    state: SimState,
    flat_events: List[dict],
    frame_idx: int,
    turn: int,
    total_frame_number: int,
    perspective: int = 1,
    dead_lookup: Optional[Dict[str, Tuple[int, int]]] = None,
    config: Optional[SimConfig] = None,
) -> dict:
    """Build one replay-compatible action frame after cleanup."""
    p1u, p2u = _snapshot_units(state, config=config, perspective=perspective)
    if flat_events:
        ev = _translate_events_to_buckets(
            flat_events, state, perspective=perspective, dead_lookup=dead_lookup
        )
    else:
        ev = _EMPTY_EV
    p1 = state.p1; p2 = state.p2
    return {
        "turnInfo": [1, turn, frame_idx, total_frame_number],
        "p1Stats": [p1.hp, p1.sp, p1.mp],
        "p2Stats": [p2.hp, p2.sp, p2.mp],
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
    seed_events: Optional[List[dict]] = None,
):
    """Yield one observation per frame, including the final frame of an empty turn.
    Deployment events are included only in the first observation."""
    turn = state.turn
    # Maintain a dead-unit lookup so events emitted AFTER a unit's death can
    # still resolve typeID/PID from its former state. Populated from
    # clear_destroyed's pre_events each frame.
    dead_lookup: Dict[str, Tuple[int, int]] = {}

    f = 0
    total_frame = total_frame_start
    pending_seed = list(seed_events) if seed_events else []

    # Even turns with no mobile deployments emit one action frame.
    while f < max_frames:
        # Deploy-phase spawn events seed frame 0 (engine's processInputBuild
        # + processInputDeploy emit into the same event buckets before the
        # first action frame's clearEvents runs).
        flat_events: List[dict] = list(pending_seed) if pending_seed else []
        pending_seed = []

        system_move(state, config, flat_events)
        system_collision(state)
        system_shield_decay(state, config)
        system_shield_give(state, config, flat_events)
        system_breach(state, config, flat_events)
        system_self_destruct(state, config, flat_events)
        system_attack(state, config, flat_events)

        # Engine's end-of-gameEngineLoop clearDestroyedGameObjects
        # (Game.java:181) removes dead units before visibles are captured.
        clear_destroyed(state)

        # RemoveOwnUnitSystem runs AFTER gameEngineLoop in engine's
        # ACTION-phase iteration (GameMain.runLoop:316). Events and pops
        # land in this frame's bucket / snapshot.
        system_remove_own_unit(state, config, flat_events, turn)

        # Removed units must remain identifiable when this frame is serialised.
        for e in flat_events:
            if isinstance(e, dict) and e.get("type") == "death":
                uid = str(e.get("uid"))
                dead_lookup[uid] = (int(e.get("type_idx", -1)),
                                    int(e.get("player", 0)))

        obs = build_frame_observation(
            state, flat_events, frame_idx=f, turn=turn,
            total_frame_number=total_frame,
            perspective=perspective, dead_lookup=dead_lookup,
            config=config,
        )
        yield obs

        # A lethal breach ends the phase even if some walkers are still moving.
        if state.p1.hp <= 0.0 or state.p2.hp <= 0.0:
            return
        if not state.mobiles:
            return

        f += 1
        total_frame += 1

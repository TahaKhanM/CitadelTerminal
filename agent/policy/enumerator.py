"""Combine affordable defence templates with open launch sites and unit counts.

The order matters because search stops generating candidates at max_plans.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

from ..sim.map import ARENA, HALF
from .constants import (
    DEMOLISHER_IDX,
    INTERCEPTOR_IDX,
    MP_RES,
    SCOUT_IDX,
    SP_RES,
    SUPPORT_IDX,
    TURRET_IDX,
    WALL_IDX,
    cost_for_idx,
    unit_indices,
)
from .plan import KIND_SPAWN_STRUCT, ActionPlan
from .sim_eval import simulate
from .state_adapter import adapt_game_state
from .viability_probe import probe_offense_viability

SMART_REFUND_TRAP_THRESHOLD = 2
SMART_REFUND_MAX_TEMPLATES = 3
SMART_REFUND_MIN_GAIN = 3

# Placement order sets spending priority when a full layout is unaffordable.
ANCHOR_TURRETS = [
    (TURRET_IDX, 11, 11),
    (TURRET_IDX, 13, 11),
    (TURRET_IDX, 14, 11),
    (TURRET_IDX, 16, 11),
]
SIDELANE_TURRETS = [(TURRET_IDX, 7, 9), (TURRET_IDX, 20, 9)]
OUTER_TURRETS = [
    (TURRET_IDX, 5, 11),
    (TURRET_IDX, 22, 11),
    (TURRET_IDX, 8, 11),
    (TURRET_IDX, 19, 11),
]
DIAG_TURRETS = [(TURRET_IDX, 4, 11), (TURRET_IDX, 23, 11)]
INNER_CORNER_TURRETS = [(TURRET_IDX, 1, 13), (TURRET_IDX, 26, 13)]
OUTER_CORNER_TURRETS = [(TURRET_IDX, 0, 13), (TURRET_IDX, 27, 13)]
WALL_ROW_Y12 = [(WALL_IDX, x, 12) for x in range(2, 26) if x not in (12, 15)]
EDGE_WALLS = [(WALL_IDX, 2, 13), (WALL_IDX, 25, 13), (WALL_IDX, 4, 13), (WALL_IDX, 23, 13)]
SUPPORTS_BACK = [
    (SUPPORT_IDX, 12, 11),
    (SUPPORT_IDX, 15, 11),
    (SUPPORT_IDX, 13, 10),
    (SUPPORT_IDX, 14, 10),
]
SECOND_RING = [(TURRET_IDX, 11, 5), (TURRET_IDX, 16, 5)]

LEFT_FLANK_CORRIDOR = [
    (TURRET_IDX, 3, 10),
    (TURRET_IDX, 5, 9),
    (TURRET_IDX, 6, 8),
    (WALL_IDX, 2, 11),
    (WALL_IDX, 3, 11),
    (WALL_IDX, 4, 10),
]
LEFT_FLANK_UPGRADES = [(3, 10), (5, 9), (6, 8)]

LEFT_FLANK_MIN = [
    (TURRET_IDX, 3, 10),
    (TURRET_IDX, 5, 9),
    (WALL_IDX, 2, 11),
]
LEFT_FLANK_MIN_UPGRADES = [(3, 10)]

LEFT_DEEP_CLAMP = [
    (TURRET_IDX, 1, 12),
    (TURRET_IDX, 2, 11),
    (TURRET_IDX, 1, 13),
    (WALL_IDX, 0, 13),
    (WALL_IDX, 2, 13),
    (WALL_IDX, 3, 12),
]
LEFT_DEEP_CLAMP_UPGRADES = [(1, 12), (2, 11)]

CENTER_DEEP_CLAMP = [
    (TURRET_IDX, 16, 3),
    (TURRET_IDX, 12, 3),
    (TURRET_IDX, 14, 3),
    (WALL_IDX, 16, 2),
    (WALL_IDX, 12, 2),
    (WALL_IDX, 11, 2),
    (WALL_IDX, 15, 2),
]
CENTER_DEEP_CLAMP_UPGRADES = [(16, 3), (12, 3), (14, 3)]


LAUNCHERS_CENTER = [(13, 0), (14, 0)]
LAUNCHERS_MID = [(10, 3), (17, 3), (11, 2), (16, 2), (12, 1), (15, 1)]
LAUNCHERS_OUTER = [(3, 10), (24, 10), (4, 9), (23, 9), (5, 8), (22, 8)]
LAUNCHERS_FAR = [(0, 13), (27, 13), (1, 12), (26, 12), (2, 11), (25, 11)]
LAUNCHERS_OFFAXIS = [(6, 7), (21, 7), (7, 6), (20, 6), (8, 5), (19, 5)]

ALL_LAUNCHERS = (
    LAUNCHERS_CENTER + LAUNCHERS_MID + LAUNCHERS_OUTER + LAUNCHERS_FAR + LAUNCHERS_OFFAXIS
)


def _is_legal_struct_tile(game_state, x: int, y: int) -> bool:
    return (
        0 <= y < HALF
        and game_state.game_map.in_arena_bounds([x, y])
        and not game_state.game_map[x, y]
    )


def _existing_struct(game_state, x: int, y: int):
    unit = game_state.contains_stationary_unit((x, y))
    return unit if unit and unit.player_index == 0 else None


def _build_defense_plan(
    name: str,
    atoms: Sequence[tuple[int, int, int]],
    game_state,
    config,
    sp_budget: float,
    upgrades: Sequence[tuple[int, int]] = (),
) -> ActionPlan | None:
    """Charge both construction and upgrade costs for a tile built this turn."""
    plan = ActionPlan(name=name)
    placed = {}
    for idx, x, y in atoms:
        if (x, y) in placed or not _is_legal_struct_tile(game_state, x, y):
            continue
        cost = cost_for_idx(config, idx)
        if plan.sp_cost + cost <= sp_budget + 1e-9:
            plan.add_struct(idx, x, y)
            placed[x, y] = idx
            plan.sp_cost += cost

    indices = unit_indices(config)
    for x, y in dict.fromkeys(upgrades):
        idx = placed.get((x, y))
        if idx is None:
            unit = _existing_struct(game_state, x, y)
            if unit is None or unit.upgraded:
                continue
            idx = indices[unit.unit_type]
        cost = cost_for_idx(config, idx, upgrade=True)
        if plan.sp_cost + cost > sp_budget + 1e-9:
            # Upgrade-only plans take a prefix of the priority list.
            if not atoms:
                break
            continue
        plan.add_upgrade(x, y)
        plan.sp_cost += cost
    return plan if plan.ops else None


def _opening_refunds(state, config, simulate_turn) -> list[ActionPlan]:
    """Test whether removing one structure opens a route through our own layout."""
    own = [s for s in state["structures"] if s["player"] == 1]
    if not own:
        return []

    empty = ActionPlan(name="probe:base")
    baseline = probe_offense_viability(state, empty, config, simulate_turn)
    if baseline > SMART_REFUND_TRAP_THRESHOLD:
        return []

    # Look ahead to the opening. The submitted removal still has its normal delay.
    priority = {SUPPORT_IDX: 0, WALL_IDX: 1, TURRET_IDX: 2}
    gains = []
    for unit in own:
        if unit.get("turn_start_removal") is not None:
            continue
        trial = {**state, "structures": [s for s in own if s is not unit]}
        gain = probe_offense_viability(trial, empty, config, simulate_turn) - baseline
        if gain >= SMART_REFUND_MIN_GAIN:
            gains.append((gain, unit))

    gains.sort(key=lambda pair: (-pair[0], priority[pair[1]["type_idx"]]))
    plans = []
    for _, unit in gains[:SMART_REFUND_MAX_TEMPLATES]:
        x, y = unit["xy"]
        plan = ActionPlan(name=f"defense:refund_smart_{x}_{y}")
        plan.add_remove(x, y)
        plans.append(plan)
    return plans


def _funnel_layouts(zone, upgrades):
    """Mirror the left templates for the right flank. Centre gaps need deeper cover."""
    if zone == "center":
        yield "center_deep_clamp", CENTER_DEEP_CLAMP + ANCHOR_TURRETS, CENTER_DEEP_CLAMP_UPGRADES
        yield (
            "center_deep_clamp_min",
            [(TURRET_IDX, 16, 3), (WALL_IDX, 16, 2), (TURRET_IDX, 14, 3)] + ANCHOR_TURRETS,
            [(16, 3)],
        )
        return
    if zone not in ("left", "right"):
        return

    def side_x(x):
        return x if zone == "left" else ARENA - 1 - x

    def flank(atoms):
        return [(idx, side_x(x), y) for idx, x, y in atoms]

    def tiles(points):
        return [(side_x(x), y) for x, y in points]

    corridor = flank(LEFT_FLANK_CORRIDOR)
    corner = flank(LEFT_DEEP_CLAMP)
    corridor_upgrades = tiles(LEFT_FLANK_UPGRADES)
    corner_upgrades = tiles(LEFT_DEEP_CLAMP_UPGRADES)
    yield (
        f"{zone}_flank_corridor",
        corridor + ANCHOR_TURRETS + INNER_CORNER_TURRETS,
        corridor_upgrades,
    )
    yield (
        f"{zone}_flank_min",
        flank(LEFT_FLANK_MIN) + ANCHOR_TURRETS,
        tiles(LEFT_FLANK_MIN_UPGRADES),
    )
    if upgrades:
        yield (
            f"{zone}_flank_corridor_upg",
            corridor + ANCHOR_TURRETS,
            corridor_upgrades + upgrades[:2],
        )
    yield f"{zone}_deep_clamp", corner + ANCHOR_TURRETS, corner_upgrades
    yield (
        f"{zone}_full_clamp",
        corner + corridor + ANCHOR_TURRETS,
        corner_upgrades + corridor_upgrades,
    )


def _enumerate_defense_templates(
    game_state,
    config,
    refund_plans: Sequence[ActionPlan],
    recent_breaches: Sequence[tuple[int, int]],
    funnel_target: str | None = None,
) -> list[ActionPlan]:
    plans = []
    sp_budget = game_state.get_resource(SP_RES, 0)

    def add(name, atoms, upgrades=()):
        plan = _build_defense_plan(
            f"defense:{name}",
            atoms,
            game_state,
            config,
            sp_budget,
            upgrades=upgrades,
        )
        if plan:
            plans.append(plan)

    # Upgrade healthy turrets first. Damaged turrets can instead be removed.
    upgrade_candidates, damaged_turrets = [], []
    indices = unit_indices(config)
    for (x, y), cell in game_state.game_map.cells.items():
        if not cell or y >= HALF:
            continue
        unit = _existing_struct(game_state, x, y)
        if unit is None:
            continue
        idx = indices[unit.unit_type]
        health = unit.health / unit.max_health
        if idx == TURRET_IDX and health < 0.4 and not unit.pending_removal:
            damaged_turrets.append((health, x, y))
        if not unit.upgraded:
            upgrade_candidates.append((idx != TURRET_IDX, -health, x, y))
    upgrades = [(x, y) for _, _, x, y in sorted(upgrade_candidates)]

    # Prioritise the detected route before the candidate limit cuts off later layouts.
    for name, atoms, targets in _funnel_layouts(funnel_target, upgrades):
        add(name, atoms, upgrades=targets)
    plans.extend(refund_plans)
    plans.append(ActionPlan(name="defense:none"))
    anchor_corners = ANCHOR_TURRETS + INNER_CORNER_TURRETS
    add(
        "t0_full",
        anchor_corners
        + SIDELANE_TURRETS
        + OUTER_TURRETS
        + DIAG_TURRETS
        + WALL_ROW_Y12
        + EDGE_WALLS,
    )
    add("anchor_corners_walls", anchor_corners + WALL_ROW_Y12)
    add("anchor_only", ANCHOR_TURRETS)
    free_walls = [atom for atom in WALL_ROW_Y12 if _is_legal_struct_tile(game_state, *atom[1:])]
    for k in (2, 4, 6, 8, 12):
        add(f"walls{k}", free_walls[:k])
    add("diag_reinforce", DIAG_TURRETS + anchor_corners + WALL_ROW_Y12)
    add("side_corners", SIDELANE_TURRETS + INNER_CORNER_TURRETS + ANCHOR_TURRETS + WALL_ROW_Y12)
    add("outer_wide", OUTER_TURRETS + anchor_corners + WALL_ROW_Y12)
    add(
        "outer_corner_block",
        OUTER_CORNER_TURRETS + INNER_CORNER_TURRETS + ANCHOR_TURRETS + WALL_ROW_Y12,
    )
    add("supports", SUPPORTS_BACK + ANCHOR_TURRETS)
    add("wall_heavy", INNER_CORNER_TURRETS + WALL_ROW_Y12 + EDGE_WALLS)
    add("corner_heavy", OUTER_CORNER_TURRETS + INNER_CORNER_TURRETS + EDGE_WALLS)
    left = [
        (TURRET_IDX, 7, 9),
        (TURRET_IDX, 8, 11),
        (TURRET_IDX, 4, 11),
        (TURRET_IDX, 1, 13),
        (TURRET_IDX, 11, 11),
        (TURRET_IDX, 13, 11),
        (WALL_IDX, 2, 13),
        (WALL_IDX, 4, 13),
    ]
    add("left_heavy", left)
    add("right_heavy", [(idx, ARENA - 1 - x, y) for idx, x, y in left])
    add("supports_only", SUPPORTS_BACK)
    add("second_ring", ANCHOR_TURRETS + SECOND_RING)

    for k in (2, 4, 8, 16):
        if k > len(upgrades):
            break
        add(f"upg{k}", [], upgrades[:k])
    damaged_turrets.sort()
    for k in (1, 2):
        if len(damaged_turrets) < k:
            break
        plan = ActionPlan(name=f"defense:refund{k}")
        for _, x, y in damaged_turrets[:k]:
            plan.add_remove(x, y)
        plans.append(plan)

    for k in (1, 2):
        if len(recent_breaches) < k:
            break
        patch = []
        for x, y in recent_breaches[-k:]:
            inward = x + 1 if x < HALF else x - 1
            patch.extend([(TURRET_IDX, inward, min(y + 1, 13)), (TURRET_IDX, x, min(y + 2, 13))])
        add(f"patch{k}", patch + ANCHOR_TURRETS)
    if upgrades:
        add(
            "skeleton_upg",
            ANCHOR_TURRETS + SIDELANE_TURRETS + WALL_ROW_Y12 + EDGE_WALLS,
            upgrades=upgrades[:4],
        )

    # Low budgets and occupied tiles can leave several templates with identical operations.
    distinct = {}
    for plan in plans:
        # Placement order breaks targeting ties.
        distinct.setdefault(tuple(plan.ops), plan)
    return list(distinct.values())


def _enumerate_offense_options(game_state, config, mp_budget: float) -> list[ActionPlan]:
    """Build legal attacks in a stable order, starting with the option to save all MP."""
    plans = [ActionPlan(name="offense:hold")]
    launchers = [xy for xy in ALL_LAUNCHERS if not game_state.contains_stationary_unit(xy)]
    if not launchers or mp_budget <= 0:
        return plans

    def add(name, *groups):
        cost = sum(count * cost_for_idx(config, idx) for idx, _, count in groups)
        if cost > mp_budget + 1e-9:
            return
        plan = ActionPlan(name=f"offense:{name}", mp_cost=cost)
        for idx, xy, count in groups:
            plan.add_mobile(idx, *xy, count)
        plans.append(plan)

    # Every unit type can also spend its entire budget in a single wave.
    screens = LAUNCHERS_OFFAXIS + LAUNCHERS_OUTER + LAUNCHERS_FAR
    for idx, label, sizes in (
        (SCOUT_IDX, "scout", (4, 6, 8, 10, 12, 16)),
        (DEMOLISHER_IDX, "demo", (1, 2, 3, 4, 6)),
        (INTERCEPTOR_IDX, "int", (1, 2, 3)),
    ):
        maximum = int(mp_budget // cost_for_idx(config, idx))
        if maximum < 1:
            continue
        batches = [n for n in sizes if n < maximum] + [maximum]
        for x, y in launchers:
            if idx == INTERCEPTOR_IDX and (x, y) not in screens:
                continue
            for count in batches:
                add(f"{label}{count}@{x},{y}", (idx, (x, y), count))

    wide = [(3, 10), (24, 10)]
    for x, y in LAUNCHERS_CENTER + wide:
        if (x, y) not in launchers:
            continue
        for demos in (1, 2):
            for scouts in (4, 6, 8):
                add(
                    f"mix{demos}d+{scouts}s@{x},{y}",
                    (DEMOLISHER_IDX, (x, y), demos),
                    (SCOUT_IDX, (x, y), scouts),
                )

    for sites, label in (
        (LAUNCHERS_CENTER, "twoprong"),
        (wide, "wide"),
    ):
        if all(xy in launchers for xy in sites):
            for count in (3, 4, 6):
                add(
                    f"{label}{count}each",
                    (SCOUT_IDX, sites[0], count),
                    (SCOUT_IDX, sites[1], count),
                )
    return plans


def enumerate_plans(
    game_state,
    config,
    *,
    base_state: dict | None = None,
    simulate_turn: Callable[[dict], dict] = simulate,
    recent_breaches: Sequence[tuple[int, int]] = (),
    max_plans: int = 1500,
    funnel_target: str | None = None,
) -> list[ActionPlan]:
    """Pair each affordable defence with launches it leaves open."""
    if max_plans <= 0:
        return []
    if base_state is None:
        base_state = adapt_game_state(game_state)
    try:
        refunds = _opening_refunds(base_state, config, simulate_turn)
    except (RuntimeError, ValueError) as exc:
        logging.warning("Skipping refunds after a failed probe: %s", exc)
        refunds = []
    defenses = _enumerate_defense_templates(
        game_state, config, refunds, recent_breaches, funnel_target
    )
    offenses = _enumerate_offense_options(game_state, config, game_state.get_resource(MP_RES, 0))

    # Reserve a slot for each remaining layout. Its first pairing always holds MP,
    # so a large attack menu cannot crowd later defences out of the search.
    plans = []
    for i, defense in enumerate(defenses[:max_plans]):
        remaining = len(defenses) - i - 1
        blocked = {op.xy for op in defense.ops if op.kind == KIND_SPAWN_STRUCT}
        for offense in offenses:
            if any(op.xy in blocked for op in offense.ops):
                continue
            plans.append(
                ActionPlan(
                    name=f"{defense.name}|{offense.name}",
                    ops=defense.ops + offense.ops,
                    sp_cost=defense.sp_cost,
                    mp_cost=offense.mp_cost,
                )
            )
            if len(plans) + remaining >= max_plans:
                break
    return plans

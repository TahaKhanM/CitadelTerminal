"""One deployment representation for both search rollouts and live submission."""

from dataclasses import dataclass, field

from ..sim.map import (
    EDGE_BOTTOM_LEFT,
    EDGE_BOTTOM_RIGHT,
    EDGE_TOP_LEFT,
    EDGE_TOP_RIGHT,
    edge_tiles,
    on_diamond,
    tile_owner,
)
from .constants import (
    MOBILE_IDXS,
    STRUCTURE_IDXS,
    cost_for_idx,
    shorthand_for_idx,
    starting_hp_for_idx,
)
from .state_adapter import mobile_record

KIND_SPAWN_STRUCT = "spawn_struct"
KIND_UPGRADE = "upgrade"
KIND_REMOVE = "remove"
KIND_SPAWN_MOBILE = "spawn_mobile"

SPAWN_TILES = {
    1: set(edge_tiles(EDGE_BOTTOM_LEFT) + edge_tiles(EDGE_BOTTOM_RIGHT)),
    2: set(edge_tiles(EDGE_TOP_LEFT) + edge_tiles(EDGE_TOP_RIGHT)),
}


@dataclass(frozen=True)
class Op:
    kind: str
    unit_idx: int  # Upgrades and removals identify the unit by location only.
    xy: tuple[int, int]
    count: int = 1


@dataclass
class ActionPlan:
    name: str
    ops: list[Op] = field(default_factory=list)
    sp_cost: float = 0.0
    mp_cost: float = 0.0
    defense_viability: int | None = None  # Number of scouts that breached in the probe.

    def add_struct(self, unit_idx: int, x: int, y: int):
        self.ops.append(Op(KIND_SPAWN_STRUCT, unit_idx, (x, y)))

    def add_upgrade(self, x: int, y: int):
        self.ops.append(Op(KIND_UPGRADE, -1, (x, y)))

    def add_remove(self, x: int, y: int):
        self.ops.append(Op(KIND_REMOVE, -1, (x, y)))

    def add_mobile(self, unit_idx: int, x: int, y: int, count: int = 1):
        self.ops.append(Op(KIND_SPAWN_MOBILE, unit_idx, (x, y), count))

    def has_mobiles(self) -> bool:
        return any(op.kind == KIND_SPAWN_MOBILE for op in self.ops)

    def mobile_ops(self) -> list[Op]:
        return [op for op in self.ops if op.kind == KIND_SPAWN_MOBILE]

    def structure_ops(self) -> list[Op]:
        return [op for op in self.ops if op.kind != KIND_SPAWN_MOBILE]

    def deployment_order(self):
        # A new structure can be upgraded this turn and can block a later launch.
        for kind in (KIND_SPAWN_STRUCT, KIND_UPGRADE, KIND_REMOVE, KIND_SPAWN_MOBILE):
            for op in self.ops:
                if op.kind == kind:
                    yield op


def apply_to_game_state(plan: ActionPlan, gs, config) -> dict:
    """Queue commands and report how many the live board accepted."""
    report = {"placed_struct": 0, "placed_mobile": 0, "upgraded": 0, "removed": 0}
    for op in plan.deployment_order():
        if op.kind == KIND_SPAWN_STRUCT and op.unit_idx in STRUCTURE_IDXS:
            report["placed_struct"] += gs.attempt_spawn(
                shorthand_for_idx(config, op.unit_idx), op.xy
            )
        elif op.kind == KIND_UPGRADE:
            report["upgraded"] += gs.attempt_upgrade(op.xy)
        elif op.kind == KIND_REMOVE:
            report["removed"] += gs.attempt_remove(op.xy)
        elif op.kind == KIND_SPAWN_MOBILE and op.unit_idx in MOBILE_IDXS:
            report["placed_mobile"] += gs.attempt_spawn(
                shorthand_for_idx(config, op.unit_idx), op.xy, op.count
            )
    return report


def apply_to_state_dict(
    plan: ActionPlan,
    state_dict: dict,
    my_player: int,
    config,
    *,
    deduct_resources: bool = True,
    next_uid_seed: int | None = None,
) -> int:
    """Apply affordable commands in submission order and return the next free unit ID."""
    resources = state_dict[f"p{my_player}"]
    structures, mobiles = state_dict["structures"], state_dict["mobiles"]
    by_xy = {tuple(s["xy"]): s for s in structures}
    if next_uid_seed is None:
        next_uid_seed = max((int(u["uid"]) for u in structures + mobiles), default=0) + 1

    def spend(resource, cost):
        if not deduct_resources:
            return True
        if resources[resource] < cost:
            return False
        resources[resource] = round(resources[resource] - cost, 1)
        return True

    for op in plan.deployment_order():
        xy, idx = op.xy, op.unit_idx
        if op.kind == KIND_SPAWN_STRUCT:
            if idx not in STRUCTURE_IDXS or xy in by_xy or not on_diamond(*xy):
                continue
            if tile_owner(xy[1]) != my_player or any(tuple(m["xy"]) == xy for m in mobiles):
                continue
            if not spend("sp", cost_for_idx(config, idx)):
                continue
            unit = {
                "xy": list(xy),
                "type_idx": idx,
                "upgraded": False,
                "hp": starting_hp_for_idx(config, idx),
                "uid": str(next_uid_seed),
                "player": my_player,
                "turn_start_removal": None,
            }
            structures.append(unit)
            by_xy[xy] = unit
            next_uid_seed += 1

        elif op.kind == KIND_SPAWN_MOBILE:
            if idx not in MOBILE_IDXS or xy in by_xy or xy not in SPAWN_TILES[my_player]:
                continue
            cost = cost_for_idx(config, idx)
            hp = starting_hp_for_idx(config, idx)
            for _ in range(op.count):
                if not spend("mp", cost):
                    break
                mobiles.append(mobile_record(xy, idx, hp, next_uid_seed, my_player))
                next_uid_seed += 1

        else:
            unit = by_xy.get(xy)
            if unit is None or unit["player"] != my_player:
                continue
            if op.kind == KIND_REMOVE:
                # A second request leaves the original countdown in place.
                if unit.get("turn_start_removal") is None:
                    unit["turn_start_removal"] = state_dict["turn"]
                continue
            idx = unit["type_idx"]
            if unit["upgraded"] or not spend("sp", cost_for_idx(config, idx, upgrade=True)):
                continue
            # The replacement inherits damage, but gets a fresh ID and no removal order.
            damage = starting_hp_for_idx(config, idx) - unit["hp"]
            unit["hp"] = starting_hp_for_idx(config, idx, upgrade=True) - damage
            unit["upgraded"] = True
            unit["turn_start_removal"] = None
            unit["uid"] = str(next_uid_seed)
            next_uid_seed += 1
            structures.remove(unit)
            structures.append(unit)

    return next_uid_seed

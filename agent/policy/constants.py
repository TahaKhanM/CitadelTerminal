"""Indices into the engine's unitInformation and resource arrays."""

from ..sim.config import MOBILE_TYPES as MOBILE_IDXS
from ..sim.config import STRUCTURE_TYPES as STRUCTURE_IDXS

WALL_IDX, SUPPORT_IDX, TURRET_IDX = STRUCTURE_IDXS
SCOUT_IDX, DEMOLISHER_IDX, INTERCEPTOR_IDX = MOBILE_IDXS
SP_RES, MP_RES = 0, 1


def unit_indices(config) -> dict[str, int]:
    return {spec["shorthand"]: i for i, spec in enumerate(config["unitInformation"][:6])}


def shorthand_for_idx(config, idx: int) -> str:
    return config["unitInformation"][idx]["shorthand"]


def cost_for_idx(config, idx: int, upgrade: bool = False) -> float:
    unit = config["unitInformation"][idx]
    if upgrade:
        # The support upgrade inherits its base price.
        return float(unit["upgrade"].get("cost1", unit["cost1"]))
    return float(unit["cost2" if idx in MOBILE_IDXS else "cost1"])


def starting_hp_for_idx(config, idx: int, upgrade: bool = False) -> float:
    unit = config["unitInformation"][idx]
    if upgrade:
        return float(unit["upgrade"].get("startHealth", unit["startHealth"]))
    return float(unit["startHealth"])

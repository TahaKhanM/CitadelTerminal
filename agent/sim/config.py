"""Read the competition snapshot with the engine’s float precision and upgrade rules."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .map import ARENA as ARENA
from .map import HALF as HALF

# Match the rounding of Java floats on every update.
FP32 = np.float32

# Unit codes in the engine protocol.
SH_WALL = "FF"
SH_SUPPORT = "EF"
SH_TURRET = "DF"
SH_SCOUT = "PI"
SH_DEMOLISHER = "EI"
SH_INTERCEPTOR = "SI"
SH_REMOVE = "RM"
SH_UPGRADE = "UP"

IDX_WALL = 0
IDX_SUPPORT = 1
IDX_TURRET = 2
IDX_SCOUT = 3
IDX_DEMOLISHER = 4
IDX_INTERCEPTOR = 5
IDX_REMOVE = 6
IDX_UPGRADE = 7

STRUCTURE_TYPES = (IDX_WALL, IDX_SUPPORT, IDX_TURRET)
MOBILE_TYPES = (IDX_SCOUT, IDX_DEMOLISHER, IDX_INTERCEPTOR)


@dataclass(frozen=True)
class StructureSpec:
    hp: np.float32
    cost_sp: np.float32
    refund_pct: np.float32
    turns_required_to_remove: int
    attack_range: np.float32 = FP32(0)
    attack_damage_walker: np.float32 = FP32(0)
    attack_damage_tower: np.float32 = FP32(0)
    shield_range: np.float32 = FP32(0)
    shield_per_unit: np.float32 = FP32(0)
    shield_bonus_per_y: np.float32 = FP32(0)
    shield_decay: np.float32 = FP32(0)


@dataclass(frozen=True)
class MobileSpec:
    hp: np.float32
    cost_mp: np.float32
    attack_range: np.float32
    attack_damage_walker: np.float32
    attack_damage_tower: np.float32
    speed: np.float32
    self_destruct_range: np.float32
    self_destruct_damage_walker: np.float32
    self_destruct_damage_tower: np.float32
    self_destruct_steps_required: int
    breach_damage: np.float32
    metal_for_breach: np.float32


@dataclass(frozen=True)
class Resources:
    starting_hp: float
    starting_sp: float
    starting_mp: float
    mp_decay_per_round: float  # 0.25 means 25%
    mp_income_per_round: float  # base bits added each round start
    sp_income_per_round: float  # cores added each round start
    mp_cap: float
    bit_ramp_interval: int  # rounds per ramp increment for MP cap
    bit_ramp_cap_growth: float
    round_start_bit_ramp: int
    bit_growth_rate: float  # additional MP added per round as ramp applies
    cores_for_player_damage: float  # used before season 5


def _structure(unit: dict, upgraded: bool = False) -> StructureSpec:
    # A missing or null upgrade field inherits the base value, including cost.
    cfg = {k: v for k, v in unit.items() if v is not None}
    if upgraded:
        cfg.update((k, v) for k, v in unit["upgrade"].items() if v is not None)
    return StructureSpec(
        hp=FP32(cfg.get("startHealth", 0)),
        cost_sp=FP32(cfg.get("cost1", 0)),
        refund_pct=FP32(cfg.get("refundPercentage", 0)),
        turns_required_to_remove=int(cfg.get("turnsRequiredToRemove", 0)),
        attack_range=FP32(cfg.get("attackRange", 0)),
        attack_damage_walker=FP32(cfg.get("attackDamageWalker", 0)),
        attack_damage_tower=FP32(cfg.get("attackDamageTower", 0)),
        shield_range=FP32(cfg.get("shieldRange", 0)),
        shield_per_unit=FP32(cfg.get("shieldPerUnit", 0)),
        shield_bonus_per_y=FP32(cfg.get("shieldBonusPerY", 0)),
        shield_decay=FP32(cfg.get("shieldDecay", 0)),
    )


def _mobile(unit: dict) -> MobileSpec:
    cfg = {k: v for k, v in unit.items() if v is not None}
    return MobileSpec(
        hp=FP32(cfg.get("startHealth", 0)),
        cost_mp=FP32(cfg.get("cost2", 0)),
        attack_range=FP32(cfg.get("attackRange", 0)),
        attack_damage_walker=FP32(cfg.get("attackDamageWalker", 0)),
        attack_damage_tower=FP32(cfg.get("attackDamageTower", 0)),
        speed=FP32(cfg.get("speed", 0)),
        self_destruct_range=FP32(cfg.get("selfDestructRange", 0)),
        self_destruct_damage_walker=FP32(cfg.get("selfDestructDamageWalker", 0)),
        self_destruct_damage_tower=FP32(cfg.get("selfDestructDamageTower", 0)),
        self_destruct_steps_required=int(cfg.get("selfDestructStepsRequired", 0)),
        breach_damage=FP32(cfg.get("playerBreachDamage", 0)),
        metal_for_breach=FP32(cfg.get("metalForBreach", 0)),
    )


class SimConfig:
    """Unit and resource rules indexed by the engine’s unit type IDs."""

    def __init__(self, raw: dict[str, Any]):
        units = {u["shorthand"]: u for u in raw["unitInformation"] if u.get("shorthand")}
        self._struct_specs = tuple(
            (_structure(units[code]), _structure(units[code], upgraded=True))
            for code in (SH_WALL, SH_SUPPORT, SH_TURRET)
        )
        self.wall_base, self.wall_upg = self._struct_specs[IDX_WALL]
        self.support_base, self.support_upg = self._struct_specs[IDX_SUPPORT]
        self.turret_base, self.turret_upg = self._struct_specs[IDX_TURRET]

        self.scout = _mobile(units[SH_SCOUT])
        self.demolisher = _mobile(units[SH_DEMOLISHER])
        self.interceptor = _mobile(units[SH_INTERCEPTOR])
        self._mobile_specs = {
            IDX_SCOUT: self.scout,
            IDX_DEMOLISHER: self.demolisher,
            IDX_INTERCEPTOR: self.interceptor,
        }

        resources = raw["resources"]
        self.resources = Resources(
            starting_hp=float(resources["startingHP"]),
            starting_sp=float(resources["startingCores"]),
            starting_mp=float(resources["startingBits"]),
            mp_decay_per_round=float(resources["bitDecayPerRound"]),
            mp_income_per_round=float(resources["bitsPerRound"]),
            sp_income_per_round=float(resources["coresPerRound"]),
            mp_cap=float(resources["maxBits"]),
            bit_ramp_interval=int(resources["turnIntervalForBitSchedule"]),
            bit_ramp_cap_growth=float(resources["bitRampBitCapGrowthRate"]),
            round_start_bit_ramp=int(resources["roundStartBitRamp"]),
            bit_growth_rate=float(resources["bitGrowthRate"]),
            cores_for_player_damage=float(resources.get("coresForPlayerDamage", 1)),
        )

    def structure_spec(self, type_idx: int, upgraded: bool) -> StructureSpec:
        if type_idx not in STRUCTURE_TYPES:
            raise ValueError(f"not a structure type: {type_idx}")
        return self._struct_specs[type_idx][bool(upgraded)]

    def mobile_spec(self, type_idx: int) -> MobileSpec:
        if type_idx not in self._mobile_specs:
            raise ValueError(f"not a mobile type: {type_idx}")
        return self._mobile_specs[type_idx]

    @classmethod
    def load(cls, path: Path | None = None) -> "SimConfig":
        if path is None:
            here = Path(__file__).resolve().parent
            path = here.parent / "data" / "game-configs.json"
        with open(path, "r", encoding="utf-8") as f:
            return cls(json.load(f))

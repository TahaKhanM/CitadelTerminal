"""Score a rollout by relative health, surviving structures and resources."""

from __future__ import annotations

import math

from .constants import MOBILE_IDXS, SUPPORT_IDX, TURRET_IDX, WALL_IDX, starting_hp_for_idx
from .viability_probe import PROBE_SCOUT_COUNT

VALUE_WEIGHTS = {
    "hp": 100.0,
    "struct": 1.0,
    "resource_sp": 0.5,
    "resource_mp": 0.5,
    "breach": 25.0,
    "support_shield_synergy": 2.0,
    "waste_w": 5.0,
    "waste_k": 1.0,
    "waste_mp_threshold": 5.0,
    "waste_struct_dmg_coef": 0.5,
    "trap_penalty": 50.0,
}

STRUCT_VALUE_COEF = {
    (WALL_IDX, False): 1.5,
    (WALL_IDX, True): 6.0,
    (TURRET_IDX, False): 4.0,
    (TURRET_IDX, True): 12.0,
    (SUPPORT_IDX, False): 0.5,
    (SUPPORT_IDX, True): 10.0,
}


def _structure_value_per_side(state, player: int, config) -> float:
    total = 0.0
    for unit in state["structures"]:
        if unit["player"] != player:
            continue
        idx, upgraded = unit["type_idx"], unit["upgraded"]
        max_hp = starting_hp_for_idx(config, idx, upgraded)
        remaining = min(1.0, max(0.0, unit["hp"]) / max_hp)
        contribution = STRUCT_VALUE_COEF[idx, upgraded] * remaining
        if unit.get("turn_start_removal") is not None:
            contribution *= 0.5
        total += contribution
    return total


def _saturating_resource(amount: float, threshold: float = 10.0) -> float:
    """Reserves above the threshold have diminishing value."""
    if amount <= threshold:
        return amount
    return threshold + threshold * math.log1p((amount - threshold) / threshold)


def evaluate(
    state_dict: dict,
    my_player: int = 1,
    *,
    config: dict,
    weights: dict[str, float] | None = None,
    pre_state_dict: dict | None = None,
    defense_viability: int | None = None,
) -> float:
    """Value a position and charge for unproductive spending on the last turn."""
    weights = VALUE_WEIGHTS if weights is None else VALUE_WEIGHTS | weights
    opp_player = 3 - my_player
    side_key, opp_key = f"p{my_player}", f"p{opp_player}"
    own, opponent = state_dict[side_key], state_dict[opp_key]
    own_structures = _structure_value_per_side(state_dict, my_player, config)
    enemy_structures = _structure_value_per_side(state_dict, opp_player, config)

    score = weights["hp"] * (own["hp"] - opponent["hp"])
    score += weights["struct"] * (own_structures - enemy_structures)
    for resource in ("sp", "mp"):
        score += weights[f"resource_{resource}"] * (
            _saturating_resource(own[resource]) - _saturating_resource(opponent[resource])
        )

    supports = sum(
        unit["player"] == my_player and unit["type_idx"] == SUPPORT_IDX and unit["upgraded"]
        for unit in state_dict["structures"]
    )
    survivors = sum(
        unit["player"] == my_player and unit["type_idx"] in MOBILE_IDXS
        for unit in state_dict["mobiles"]
    )
    shield_bonus = weights["support_shield_synergy"] * supports * min(survivors, 8)

    waste_penalty = 0.0
    if pre_state_dict is not None:
        # Breaching units leave the board. Each costs the opponent one HP.
        dealt = max(0.0, pre_state_dict[opp_key]["hp"] - opponent["hp"])
        taken = max(0.0, pre_state_dict[side_key]["hp"] - own["hp"])
        score += weights["breach"] * (dealt - taken)

        spent = pre_state_dict[side_key]["mp"] - own["mp"]
        if spent >= weights["waste_mp_threshold"]:
            before = _structure_value_per_side(pre_state_dict, opp_player, config)
            lost = max(0.0, before - enemy_structures)
            damage = dealt + weights["waste_struct_dmg_coef"] * lost
            waste_penalty = weights["waste_w"] * max(0.0, spent - weights["waste_k"] * damage)

    score += shield_bonus
    score -= waste_penalty
    if defense_viability is not None:
        blocked = max(0, PROBE_SCOUT_COUNT - defense_viability)
        score -= weights["trap_penalty"] * blocked
    return float(score)

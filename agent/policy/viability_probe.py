"""Check whether five scouts can get through a proposed friendly layout."""

from __future__ import annotations

from typing import Any

from .constants import SCOUT_IDX
from .plan import ActionPlan, apply_to_state_dict
from .state_adapter import copy_state

PROBE_LAUNCHER = (14, 0)
PROBE_SCOUT_COUNT = 5


def probe_offense_viability(
    base_state: dict[str, Any],
    defense_plan: ActionPlan,
    config,
    sim_runner,  # callable: (state_dict) -> post_state_dict
    *,
    my_player: int = 1,
    n_probe_scouts: int = PROBE_SCOUT_COUNT,
    probe_launcher: tuple[int, int] = PROBE_LAUNCHER,
    strip_opp_structures: bool = True,
) -> int:
    """Count breaches from one launch site, with enemy defences removed by default.

    A blocked centre does not rule out useful attacks from another site.
    """
    probe = copy_state(base_state)
    probe["mobiles"] = []
    if strip_opp_structures:
        probe["structures"] = [s for s in probe["structures"] if s["player"] == my_player]

    defense = ActionPlan(name=defense_plan.name, ops=defense_plan.structure_ops())
    apply_to_state_dict(defense, probe, my_player, config)
    scouts = ActionPlan(name="viability")
    scouts.add_mobile(SCOUT_IDX, *probe_launcher, n_probe_scouts)
    apply_to_state_dict(scouts, probe, my_player, config, deduct_resources=False)
    if not probe["mobiles"]:
        return 0

    enemy = "p2" if my_player == 1 else "p1"
    # Ensure the simulator can run the full probe even late in a game.
    probe[enemy]["hp"] = float(n_probe_scouts + 1)
    before = probe[enemy]["hp"]
    post = sim_runner(probe)
    return max(0, min(n_probe_scouts, round(before - post[enemy]["hp"])))

"""Identify concentrated breaches on either flank or in the centre."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from .opponent_model import _x_to_launcher_bucket
from .plan import ActionPlan

ZONE_LEFT = "left"
ZONE_RIGHT = "right"
ZONE_CENTER = "center"

# Require both regional and single-tile concentration. Spread-out attacks
# can hit the same flank without exposing a repeatable launch pattern.
FUNNEL_LOOKBACK = 12
FUNNEL_MIN_BREACHES = 6
FUNNEL_DOMINANCE_FRAC = 0.75
FUNNEL_TOP_TILE_FRAC = 0.4


def classify_tile(x: int, _y: int) -> str:
    """Map a breach tile to its flank zone."""
    if x <= 7:
        return ZONE_LEFT
    if x >= 20:
        return ZONE_RIGHT
    return ZONE_CENTER


def detect_funnel_target(recent_breaches: Sequence[tuple[int, int]]) -> str | None:
    """Return a zone only when one tile explains enough recent breaches."""
    breaches = list(recent_breaches)[-FUNNEL_LOOKBACK:]
    n = len(breaches)
    if n < FUNNEL_MIN_BREACHES:
        return None
    top_tile, count = Counter(breaches).most_common(1)[0]
    if count / n < FUNNEL_TOP_TILE_FRAC:
        return None
    zone = classify_tile(*top_tile)
    hits = sum(classify_tile(*tile) == zone for tile in breaches)
    return zone if hits / n >= FUNNEL_DOMINANCE_FRAC else None


# Launches from the opposite side can cross diagonally. Centre breaches
# are possible from any starting region.
_ZONE_TO_OPP_LAUNCHERS = {
    ZONE_LEFT: {"center", "R_corner", "R_mid", "R_diag", "L_corner"},
    ZONE_RIGHT: {"center", "L_corner", "L_mid", "L_diag", "R_corner"},
    ZONE_CENTER: {"center", "L_corner", "L_mid", "L_diag", "R_corner", "R_mid", "R_diag"},
}


def plan_attacks_zone(plan: ActionPlan, zone: str) -> bool:
    """Keep plausible launch sites and the option of saving all mobile points."""
    mobiles = plan.mobile_ops()
    regions = _ZONE_TO_OPP_LAUNCHERS.get(zone, set())
    return not mobiles or any(_x_to_launcher_bucket(op.xy[0]) in regions for op in mobiles)

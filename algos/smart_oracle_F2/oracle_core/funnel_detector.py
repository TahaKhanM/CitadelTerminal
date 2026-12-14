"""Identify concentrated breaches on either flank or in the centre."""

from __future__ import annotations

from collections import Counter
from typing import Optional, Sequence, Tuple

from .opponent_model import _x_to_launcher_bucket
from .plan import KIND_SPAWN_MOBILE, ActionPlan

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


def detect_funnel_target(recent_breaches: Sequence[Tuple[int, int]]) -> Optional[str]:
    """Return a zone only when one tile explains enough recent breaches."""
    breaches = list(recent_breaches)[-FUNNEL_LOOKBACK:]
    n = len(breaches)
    if n < FUNNEL_MIN_BREACHES:
        return None
    zone_counts = Counter(classify_tile(x, y) for x, y in breaches)
    tile_counts = Counter(breaches)
    top_tile, top_count = tile_counts.most_common(1)[0]
    top_tile_zone = classify_tile(top_tile[0], top_tile[1])
    for zone in (ZONE_LEFT, ZONE_RIGHT, ZONE_CENTER):
        if zone_counts[zone] / n < FUNNEL_DOMINANCE_FRAC:
            continue
        if top_tile_zone != zone:
            continue
        if top_count / n < FUNNEL_TOP_TILE_FRAC:
            continue
        return zone
    return None


# Launcher buckets that historically deliver attacks to each flank zone.
# Mapped from the empirical funnel patterns:
#   LEFT-flank breaches come from
#     - opp's center spawn (top-center scouts walk through opp's wall
#       corridor and emerge on our left), and
#     - opp's right-side launchers (R_corner / R_mid / R_diag) — diagonal
#       walk lands on our left.
#   RIGHT-flank breaches mirror: center, plus opp's L_corner / L_mid /
#     L_diag (the (3,17)→(23,9) demo funnel).
#
# An empty signature (no mobiles) is always considered relevant — it is the
# "opp does nothing" baseline the search needs for fair comparison.
_ZONE_TO_OPP_LAUNCHERS = {
    ZONE_LEFT: {"center", "R_corner", "R_mid", "R_diag", "L_corner"},
    ZONE_RIGHT: {"center", "L_corner", "L_mid", "L_diag", "R_corner"},
    # CENTER funnel (e.g. ameyg/v6 drilling (16,2)) — opp's mobiles can
    # reach center-deep tiles from any launcher. Accept all.
    ZONE_CENTER: {"center", "L_corner", "L_mid", "L_diag", "R_corner", "R_mid", "R_diag"},
}


def opp_launcher_attacks_zone(launcher: Optional[str], zone: str) -> bool:
    if launcher is None:
        return True
    return launcher in _ZONE_TO_OPP_LAUNCHERS.get(zone, set())


def plan_attacks_zone(plan: ActionPlan, zone: str) -> bool:
    """True if the opp ActionPlan's mobile spawns are consistent with
    attacking the given flank zone.

    Plans without any mobile ops (the opp-does-nothing baseline) are kept
    so the search can still evaluate "what if opp hoards MP this turn".
    """
    has_mobiles = False
    for op in plan.ops:
        if op.kind != KIND_SPAWN_MOBILE:
            continue
        has_mobiles = True
        x = int(op.xy[0])
        if opp_launcher_attacks_zone(_x_to_launcher_bucket(x), zone):
            return True
    if not has_mobiles:
        return True
    return False


__all__ = [
    "ZONE_LEFT",
    "ZONE_RIGHT",
    "ZONE_CENTER",
    "FUNNEL_LOOKBACK",
    "FUNNEL_MIN_BREACHES",
    "FUNNEL_DOMINANCE_FRAC",
    "classify_tile",
    "detect_funnel_target",
    "opp_launcher_attacks_zone",
    "plan_attacks_zone",
]

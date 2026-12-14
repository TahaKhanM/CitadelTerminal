"""Rank observed and synthetic responses using empirical frequency weights.

The deployed prior groups 427 replays by turn and both players' MP, with
all observations in the zero-breach band. Online counts also condition on
breaches. Outside the recorded buckets only online and synthetic modes
are available. The random seed controls the tile within a launch region.
"""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .constants import (
    ARENA_DIM,
    DEMOLISHER_IDX,
    INTERCEPTOR_IDX,
    SCOUT_IDX,
    cost_for_idx,
)
from .plan import ActionPlan

# ---------------------------------------------------------------------------
# Top-edge launcher mirror (opp spawns from y >= 14)
# ---------------------------------------------------------------------------

# Top-left edge: y == 14 + x for x in [0..13]
TOP_LEFT_EDGE = [(x, 14 + x) for x in range(14)]
# Top-right edge: y == 41 - x for x in [14..27]
TOP_RIGHT_EDGE = [(x, 41 - x) for x in range(14, 28)]
ALL_OPP_LAUNCHERS = TOP_LEFT_EDGE + TOP_RIGHT_EDGE

# Launcher buckets keyed by approximate x position
LAUNCHER_BUCKETS = {
    "L_corner": [(0, 14), (1, 15), (2, 16)],
    "L_mid": [(3, 17), (4, 18), (5, 19)],
    "L_diag": [(6, 20), (7, 21), (8, 22)],
    "center": [(11, 25), (12, 26), (13, 27), (14, 27), (15, 26), (16, 25)],
    "R_diag": [(19, 22), (20, 21), (21, 20)],
    "R_mid": [(22, 19), (23, 18), (24, 17)],
    "R_corner": [(25, 16), (26, 15), (27, 14)],
}


def _x_to_launcher_bucket(x: int) -> str:
    if x <= 2:
        return "L_corner"
    if x <= 5:
        return "L_mid"
    if x <= 8:
        return "L_diag"
    if x <= 16:
        return "center"
    if x <= 21:
        return "R_diag"
    if x <= 24:
        return "R_mid"
    return "R_corner"


# ---------------------------------------------------------------------------
# Bucketing
# ---------------------------------------------------------------------------


def _band_turn(turn: int) -> str:
    if turn < 5:
        return "t0_4"
    if turn < 10:
        return "t5_9"
    if turn < 20:
        return "t10_19"
    if turn < 30:
        return "t20_29"
    if turn < 50:
        return "t30_49"
    return "t50p"


def _band_mp(mp: float) -> str:
    if mp < 4:
        return "mp0_3"
    if mp < 8:
        return "mp4_7"
    if mp < 13:
        return "mp8_12"
    return "mp13p"


def _band_breach(count: int) -> str:
    if count <= 0:
        return "br0"
    if count <= 2:
        return "br1_2"
    return "br3p"


def bucket_key(turn: int, opp_mp: float, our_mp: float, recent_breaches: int) -> str:
    """Return a stable string key for a bucket."""
    return (
        f"{_band_turn(turn)}|{_band_mp(opp_mp)}|{_band_mp(our_mp)}|{_band_breach(recent_breaches)}"
    )


# ---------------------------------------------------------------------------
# Signature representation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ActionSignature:
    scout_count: int = 0
    demo_count: int = 0
    int_count: int = 0
    scout_launcher: Optional[str] = None
    demo_launcher: Optional[str] = None
    int_launcher: Optional[str] = None

    def as_tuple(self) -> Tuple:
        return (
            self.scout_count,
            self.demo_count,
            self.int_count,
            self.scout_launcher,
            self.demo_launcher,
            self.int_launcher,
        )

    def is_empty(self) -> bool:
        return self.scout_count == 0 and self.demo_count == 0 and self.int_count == 0


def _sig_to_dict(sig: ActionSignature) -> Dict[str, Any]:
    return {
        "scout_count": sig.scout_count,
        "demo_count": sig.demo_count,
        "int_count": sig.int_count,
        "scout_launcher": sig.scout_launcher,
        "demo_launcher": sig.demo_launcher,
        "int_launcher": sig.int_launcher,
    }


def _sig_from_dict(d: Dict[str, Any]) -> ActionSignature:
    return ActionSignature(
        scout_count=int(d.get("scout_count", 0)),
        demo_count=int(d.get("demo_count", 0)),
        int_count=int(d.get("int_count", 0)),
        scout_launcher=d.get("scout_launcher"),
        demo_launcher=d.get("demo_launcher"),
        int_launcher=d.get("int_launcher"),
    )


# ---------------------------------------------------------------------------
# Materialize a signature into an ActionPlan (opp_player perspective)
# ---------------------------------------------------------------------------


def materialize_signature(
    sig: ActionSignature,
    opp_player: int,
    rng: random.Random,
    legal_filter=None,
    mp_budget: float = 1e9,
    config=None,
) -> ActionPlan:
    """Place affordable units on free edge tiles in the requested region."""
    plan = ActionPlan(name=f"opp:{sig.as_tuple()}", archetype="opp_sig")
    for idx, count, bucket in (
        (SCOUT_IDX, sig.scout_count, sig.scout_launcher),
        (DEMOLISHER_IDX, sig.demo_count, sig.demo_launcher),
        (INTERCEPTOR_IDX, sig.int_count, sig.int_launcher),
    ):
        if not count or not bucket:
            continue
        tiles = LAUNCHER_BUCKETS[bucket]
        if opp_player == 1:
            tiles = [(x, ARENA_DIM - 1 - y) for x, y in tiles]
        if legal_filter:
            tiles = [xy for xy in tiles if legal_filter(*xy)]
        if not tiles:
            continue
        cost = cost_for_idx(config, idx)
        n = min(count, int((mp_budget - plan.mp_cost + 1e-9) / cost))
        if n > 0:
            plan.add_mobile(idx, *rng.choice(tiles), n)
            plan.mp_cost += n * cost
    return plan


class OpponentModel:
    """Empirical opp action distribution conditioned on bucket key.

    Lifecycle:
      OpponentModel(prior_path=...) — load offline-trained prior
      .observe(turn, our_mp, opp_mp, recent_breaches, observed_sig)
        — record an observation from on_action_frame
      .sample(game_state, our_mp, opp_mp, recent_breaches, k)
        — return k materialized opp ActionPlans for the current state
    """

    def __init__(
        self,
        prior_path: Optional[str] = None,
        prior_weight: float = 1.0,
        min_obs_for_posterior_dominance: int = 3,
        rng_seed: Optional[int] = None,
    ):
        self.prior: Dict[str, List[Tuple[ActionSignature, float]]] = {}
        self.posterior: Dict[str, Counter] = defaultdict(Counter)
        self.prior_weight = prior_weight
        self.min_obs_for_posterior_dominance = min_obs_for_posterior_dominance
        self.rng = random.Random(rng_seed)
        if prior_path:
            self._load_prior(prior_path)
        # Stats
        self.observation_count = 0
        self.bucket_lookups = 0
        self.fallback_count = 0

    def _load_prior(self, path: str) -> None:
        with open(path) as f:
            data = json.load(f)
        for bk, sigs in data.items():
            self.prior[bk] = [(_sig_from_dict(s["sig"]), float(s.get("weight", 1.0))) for s in sigs]

    def observe(
        self, turn: int, our_mp: float, opp_mp: float, recent_breaches: int, sig: ActionSignature
    ) -> None:
        bk = bucket_key(turn, opp_mp, our_mp, recent_breaches)
        self.posterior[bk][sig] += 1
        self.observation_count += 1

    def stats(self) -> Dict[str, int]:
        return {
            "prior_buckets": len(self.prior),
            "posterior_buckets": len(self.posterior),
            "observations": self.observation_count,
            "lookups": self.bucket_lookups,
            "fallbacks": self.fallback_count,
        }

    def sample(
        self,
        game_state,
        *,
        our_mp: float,
        opp_mp: float,
        recent_breaches: int,
        k: int = 8,
        opp_player: int = 2,
        config=None,
    ) -> List[ActionPlan]:
        """Return up to k affordable plans in descending weight order."""
        turn = int(getattr(game_state, "turn_number", 0))
        bk = bucket_key(turn, opp_mp, our_mp, recent_breaches)
        self.bucket_lookups += 1

        # Build legal-tile filter for top edge
        def legal_filter(x: int, y: int) -> bool:
            if not game_state.game_map.in_arena_bounds([x, y]):
                return False
            return not game_state.contains_stationary_unit([x, y])

        # Frequencies and stress cases can describe the same action. Merge
        # their weights before truncating so the shortlist keeps distinct modes.
        ranked = Counter()
        for sig, weight in self._sigs_for_bucket(bk):
            ranked[sig] += weight
        ranked[ActionSignature()] += 0.5
        for unit, fields, weight in (
            (SCOUT_IDX, "scout", 0.4),
            (DEMOLISHER_IDX, "demo", 0.3),
        ):
            count = int(opp_mp // cost_for_idx(config, unit))
            if count < 1:
                continue
            for bucket in ("center", "R_corner", "L_corner", "R_mid", "L_mid"):
                sig = ActionSignature(**{fields + "_count": count, fields + "_launcher": bucket})
                ranked[sig] += 0.8 if unit == SCOUT_IDX and bucket == "center" else weight

        out = []
        for sig, _ in ranked.most_common():
            if len(out) >= k:
                break
            if self._sig_mp_cost(sig, config) > opp_mp + 1e-6:
                continue
            plan = materialize_signature(
                sig, opp_player, self.rng, legal_filter, mp_budget=opp_mp, config=config
            )
            if not sig.is_empty() and not plan.has_mobiles():
                continue
            out.append(plan)
        return out

    def _sigs_for_bucket(self, bk: str) -> List[Tuple[ActionSignature, float]]:
        """Downweight historical counts after three in-game observations."""
        observations = self.posterior.get(bk, Counter())
        weight = self.prior_weight
        if sum(observations.values()) >= self.min_obs_for_posterior_dominance:
            weight *= 0.2
        historical = [(sig, w * weight) for sig, w in self.prior.get(bk, [])]
        return historical + list(observations.items())

    def _sig_mp_cost(self, sig: ActionSignature, config) -> float:
        if config is None:
            scout_cost, demo_cost, int_cost = 1.0, 3.0, 1.0
        else:
            scout_cost = cost_for_idx(config, SCOUT_IDX)
            demo_cost = cost_for_idx(config, DEMOLISHER_IDX)
            int_cost = cost_for_idx(config, INTERCEPTOR_IDX)
        return sig.scout_count * scout_cost + sig.demo_count * demo_cost + sig.int_count * int_cost


# ---------------------------------------------------------------------------
# Frame-aggregator — translate per-frame events into a per-turn signature
# ---------------------------------------------------------------------------


@dataclass
class TurnObserver:
    """Accumulate opp-spawn events from on_action_frame into a signature.

    Reset at the start of each turn (via reset()), feed each action_frame's
    spawn events via consume(), then read the final signature with snapshot().
    """

    self_player_id: int = 1  # action-frame convention (1=us, 2=opp)
    scout_spawns: List[Tuple[int, int]] = field(default_factory=list)
    demo_spawns: List[Tuple[int, int]] = field(default_factory=list)
    int_spawns: List[Tuple[int, int]] = field(default_factory=list)

    def reset(self):
        self.scout_spawns = []
        self.demo_spawns = []
        self.int_spawns = []

    def consume(self, frame: Dict[str, Any]) -> None:
        """Consume one action-frame JSON dict (already json.loads'd)."""
        opp = 2 if self.self_player_id == 1 else 1
        events = frame.get("events", {}) or {}
        for sp in events.get("spawn", []) or []:
            if not sp or len(sp) < 4:
                continue
            loc, utype, _uid, owner = sp[:4]
            if int(owner) != opp:
                continue
            try:
                x, y = int(loc[0]), int(loc[1])
            except Exception:
                continue
            ut = int(utype)
            if ut == SCOUT_IDX:
                self.scout_spawns.append((x, y))
            elif ut == DEMOLISHER_IDX:
                self.demo_spawns.append((x, y))
            elif ut == INTERCEPTOR_IDX:
                self.int_spawns.append((x, y))

    def snapshot(self) -> ActionSignature:
        """Return the per-turn signature aggregated so far."""

        def primary_launcher(spawns: List[Tuple[int, int]]) -> Optional[str]:
            if not spawns:
                return None
            buckets = Counter(_x_to_launcher_bucket(x) for x, _ in spawns)
            return buckets.most_common(1)[0][0]

        return ActionSignature(
            scout_count=len(self.scout_spawns),
            demo_count=len(self.demo_spawns),
            int_count=len(self.int_spawns),
            scout_launcher=primary_launcher(self.scout_spawns),
            demo_launcher=primary_launcher(self.demo_spawns),
            int_launcher=primary_launcher(self.int_spawns),
        )


__all__ = [
    "OpponentModel",
    "ActionSignature",
    "TurnObserver",
    "bucket_key",
    "materialize_signature",
    "LAUNCHER_BUCKETS",
    "TOP_LEFT_EDGE",
    "TOP_RIGHT_EDGE",
]

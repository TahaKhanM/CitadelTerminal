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

from ..sim.map import ARENA
from .constants import DEMOLISHER_IDX, INTERCEPTOR_IDX, MOBILE_IDXS, SCOUT_IDX, cost_for_idx
from .plan import SPAWN_TILES, ActionPlan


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


# Keep observation and sampling on the same partition of all 28 launch sites.
LAUNCHER_BUCKETS: dict[str, list[tuple[int, int]]] = {}
for x, y in sorted(SPAWN_TILES[2]):
    LAUNCHER_BUCKETS.setdefault(_x_to_launcher_bucket(x), []).append((x, y))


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


@dataclass(frozen=True)
class ActionSignature:
    scout_count: int = 0
    demo_count: int = 0
    int_count: int = 0
    scout_launcher: str | None = None
    demo_launcher: str | None = None
    int_launcher: str | None = None

    def as_tuple(self) -> tuple:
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


def materialize_signature(
    sig: ActionSignature,
    opp_player: int,
    rng: random.Random,
    legal_filter=None,
    mp_budget: float = 1e9,
    *,
    config,
) -> ActionPlan:
    """Place affordable units on free edge tiles in the requested region."""
    plan = ActionPlan(name=f"opp:{sig.as_tuple()}")
    for idx, count, bucket in (
        (SCOUT_IDX, sig.scout_count, sig.scout_launcher),
        (DEMOLISHER_IDX, sig.demo_count, sig.demo_launcher),
        (INTERCEPTOR_IDX, sig.int_count, sig.int_launcher),
    ):
        if not count or not bucket:
            continue
        tiles = LAUNCHER_BUCKETS[bucket]
        if opp_player == 1:
            tiles = [(x, ARENA - 1 - y) for x, y in tiles]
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
    """Combine the historical counts with observations made before the current turn."""

    def __init__(
        self,
        prior_path: str | None = None,
        prior_weight: float = 1.0,
        min_obs_for_posterior_dominance: int = 3,
        rng_seed: int | None = None,
    ):
        self.prior: dict[str, list[tuple[ActionSignature, float]]] = {}
        self.posterior: dict[str, Counter] = defaultdict(Counter)
        self.prior_weight = prior_weight
        self.min_obs_for_posterior_dominance = min_obs_for_posterior_dominance
        self.rng = random.Random(rng_seed)
        if prior_path:
            self._load_prior(prior_path)
        self.observation_count = 0
        self.bucket_lookups = 0

    def _load_prior(self, path: str) -> None:
        with open(path) as f:
            data = json.load(f)
        for bk, sigs in data.items():
            self.prior[bk] = [
                (ActionSignature(**s["sig"]), float(s.get("weight", 1.0))) for s in sigs
            ]

    def observe(
        self, turn: int, our_mp: float, opp_mp: float, recent_breaches: int, sig: ActionSignature
    ) -> None:
        bk = bucket_key(turn, opp_mp, our_mp, recent_breaches)
        self.posterior[bk][sig] += 1
        self.observation_count += 1

    def stats(self) -> dict[str, int]:
        return {
            "prior_buckets": len(self.prior),
            "posterior_buckets": len(self.posterior),
            "observations": self.observation_count,
            "lookups": self.bucket_lookups,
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
        config,
    ) -> list[ActionPlan]:
        """Return up to k affordable plans in descending weight order."""
        bk = bucket_key(game_state.turn_number, opp_mp, our_mp, recent_breaches)
        self.bucket_lookups += 1

        def legal_filter(x: int, y: int) -> bool:
            return not game_state.contains_stationary_unit((x, y))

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

    def _sigs_for_bucket(self, bk: str) -> list[tuple[ActionSignature, float]]:
        """Downweight historical counts after three in-game observations."""
        observations = self.posterior.get(bk, Counter())
        weight = self.prior_weight
        if sum(observations.values()) >= self.min_obs_for_posterior_dominance:
            weight *= 0.2
        historical = [(sig, w * weight) for sig, w in self.prior.get(bk, [])]
        return historical + list(observations.items())

    @staticmethod
    def _sig_mp_cost(sig: ActionSignature, config) -> float:
        return (
            sig.scout_count * cost_for_idx(config, SCOUT_IDX)
            + sig.demo_count * cost_for_idx(config, DEMOLISHER_IDX)
            + sig.int_count * cost_for_idx(config, INTERCEPTOR_IDX)
        )


def mobile_spawns(frame: dict, player: int):
    """Yield (x, y, unit type) for one player's mobile deployments."""
    events = frame.get("events")
    if not isinstance(events, dict) or not isinstance(events.get("spawn"), list):
        return
    for spawn in events["spawn"]:
        try:
            location, unit, _, owner = spawn[:4]
            unit = int(unit)
            if int(owner) != player or unit not in MOBILE_IDXS:
                continue
            x, y = int(location[0]), int(location[1])
        except (TypeError, IndexError, ValueError, KeyError):
            continue
        yield x, y, unit


@dataclass
class TurnObserver:
    """Record counts and the most frequent launch region for each mobile type."""

    self_player_id: int = 1
    launches: dict[int, Counter] = field(default_factory=lambda: defaultdict(Counter))

    def reset(self):
        self.launches.clear()

    def consume(self, frame: dict) -> None:
        for x, _, unit in mobile_spawns(frame, 3 - self.self_player_id):
            self.launches[unit][_x_to_launcher_bucket(x)] += 1

    def snapshot(self) -> ActionSignature:
        def summarize(unit):
            counts = self.launches[unit]
            return counts.total(), max(counts, key=counts.get) if counts else None

        scouts, scout_region = summarize(SCOUT_IDX)
        demos, demo_region = summarize(DEMOLISHER_IDX)
        interceptors, interceptor_region = summarize(INTERCEPTOR_IDX)
        return ActionSignature(
            scouts, demos, interceptors, scout_region, demo_region, interceptor_region
        )

"""Screen plans cheaply, then compare finalists on a common set of scenarios."""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .constants import (
    MP_RES,
    SCOUT_IDX,
    cost_for_idx,
)
from .enumerator import enumerate_plans
from .funnel_detector import plan_attacks_zone
from .opponent_model import (
    ActionSignature,
    OpponentModel,
    materialize_signature,
)
from .plan import (
    ActionPlan,
    apply_to_state_dict,
)
from .sim_eval import (
    _bridge_or_pysim,
    _default_config_path,
    _get_sim_rs,
)
from .state_adapter import adapt_game_state
from .value import evaluate
from .viability_probe import (
    probe_offense_viability,
)

# Penalty per point of sample standard deviation in the second pass.
VARIANCE_LAMBDA = 0.1


@dataclass
class SearchTelemetry:
    candidates_total: int = 0
    candidates_evaluated_phase1: int = 0
    candidates_evaluated_phase2: int = 0
    sims_run: int = 0
    wall_clock_s: float = 0.0
    used_depth2: bool = False
    deadline_hit_phase: int = 0
    top_n: List[Tuple[str, float, float]] = field(default_factory=list)
    best_plan_name: str = ""
    best_score: float = 0.0
    funnel_target: Optional[str] = None
    opp_samples_after_filter_phase1: int = 0
    opp_samples_after_filter_phase2: int = 0


@dataclass
class SearchResult:
    best_plan: ActionPlan
    telemetry: SearchTelemetry


def _run_sim(state_dict: Dict[str, Any], config_path: str) -> Dict[str, Any]:
    sim_rs = _get_sim_rs()
    if sim_rs is not None:
        return sim_rs.simulate_action_phase_py(state_dict, config_path)
    return _bridge_or_pysim(state_dict, config_path)


def _fast_copy_state(s: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "turn": s["turn"],
        "p1": dict(s["p1"]),
        "p2": dict(s["p2"]),
        "structures": [{**ss, "xy": list(ss["xy"])} for ss in s["structures"]],
        "mobiles": [
            {**mm, "xy": list(mm["xy"]), "spawn_xy": list(mm.get("spawn_xy", mm["xy"]))}
            for mm in s["mobiles"]
        ],
    }


def _apply_plan(plan: ActionPlan, state_dict: Dict[str, Any], my_player: int, config) -> int:
    return apply_to_state_dict(
        plan, state_dict, my_player=my_player, config=config, deduct_resources=True
    )


def _next_deploy_state(post_state, config):
    """Apply resource decay and income once, before either player spends."""
    sd = _fast_copy_state(post_state)
    sd["turn"] += 1
    resources = config.get("resources", {})
    ramp = resources.get("roundStartBitRamp", 5)
    interval = resources.get("turnIntervalForBitSchedule", 5)
    growth = max(0, (sd["turn"] + 1 - ramp) // interval + 1)
    mp_income = resources.get("bitsPerRound", 1) + growth * resources.get("bitGrowthRate", 1)
    for key in ("p1", "p2"):
        player = sd[key]
        mp = player["mp"] * (1 - resources.get("bitDecayPerRound", 0.25))
        player["sp"] = round(player["sp"] + resources.get("coresPerRound", 4), 1)
        player["mp"] = min(resources.get("maxBits", 150), round(round(mp, 1) + mp_income, 1))
    return sd


def _project_next_turn(
    post_state, response: ActionPlan | ActionSignature, config, my_player: int, config_path: str
):
    """Repeat the leading response at its observed launch sites, subject to MP."""
    sd = _next_deploy_state(post_state, config)
    opp_player = 3 - my_player
    if isinstance(response, ActionSignature):
        occupied = {tuple(s["xy"]) for s in sd["structures"]}
        response = materialize_signature(
            response,
            opp_player,
            random.Random(0),
            legal_filter=lambda x, y: (x, y) not in occupied,
            mp_budget=sd[f"p{opp_player}"]["mp"],
            config=config,
        )
    _apply_plan(response, sd, my_player=opp_player, config=config)
    scout_cost = cost_for_idx(config, SCOUT_IDX)
    count = int(sd[f"p{my_player}"]["mp"] // scout_cost)
    if count >= 6:
        quick = ActionPlan(name="d2:cheap_scout")
        quick.add_mobile(SCOUT_IDX, 14, 0 if my_player == 1 else 27, count)
        _apply_plan(quick, sd, my_player=my_player, config=config)
    return _run_sim(sd, config_path)


def search(
    game_state,
    config,
    opp_model: OpponentModel,
    *,
    time_budget_s: float = 8.0,
    k_opp: int = 4,
    k_opp_phase1: int = 3,
    phase2_top_n: int = 30,
    do_depth2: bool = True,
    depth2_top_n: int = 3,
    max_plans: int = 3000,
    recent_breaches: Sequence[Tuple[int, int]] = (),
    funnel_target: Optional[str] = None,
    config_path: Optional[str] = None,
    debug_log=None,
) -> SearchResult:
    """Keep the last comparable scores when a rollout fails or time runs out."""
    t0 = time.monotonic()
    tel = SearchTelemetry()
    tel.funnel_target = funnel_target
    deadline = t0 + time_budget_s
    config_path = config_path or _default_config_path()

    if debug_log is None:

        def debug_log(_message):
            pass

    base_state = adapt_game_state(game_state, my_player=1, turn=int(game_state.turn_number))
    candidates = enumerate_plans(
        game_state,
        config,
        recent_breaches=recent_breaches,
        max_plans=max_plans,
        funnel_target=funnel_target,
    )
    tel.candidates_total = len(candidates)
    if not candidates:
        raise RuntimeError("search produced no feasible candidates")

    # Probe each unique layout once. A failed probe is unknown, not a
    # successful crossing, and should contribute no viability penalty.
    defense_probes = {}
    for cand in candidates:
        layout = tuple((op.kind, op.unit_idx, op.xy) for op in cand.structure_ops())
        if layout not in defense_probes:
            if time.monotonic() >= deadline:
                break
            try:
                defense_probes[layout] = probe_offense_viability(
                    base_state, cand, config, lambda state: _run_sim(state, config_path)
                )
                tel.sims_run += 1
            except Exception as exc:
                debug_log(f"[search] viability probe failed for {cand.name}: {exc!r}")
                defense_probes[layout] = None
        cand.defense_viability = defense_probes[layout]

    our_mp = float(game_state.get_resource(MP_RES, 0))
    opp_mp = float(game_state.get_resource(MP_RES, 1))
    opp_samples_phase1 = opp_model.sample(
        game_state,
        our_mp=our_mp,
        opp_mp=opp_mp,
        recent_breaches=len(recent_breaches),
        k=k_opp_phase1,
        opp_player=2,
        config=config,
    )
    opp_samples_phase2 = opp_model.sample(
        game_state,
        our_mp=our_mp,
        opp_mp=opp_mp,
        recent_breaches=len(recent_breaches),
        k=k_opp,
        opp_player=2,
        config=config,
    )

    # If no sample attacks the specified zone, keep the original set.
    if funnel_target:
        filtered_p1 = [s for s in opp_samples_phase1 if plan_attacks_zone(s, funnel_target)]
        filtered_p2 = [s for s in opp_samples_phase2 if plan_attacks_zone(s, funnel_target)]
        if filtered_p1:
            opp_samples_phase1 = filtered_p1
        if filtered_p2:
            opp_samples_phase2 = filtered_p2
        debug_log(
            f"[search] funnel={funnel_target} "
            f"opp_filtered p1={len(opp_samples_phase1)} "
            f"p2={len(opp_samples_phase2)}"
        )
    tel.opp_samples_after_filter_phase1 = len(opp_samples_phase1)
    tel.opp_samples_after_filter_phase2 = len(opp_samples_phase2)

    def rollout(cand, response):
        state = _fast_copy_state(base_state)
        _apply_plan(cand, state, my_player=1, config=config)
        _apply_plan(response, state, my_player=2, config=config)
        post = _run_sim(state, config_path)
        tel.sims_run += 1
        return post

    def utility(cand, before, after):
        return evaluate(
            after, my_player=1, pre_state_dict=before, defense_viability=cand.defense_viability
        )

    def rank(plans, responses, phase):
        scored = []
        if not responses:
            return scored
        for cand in plans:
            values = []
            for response in responses:
                if time.monotonic() >= deadline:
                    tel.deadline_hit_phase = phase
                    return scored
                try:
                    value = utility(cand, base_state, rollout(cand, response))
                    if not math.isfinite(value):
                        raise ValueError("non-finite score")
                    values.append(value)
                except Exception as exc:
                    debug_log(f"[search] phase {phase} failed for {cand.name}: {exc!r}")
                    break
            else:
                # Only compare candidates evaluated on every response in this pass.
                score = sum(values) / len(values)
                if phase == 2 and len(values) > 1:
                    variance = sum((v - score) ** 2 for v in values) / (len(values) - 1)
                    score -= VARIANCE_LAMBDA * math.sqrt(variance)
                scored.append((score, cand))
        return scored

    phase1 = rank(candidates, opp_samples_phase1, 1)
    tel.candidates_evaluated_phase1 = len(phase1)
    if not phase1:
        raise RuntimeError("search produced no successfully simulated candidate")
    phase1.sort(key=lambda pair: -pair[0])
    shortlist = [plan for _, plan in phase1[:phase2_top_n]]
    phase2 = rank(shortlist, opp_samples_phase2, 2) if not tel.deadline_hit_phase else []
    tel.candidates_evaluated_phase2 = len(phase2)
    final_scores = sorted(phase2, key=lambda pair: -pair[0]) if phase2 else phase1

    # Compare two-turn scores only within the same set of finalists. If a
    # continuation is interrupted, retain the complete one-turn ranking.
    finalists = final_scores[:depth2_top_n]
    if do_depth2 and phase2 and finalists and not tel.deadline_hit_phase:
        extended = []
        response = opp_samples_phase2[0]
        for score, cand in finalists:
            if time.monotonic() >= deadline:
                tel.deadline_hit_phase = 3
                break
            try:
                post = rollout(cand, response)
                if min(post["p1"]["hp"], post["p2"]["hp"]) <= 0:
                    extended.append((score, cand))
                    continue
                if time.monotonic() >= deadline:
                    tel.deadline_hit_phase = 3
                    break
                after = _project_next_turn(post, response, config, 1, config_path)
                tel.sims_run += 1
                projected = utility(cand, _next_deploy_state(post, config), after)
                if not math.isfinite(projected):
                    raise ValueError("non-finite projected score")
                extended.append((0.6 * score + 0.4 * projected, cand))
            except Exception as exc:
                debug_log(f"[search] projection failed for {cand.name}: {exc!r}")
                break
        else:
            tel.used_depth2 = True
            final_scores = sorted(extended, key=lambda pair: -pair[0])

    best_score, best_plan = final_scores[0]

    tel.wall_clock_s = time.monotonic() - t0
    tel.best_plan_name = best_plan.name
    tel.best_score = best_score
    tel.top_n = [(p.name, score, score - best_score) for score, p in final_scores[:5]]
    return SearchResult(best_plan=best_plan, telemetry=tel)


__all__ = [
    "search",
    "SearchResult",
    "SearchTelemetry",
]

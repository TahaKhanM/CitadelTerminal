"""Screen plans cheaply, then compare finalists on a common set of scenarios."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from ..sim.pysim import _round01
from .constants import MP_RES, SCOUT_IDX, cost_for_idx
from .enumerator import enumerate_plans
from .funnel_detector import plan_attacks_zone
from .opponent_model import OpponentModel
from .plan import ActionPlan, apply_to_state_dict
from .sim_eval import CONFIG_PATH, simulate
from .state_adapter import adapt_game_state, copy_state
from .value import evaluate
from .viability_probe import probe_offense_viability

# Penalty per point of sample standard deviation in the second pass.
STDDEV_PENALTY = 0.1


@dataclass
class SearchTelemetry:
    candidates_total: int = 0
    candidates_evaluated_phase1: int = 0
    candidates_evaluated_phase2: int = 0
    sims_run: int = 0
    wall_clock_s: float = 0.0
    used_depth2: bool = False
    deadline_hit_phase: int = 0
    best_score: float = 0.0


@dataclass
class SearchResult:
    best_plan: ActionPlan
    telemetry: SearchTelemetry


def _next_deploy_state(post_state, config):
    """Apply resource decay and income once, before either player spends."""
    sd = copy_state(post_state)
    sd["turn"] += 1
    resources = config["resources"]
    # The engine pays at the end of the current turn. Turn 4 funds turn 5.
    elapsed = sd["turn"] - resources["roundStartBitRamp"]
    income_steps = max(0, elapsed // resources["turnIntervalForBitSchedule"] + 1)
    cap_steps = max(0, elapsed // resources["turnIntervalForBitCapSchedule"] + 1)
    income = resources["bitsPerRound"] + income_steps * resources["bitGrowthRate"]
    cap = resources["maxBits"] + cap_steps * resources["bitRampBitCapGrowthRate"]
    retention = np.float32(1) - np.float32(resources["bitDecayPerRound"])
    for key in ("p1", "p2"):
        player = sd[key]
        # Java rounds separately after decay and after the deposit.
        retained = _round01(np.float32(player["mp"]) * retention)
        player["sp"] = float(_round01(player["sp"] + resources["coresPerRound"]))
        player["mp"] = float(_round01(min(cap, retained + income)))
    return sd


def _project_deployment(deploy_state, response: ActionPlan, config):
    """Repeat the leading response at its observed launch sites, subject to MP."""
    sd = copy_state(deploy_state)
    next_uid = apply_to_state_dict(response, sd, my_player=2, config=config)
    scout_cost = cost_for_idx(config, SCOUT_IDX)
    count = int(sd["p1"]["mp"] // scout_cost)
    if count >= 6:
        quick = ActionPlan(name="d2:cheap_scout")
        quick.add_mobile(SCOUT_IDX, 14, 0, count)
        apply_to_state_dict(quick, sd, 1, config, next_uid_seed=next_uid)
    return sd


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
    recent_breaches: Sequence[tuple[int, int]] = (),
    funnel_target: str | None = None,
    config_path: str = CONFIG_PATH,
    debug_log=logging.warning,
) -> SearchResult:
    """Keep the last comparable scores when a rollout fails or time runs out."""
    t0 = time.monotonic()
    tel = SearchTelemetry()
    deadline = t0 + time_budget_s

    def simulate_turn(state):
        post = simulate(state, config_path)
        tel.sims_run += 1
        return post

    base_state = adapt_game_state(game_state)
    candidates = enumerate_plans(
        game_state,
        config,
        base_state=base_state,
        simulate_turn=simulate_turn,
        recent_breaches=recent_breaches,
        max_plans=max_plans,
        funnel_target=funnel_target,
    )
    tel.candidates_total = len(candidates)
    if not candidates:
        raise RuntimeError("search produced no feasible candidates")

    # Reuse the scout probe for every attack on the same layout.
    # A failed probe gives no evidence for a penalty.
    defense_probes = {}
    for cand in candidates:
        layout = tuple(cand.structure_ops())
        if layout not in defense_probes:
            if time.monotonic() >= deadline:
                break
            try:
                defense_probes[layout] = probe_offense_viability(
                    base_state, cand, config, simulate_turn
                )
            except Exception as exc:
                debug_log(f"[search] viability probe failed for {cand.name}: {exc!r}")
                defense_probes[layout] = None
        cand.defense_viability = defense_probes[layout]

    our_mp = float(game_state.get_resource(MP_RES, 0))
    opp_mp = float(game_state.get_resource(MP_RES, 1))

    def responses(count):
        samples = opp_model.sample(
            game_state,
            our_mp=our_mp,
            opp_mp=opp_mp,
            recent_breaches=len(recent_breaches),
            k=count,
            opp_player=2,
            config=config,
        )
        if funnel_target:
            focused = [plan for plan in samples if plan_attacks_zone(plan, funnel_target)]
            if focused:
                return focused
        return samples

    opp_samples_phase1 = responses(k_opp_phase1)
    opp_samples_phase2 = responses(k_opp)

    def rollout(cand, response):
        state = copy_state(base_state)
        next_uid = apply_to_state_dict(cand, state, 1, config)
        apply_to_state_dict(response, state, 2, config, next_uid_seed=next_uid)
        return simulate_turn(state)

    def utility(cand, before, after):
        return evaluate(
            after, config=config, pre_state_dict=before, defense_viability=cand.defense_viability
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
                    score -= STDDEV_PENALTY * math.sqrt(variance)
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
                deploy = _next_deploy_state(post, config)
                after = simulate_turn(_project_deployment(deploy, response, config))
                projected = utility(cand, deploy, after)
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
    tel.best_score = best_score
    return SearchResult(best_plan=best_plan, telemetry=tel)

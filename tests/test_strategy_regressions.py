"""Check deployment, observation and search against the engine protocol."""

import json
import random
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

import agent.policy.search as search_module
import agent.policy.sim_eval as sim_eval
from agent import gamelib
from agent.algo_strategy import AlgoStrategy, _TurnTimeout
from agent.policy.enumerator import _build_defense_plan
from agent.policy.opponent_model import (
    ActionSignature,
    OpponentModel,
    bucket_key,
    materialize_signature,
)
from agent.policy.plan import ActionPlan, apply_to_game_state, apply_to_state_dict
from agent.policy.state_adapter import adapt_game_state
from agent.policy.value import _structure_value_per_side

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "agent/data/game-configs.json").read_text())


def empty_state():
    return {
        "turn": 3,
        "p1": {"hp": 40, "sp": 8, "mp": 6},
        "p2": {"hp": 40, "sp": 8, "mp": 6},
        "mobiles": [],
        "structures": [],
    }


def deploy_frame():
    return {
        "turnInfo": [0, 3, -1, 1],
        "p1Stats": [40, 8, 6, 0],
        "p2Stats": [40, 4, 2, 0],
        "p1Units": [[] for _ in range(8)],
        "p2Units": [[] for _ in range(8)],
    }


class StrategyTests(unittest.TestCase):
    def test_candidate_mutations_leave_parent_state_unchanged(self):
        state = empty_state()
        state["structures"].append({"xy": [4, 10]})
        state["mobiles"].append({"xy": [6, 9], "spawn_xy": [6, 7]})
        before = deepcopy(state)
        child = search_module.copy_state(state)
        child["structures"][0]["xy"][0] = 9
        child["mobiles"][0]["xy"][0] = 9
        child["mobiles"][0]["spawn_xy"][0] = 9
        child["p1"]["sp"] = child["p2"]["sp"] = 0
        self.assertEqual(state, before)

    def test_removal_penalty_is_local_and_order_independent(self):
        units = CONFIG["unitInformation"].copy()
        units[2] = {**units[2], "startHealth": 120}
        config = {**CONFIG, "unitInformation": units}
        normal = {"player": 1, "type_idx": 2, "hp": 60, "upgraded": False}
        removed = {"player": 1, "type_idx": 0, "hp": 60, "upgraded": False, "turn_start_removal": 1}
        for structures in ([normal, removed], [removed, normal]):
            self.assertEqual(
                _structure_value_per_side({"structures": structures}, 1, config), 2 + 0.75
            )

    def test_previous_action_phase_updates_once_with_pretrade_resources(self):
        bot = AlgoStrategy()
        bot.opp_model = OpponentModel()

        def turn(n, our_mp=7, opp_mp=9):
            frame = deploy_frame()
            frame["turnInfo"][1] = n
            frame["p1Stats"][2], frame["p2Stats"][2] = our_mp, opp_mp
            return gamelib.GameState(CONFIG, json.dumps(frame))

        bot._begin_turn_observation(turn(0))
        bot.on_action_frame(
            json.dumps({"turnInfo": [1, 0, 0], "events": {"spawn": [[[13, 27], 3, "100", 2]]}})
        )
        self.assertEqual(bot.opp_model.observation_count, 0)
        bot._begin_turn_observation(turn(1, 20, 30))
        self.assertEqual(bot.opp_model.observation_count, 1)
        recorded = bot.opp_model.posterior[bucket_key(0, 9, 7, 0)]
        self.assertEqual(sum(recorded.values()), 1)
        self.assertEqual(next(iter(recorded)).scout_count, 1)
        bot._begin_turn_observation(turn(1, 20, 30))
        self.assertEqual(bot.opp_model.observation_count, 1)
        bot._begin_turn_observation(turn(2))
        self.assertEqual(bot.opp_model.observation_count, 2)
        self.assertEqual(bot.opp_model.posterior[bucket_key(1, 30, 20, 0)][ActionSignature()], 1)

    def test_depth2_resource_ramp_matches_recorded_engine_boundary(self):
        for previous, expected in [(3, 1), (4, 2), (8, 2), (9, 3)]:
            state = empty_state()
            state["turn"] = previous
            state["p1"].update(sp=0, mp=0)
            state["p2"]["mp"] = 3.0
            result = search_module._next_deploy_state(state, CONFIG)
            self.assertEqual(result["p1"]["mp"], expected)
            self.assertEqual(result["p1"]["sp"], 4)
            self.assertAlmostEqual(result["p2"]["mp"], 2.3 + expected, places=5)

    def test_deployments_use_opposite_edges_and_account_for_resources(self):
        for player, xy in [(1, (13, 0)), (2, (14, 27))]:
            state = empty_state()
            attack = ActionPlan("scout")
            attack.add_mobile(3, *xy, 1)
            apply_to_state_dict(attack, state, player, CONFIG)
            result = sim_eval.simulate_python(state)
            self.assertEqual(result[f"p{player}"]["mp"], 5)
            self.assertEqual(result[f"p{player}"]["sp"], 9)
            self.assertEqual(result[f"p{3 - player}"]["hp"], 39)
            self.assertEqual(state[f"p{3 - player}"]["hp"], 40)

    def test_new_wall_blocks_launch_and_uses_its_actual_upgrade_price(self):
        game = gamelib.GameState(CONFIG, json.dumps(deploy_frame()))
        state = adapt_game_state(game)
        plan = _build_defense_plan("wall", [(0, 13, 0)], game, CONFIG, 3, upgrades=[(13, 0)])
        self.assertEqual(plan.sp_cost, 3)
        plan.add_mobile(3, 13, 0)
        plan.add_struct(0, 0, 0)  # Outside the diamond.
        plan.add_struct(0, 13, 14)  # Opposing half.
        apply_to_state_dict(plan, state, 1, CONFIG)
        apply_to_game_state(plan, game, CONFIG)
        self.assertFalse(state["mobiles"])
        self.assertEqual(state["p1"], {"hp": 40, "sp": 5, "mp": 6})
        self.assertEqual(adapt_game_state(game)["p1"], state["p1"])

    def test_upgrade_preserves_absolute_damage_and_resets_removal(self):
        frame = deploy_frame()
        frame["p1Units"][0] = [[13, 4, 30, "7"]]
        frame["p1Units"][6] = [[13, 4, 1, "7"]]
        game = gamelib.GameState(CONFIG, json.dumps(frame))
        state = adapt_game_state(game)
        plan = ActionPlan("upgrade")
        plan.add_upgrade(13, 4)
        apply_to_state_dict(plan, state, 1, CONFIG)
        apply_to_game_state(plan, game, CONFIG)
        wall = state["structures"][0]
        self.assertEqual(wall["hp"], 170)
        self.assertIsNone(wall["turn_start_removal"])
        self.assertNotEqual(wall["uid"], "7")
        live = game.contains_stationary_unit((13, 4))
        self.assertEqual(live.health, wall["hp"])
        self.assertFalse(live.pending_removal)
        self.assertIsNone(live.turn_start_removal)
        self.assertEqual(game.get_resource(game.SP), state["p1"]["sp"])

    def test_deploy_snapshot_preserves_order_and_pending_refunds(self):
        frame = deploy_frame()
        frame["p1Units"][0] = [[13, 1, 60, "8"]]
        frame["p1Units"][6] = [[13, 1, 0, "8"]]
        frame["p2Units"][0] = [[14, 26, 60, "3"]]
        state = adapt_game_state(gamelib.GameState(CONFIG, json.dumps(frame)))
        self.assertEqual([s["uid"] for s in state["structures"]], ["3", "8"])
        self.assertEqual(state["structures"][1]["turn_start_removal"], 1)
        post = sim_eval.simulate_python(state)
        self.assertEqual([s["uid"] for s in post["structures"]], ["3"])
        self.assertAlmostEqual(post["p1"]["sp"], 8.9, places=5)
        if sim_eval.native_simulator(sim_eval.CONFIG_PATH):
            native = sim_eval.simulate(state)
            self.assertEqual(post["p1"], native["p1"])
            self.assertEqual([s["uid"] for s in native["structures"]], ["3"])

    def test_opponent_does_not_spawn_through_a_full_region(self):
        sig = ActionSignature(scout_count=3, scout_launcher="center")
        plan = materialize_signature(sig, 2, random.Random(1), lambda x, y: False, config=CONFIG)
        self.assertFalse(plan.has_mobiles())
        self.assertEqual(plan.mp_cost, 0)

    def test_mixed_response_survives_second_turn(self):
        plan = ActionPlan("mixed")
        plan.add_mobile(4, 0, 14)
        plan.add_mobile(5, 27, 14)
        state = search_module._project_deployment(empty_state(), plan, CONFIG)
        launches = [(m["type_idx"], m["xy"]) for m in state["mobiles"] if m["player"] == 2]
        self.assertEqual(launches, [(4, [0, 14]), (5, [27, 14])])

    def _search(self, simulate, *, depth2=False):
        # On an open board the scout wins against a passive reply.
        game = gamelib.GameState(CONFIG, json.dumps(deploy_frame()))
        scout, reply = ActionPlan("scout"), ActionPlan("counter")
        scout.add_mobile(3, 13, 0)
        reply.add_mobile(3, 14, 27)

        class Opponent:
            def sample(self, game, *, k, **kwargs):
                return [ActionPlan("pass"), reply][:k]

        plans = [scout, ActionPlan("save")]
        with (
            patch.object(search_module, "enumerate_plans", return_value=plans),
            patch.object(search_module, "simulate", simulate),
        ):
            return search_module.search(
                game,
                CONFIG,
                Opponent(),
                k_opp_phase1=1,
                k_opp=2,
                do_depth2=depth2,
                debug_log=lambda _: None,
            )

    def test_failed_response_cannot_make_a_partial_mean_win(self):
        def simulate(state, path):
            if {unit["player"] for unit in state["mobiles"]} == {1, 2}:
                raise ValueError("failed scout against counter")
            return sim_eval.simulate(state, path)

        self.assertEqual(self._search(simulate).best_plan.name, "save")

    def test_partial_projection_keeps_complete_ranking(self):
        def simulate(state, path):
            if state["turn"] == 4 and state["p2"]["hp"] == 40:
                raise ValueError("failed second turn after saving")
            return sim_eval.simulate(state, path)

        baseline = self._search(sim_eval.simulate)
        self.assertTrue(self._search(sim_eval.simulate, depth2=True).telemetry.used_depth2)
        result = self._search(simulate, depth2=True)
        self.assertEqual(result.best_plan.name, "scout")
        self.assertFalse(result.telemetry.used_depth2)
        self.assertEqual(result.telemetry.best_score, baseline.telemetry.best_score)

    def test_watchdog_escapes_candidate_error_handlers(self):
        with self.assertRaises(_TurnTimeout):
            self._search(Mock(side_effect=_TurnTimeout()))

    def test_native_interface_rejects_bad_input_without_aborting(self):
        native = sim_eval.native_simulator(sim_eval.CONFIG_PATH)
        if not native:
            self.skipTest("native extension unavailable")
        simulate = native.simulate
        state = empty_state()
        with self.assertRaises(KeyError):
            simulate({**state, "p1": {}})
        for xy in ([], [0, 0], [2], [2, 3, 4]):
            state["structures"] = [
                {"uid": "2", "hp": 60, "xy": xy, "type_idx": 0, "upgraded": False, "player": 1}
            ]
            with self.assertRaises((ValueError, TypeError)):
                simulate(state)

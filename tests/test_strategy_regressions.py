"""Run separately per variant to isolate their intentionally vendored modules."""

import json
import os
import random
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
ALGO = ROOT / "algos" / os.environ.get("ALGO_UNDER_TEST", "smart_oracle_F2")
sys.path.insert(0, str(ALGO))
import gamelib
import oracle_core.search as search_module
import oracle_core.sim_eval as sim_eval
from algo_strategy import AlgoStrategy, _TurnTimeout
from oracle_core.opponent_model import (
    ActionSignature,
    OpponentModel,
    bucket_key,
    materialize_signature,
)
from oracle_core.plan import ActionPlan, apply_to_state_dict, compute_costs
from oracle_core.sim_eval import _python_fallback_sim
from oracle_core.state_adapter import adapt_game_state
from oracle_core.value import _structure_value_per_side

CONFIG = json.loads((ROOT / "configs/competition-game-configs.json").read_text())


def empty_state():
    return {
        "turn": 3,
        "p1": {"hp": 40, "sp": 8, "mp": 6},
        "p2": {"hp": 40, "sp": 8, "mp": 6},
        "mobiles": [],
        "structures": [],
    }


class StrategyTests(unittest.TestCase):
    def test_candidate_mutations_leave_parent_state_unchanged(self):
        state = empty_state()
        state["structures"].append({"xy": [4, 10]})
        state["mobiles"].append({"xy": [6, 9], "spawn_xy": [6, 7]})
        child = search_module._fast_copy_state(state)
        self.assertEqual(child, state)
        for group, field in (("structures", "xy"), ("mobiles", "xy"), ("mobiles", "spawn_xy")):
            self.assertIsNot(child[group][0][field], state[group][0][field])
        for side in ("p1", "p2"):
            self.assertIsNot(child[side], state[side])

    def test_removal_penalty_is_local_and_order_independent(self):
        normal = {"player": 1, "type_idx": 2, "hp": 60, "upgraded": False}
        removed = {"player": 1, "type_idx": 0, "hp": 60, "upgraded": False, "turn_start_removal": 1}
        for structures in ([normal, removed], [removed, normal]):
            self.assertEqual(_structure_value_per_side({"structures": structures}, 1), 4 + 0.75)

    def test_previous_action_phase_updates_once_with_pretrade_resources(self):
        bot = AlgoStrategy()
        bot.opp_model = OpponentModel()

        def turn(n, our_mp=7, opp_mp=9):
            return SimpleNamespace(
                turn_number=n, get_resource=lambda resource, player=0: opp_mp if player else our_mp
            )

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
        cfg = json.loads((ROOT / "configs/competition-game-configs.json").read_text())
        for previous, expected in [(2, 1), (3, 2), (7, 2), (8, 3)]:
            state = {
                "turn": previous,
                "p1": {"hp": 40, "sp": 0, "mp": 0},
                "p2": {"hp": 40, "sp": 0, "mp": 0},
                "structures": [],
                "mobiles": [],
            }
            with patch.object(search_module, "_run_sim", side_effect=lambda state, path: state):
                result = search_module._project_next_turn(
                    state, ActionSignature(), cfg, 1, "unused"
                )
            self.assertEqual(result["p1"]["mp"], expected)
            self.assertEqual(result["p1"]["sp"], 4)

    def test_rust_source_namespace_is_not_a_native_backend(self):
        with (
            patch.dict(sys.modules, {"sim_rs": ModuleType("sim_rs")}),
            patch.object(sim_eval, "_SIM_RS_TRIED", False),
            patch.object(sim_eval, "_SIM_RS", None),
            patch("platform.system", return_value="Darwin"),
        ):
            self.assertIsNone(sim_eval._get_sim_rs())

    def test_failed_simulation_does_not_return_identity(self):
        with self.assertRaisesRegex(RuntimeError, "simulation failed"):
            _python_fallback_sim({}, "/missing/config.json")

    def test_deployments_use_opposite_edges_and_account_for_resources(self):
        for player, position in [(1, [13, 0]), (2, [14, 27])]:
            state = empty_state()
            result = sim_eval.evaluate_action_phase(
                state, [("PI", position)], [], my_player=player, use_rust=False
            )
            self.assertEqual(result["delta_mp_self"], 1)
            self.assertEqual(result["delta_sp_self"], 1)
            self.assertEqual(result["delta_hp_opp"], 1)
            self.assertEqual(result["breaches_self"], 1)
            self.assertEqual(result["breaches_opp"], 0)
            self.assertEqual(state, empty_state())

    def test_new_wall_blocks_launch_and_uses_its_actual_upgrade_price(self):
        state = empty_state()
        plan = ActionPlan("wall and mobile")
        plan.add_struct(0, 13, 0)
        plan.add_upgrade(13, 0)
        plan.add_mobile(3, 13, 0)
        self.assertEqual(compute_costs(plan, CONFIG), (3, 1))
        apply_to_state_dict(plan, state, 1, CONFIG)
        self.assertFalse(state["mobiles"])
        self.assertEqual(state["p1"], {"hp": 40, "sp": 5, "mp": 6})

    def test_upgrade_preserves_absolute_damage_and_resets_removal(self):
        state = empty_state()
        state["structures"] = [
            {
                "uid": "7",
                "xy": [13, 4],
                "hp": 30,
                "type_idx": 0,
                "upgraded": False,
                "player": 1,
                "turn_start_removal": 2,
            }
        ]
        plan = ActionPlan("upgrade")
        plan.add_upgrade(13, 4)
        apply_to_state_dict(plan, state, 1, CONFIG)
        wall = state["structures"][0]
        self.assertEqual(wall["hp"], 170)
        self.assertIsNone(wall["turn_start_removal"])
        self.assertNotEqual(wall["uid"], "7")

    def test_deploy_snapshot_preserves_order_and_pending_refunds(self):
        frame = {
            "turnInfo": [0, 3, -1, 1],
            "p1Stats": [40, 8, 1, 0],
            "p2Stats": [40, 4, 2, 0],
            "p1Units": [[] for _ in range(8)],
            "p2Units": [[] for _ in range(8)],
        }
        frame["p1Units"][0] = [[13, 1, 60, "8"]]
        frame["p1Units"][6] = [[13, 1, 0, "8"]]
        frame["p2Units"][0] = [[14, 26, 60, "3"]]
        state = adapt_game_state(gamelib.GameState(CONFIG, json.dumps(frame)))
        self.assertEqual([s["uid"] for s in state["structures"]], ["3", "8"])
        self.assertEqual(state["structures"][1]["turn_start_removal"], 1)
        post = _python_fallback_sim(state, sim_eval._default_config_path())
        self.assertEqual([s["uid"] for s in post["structures"]], ["3"])
        self.assertAlmostEqual(post["p1"]["sp"], 8.9, places=5)
        if sim_eval.sim_rs_available():
            native = sim_eval._get_sim_rs().simulate_action_phase_py(
                state, sim_eval._default_config_path()
            )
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
        with patch.object(search_module, "_run_sim", side_effect=lambda state, path: state):
            state = search_module._project_next_turn(empty_state(), plan, CONFIG, 1, "unused")
        launches = [(m["type_idx"], m["xy"]) for m in state["mobiles"] if m["player"] == 2]
        self.assertEqual(launches, [(4, [0, 14]), (5, [27, 14])])

    def _controlled_search(self, scores, **kwargs):
        game = SimpleNamespace(turn_number=3, get_resource=lambda *args: 6)
        model = Mock()
        model.sample.side_effect = [[ActionPlan("base")], [ActionPlan("hold"), ActionPlan("rush")]]
        plans = [ActionPlan("A"), ActionPlan("B")]
        with (
            patch.object(search_module, "adapt_game_state", return_value=empty_state()),
            patch.object(search_module, "enumerate_plans", return_value=plans),
            patch.object(search_module, "probe_offense_viability", return_value=5, create=True),
            patch.object(search_module, "_run_sim", side_effect=lambda state, path: state),
            patch.object(search_module, "evaluate", side_effect=scores),
        ):
            return search_module.search(game, CONFIG, model, **kwargs)

    def test_failed_response_cannot_make_a_partial_mean_win(self):
        result = self._controlled_search([10, 5, 6, 6, 100, ValueError("invalid")], do_depth2=False)
        self.assertEqual(result.best_plan.name, "A")
        self.assertEqual(result.telemetry.candidates_evaluated_phase2, 1)

    def test_partial_projection_keeps_complete_ranking(self):
        result = self._controlled_search([10, 5, 6, 6, 4, 4, -100, ValueError("invalid")])
        self.assertEqual(result.best_plan.name, "A")
        self.assertFalse(result.telemetry.used_depth2)
        self.assertEqual(result.telemetry.best_score, 6)

    def test_watchdog_escapes_candidate_error_handlers(self):
        with self.assertRaises(_TurnTimeout):
            self._controlled_search([_TurnTimeout()])

    def test_native_interface_rejects_bad_input_without_aborting(self):
        if not sim_eval.sim_rs_available():
            self.skipTest("native extension unavailable")
        simulate = sim_eval._get_sim_rs().simulate_action_phase_py
        state = empty_state()
        with self.assertRaises(KeyError):
            simulate({**state, "p1": {}}, sim_eval._default_config_path())
        for xy in ([], [0, 0], [2], [2, 3, 4]):
            state["structures"] = [
                {"uid": "2", "hp": 60, "xy": xy, "type_idx": 0, "upgraded": False, "player": 1}
            ]
            with self.assertRaises((ValueError, TypeError)):
                simulate(state, sim_eval._default_config_path())


if __name__ == "__main__":
    unittest.main()

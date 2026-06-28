import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tools import evaluate, match_runner


def read_replay(*frames):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "match.replay"
        path.write_text("\n".join(map(json.dumps, frames)))
        return match_runner.replay_outcome(path)


class EvaluationTests(unittest.TestCase):
    def test_sides_and_ties(self):
        games = [
            {"game_id": 1, "winner": "p1"},
            {"game_id": 2, "winner": "tie"},
            {"game_id": 3, "winner": "p2"},
            {"game_id": 4, "winner": "p1"},
        ]
        result = match_runner.summarize_results(games, 2)
        self.assertEqual((result["a_wins"], result["b_wins"], result["ties"]), (2, 1, 1))
        self.assertEqual(result["a_rate"], 0.5)

    def test_only_completed_games_contribute_to_rates(self):
        win = {"game_id": 1, "winner": "p1", "p1_hp": 40, "p2_hp": 40}
        failure = {"game_id": 2, "error": "timeout"}
        for first, rate in [(win, 1), ({"game_id": 1, "error": "exit"}, None)]:
            with patch.object(evaluate, "run_series", return_value=[first, failure]):
                row = evaluate.evaluate_matchup(Path("A"), Path("B"), 1, Path("."), 1, 1)
            self.assertFalse(row["complete"])
            self.assertEqual(row["losses"], 0)
            self.assertIsNone(row["wr_algo_as_p2"])
            self.assertIsNone(row["mirror_balance_flag"])
            self.assertEqual(row["win_rate"], rate)
            self.assertEqual(row["wilson_ci"] is None, rate is None)

    def test_nonzero_engine_exit_invalidates_an_apparent_win(self):
        def failed_engine(command, *, cwd, **kwargs):
            final = {"turnInfo": [2], "p1Stats": [40], "p2Stats": [0], "endStats": {"winner": 1}}
            (cwd / "replays/game.replay").write_text(json.dumps(final))
            process = Mock(returncode=1)
            process.communicate.return_value = ("", "engine crashed")
            return process

        with tempfile.TemporaryDirectory() as output, patch("subprocess.Popen", failed_engine):
            result = match_runner.run_one_match(("a", "b", output, 1, 1))
            self.assertEqual(result["returncode"], 1)
            self.assertIn("error", result)
            self.assertNotIn("winner", result)

    def test_match_ids_must_cover_both_sides_once(self):
        one = {"game_id": 1, "winner": "p1"}
        partial = match_runner.summarize_results([one], 1)
        self.assertFalse(partial["complete"])
        self.assertEqual(partial["errors"], 1)
        with self.assertRaises(ValueError):
            match_runner.summarize_results([one, one], 1)
        with self.assertRaises(ValueError):
            match_runner.summarize_results([{"game_id": 1, "winner": "other"}], 1)

    def test_wilson_boundaries(self):
        self.assertEqual(match_runner.wilson_interval(0, 0), (0, 1))
        low, high = match_runner.wilson_interval(12, 12)
        self.assertAlmostEqual(low, 0.7575, places=3)
        self.assertAlmostEqual(high, 1)

    def test_replay_requires_a_clean_finish(self):
        final = {"turnInfo": [2], "p1Stats": [40], "p2Stats": [30], "endStats": {"winner": 1}}
        for change in [
            {"turnInfo": [1, 4, 0]},
            {"p1Stats": [float("nan")]},
            {"endStats": {"winner": 1, "player2": {"crashed": True}}},
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                read_replay(final | change)

    def test_engine_decides_ties_and_times_come_from_first_action_frames(self):
        result = read_replay(
            {"turnInfo": [0, 0, -1], "p1Stats": [40, 8, 1, 0]},
            {"turnInfo": [1, 0, 0], "p1Stats": [40, 8, 0, 12]},
            {"turnInfo": [1, 0, 1], "p1Stats": [40, 8, 0, 12]},
            {"turnInfo": [0, 1, -1], "p1Stats": [40, 8, 1, 12]},
            {"turnInfo": [1, 1, 0], "p1Stats": [40, 8, 0, 23]},
            {"turnInfo": [2, 1, 2], "p1Stats": [40], "p2Stats": [40], "endStats": {"winner": 2}},
        )
        self.assertEqual(result["winner"], "p2")
        self.assertEqual(result["turn_times_ms"]["p1"], {0: 12, 1: 23})
        self.assertEqual(result["turns"], 2)

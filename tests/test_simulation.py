"""Small, deterministic tests of the replay comparison rules."""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "algos/athena"))
from sim import validate
from sim.config import SimConfig
from sim.pysim import _round01, system_attack
from sim.state import Mobile, PlayerStats, SimState, Structure


class SimulationTests(unittest.TestCase):
    def test_turret_event_order_across_sides(self):
        # The older turret belongs to P2. Grouping by player reverses the
        # first two events, even when all final health values still agree.
        p2 = Structure((13, 14), 2, False, np.float32(60), "5", 2)
        p1 = Structure((14, 13), 2, False, np.float32(60), "6", 1)
        scouts = [
            Mobile((13, 13), 3, np.float32(15), np.float32(0), "7", 1, (13, 0), 0),
            Mobile((14, 14), 3, np.float32(15), np.float32(0), "8", 2, (14, 27), 2),
        ]
        state = SimState(
            3, {p2.xy: p2, p1.xy: p1}, scouts, PlayerStats(40, 8, 0), PlayerStats(40, 8, 0)
        )
        events = []
        system_attack(state, SimConfig.load(), events)
        order = [event["attacker_uid"] for event in events if event["type"] == "attack"]
        self.assertEqual(order[:2], ["5", "6"])

    def test_java_rounding_on_half_tenths(self):
        self.assertEqual(_round01(0.25), np.float32(0.3))
        self.assertEqual(_round01(-0.25), np.float32(-0.2))

    def test_two_mismatches_in_one_frame_count_once(self):
        difference = validate.FrameDiff(
            "test", 2, 1, {"event_damage": ([], [1]), "p1_mobiles": ([], [1])}
        )
        stats = {"total_turns": 2, "total_frames": 200, "frame_count_mismatches": 0}
        with patch.object(validate, "validate_replay_full", return_value=([difference], stats)):
            report = validate.validate_corpus_full(ROOT, SimConfig.load(), paths=[Path("test")])
        self.assertEqual(report["cascade_frames"], 1)
        with redirect_stdout(io.StringIO()):
            report["timing"]["sims_per_s"] = 100
            self.assertTrue(validate._print_phase1b_report(report))
            report["columns"]["event_attack"]["nonzero_frames"] = 1
            self.assertFalse(validate._print_phase1b_report(report))

    def test_missing_corpus_cannot_pass(self):
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()):
            report = validate.validate_corpus_full(Path(d), SimConfig.load())
            self.assertFalse(validate._print_phase1b_report(report))

    def test_standalone_agents_have_matching_simulators(self):
        for module in ("config", "map", "pathfinder", "proximity", "pysim", "state"):
            reference = (ROOT / "algos/athena/sim" / f"{module}.py").read_bytes()
            for agent in ("smart_oracle_F2", "oracle_pure"):
                copy = ROOT / "algos" / agent / "vendored_sim" / f"{module}.py"
                with self.subTest(module=module, agent=agent):
                    self.assertEqual(reference, copy.read_bytes())


if __name__ == "__main__":
    unittest.main()

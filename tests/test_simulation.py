"""Frame ordering, Java rounding and replay mismatch reporting."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np

from agent.sim.config import SimConfig
from agent.sim.pysim import _round01, system_attack
from agent.sim.state import Mobile, PlayerStats, SimState, Structure
from tools import validate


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

    def test_unordered_events_still_compare_coordinates_and_duplicates(self):
        first = [[13, 8], [14, 8], 3.0, 1, "5", "6", 1]
        other = [[13, 8], [15, 8], 3.0, 1, "5", "7", 1]
        moved = [[13, 8], [14, 9], *first[2:]]
        self.assertTrue(validate._cmp_event_lists([first, other], [other, first], "shield"))
        self.assertFalse(validate._cmp_event_lists([first], [moved], "shield"))
        self.assertFalse(validate._cmp_event_lists([first], [first, first], "shield"))

    def test_java_rounding_on_half_tenths(self):
        self.assertEqual(_round01(0.25), np.float32(0.3))
        self.assertEqual(_round01(-0.25), np.float32(-0.2))

    def test_two_mismatches_in_one_frame_count_once(self):
        # A turn without deployments ends after a single action frame.
        def empty_frame(info):
            return {
                "turnInfo": info,
                "p1Stats": [40, 8, 1],
                "p2Stats": [40, 8, 1],
                "p1Units": [[] for _ in range(8)],
                "p2Units": [[] for _ in range(8)],
            }

        deploy = empty_frame([0, 0, -1, 0])
        frame = empty_frame([1, 0, 0, 1])
        frame["events"] = {"damage": [[[13, 0], 1, 3, "1", 1]]}
        frame["p1Units"][3].append([13, 0, 14, "1"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.replay"
            path.write_text(json.dumps(deploy) + "\n" + json.dumps(frame))
            report = validate.validate_corpus([path], SimConfig.load())
        for column in ("event_damage", "p1_mobiles"):
            self.assertEqual(report["columns"][column]["nonzero_frames"], 1)
        self.assertEqual(report["cascade_frames"], 1)
        with redirect_stdout(io.StringIO()):
            self.assertFalse(validate.print_report(report))

    def test_missing_corpus_cannot_pass(self):
        with redirect_stdout(io.StringIO()):
            report = validate.validate_corpus([], SimConfig.load())
            self.assertFalse(validate.print_report(report))

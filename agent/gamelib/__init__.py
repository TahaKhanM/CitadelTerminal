"""Terminal's line protocol, adapted from the Correlation One starter kit."""

import json
import sys

from .game_map import GameMap, GameUnit
from .game_state import GameState

__all__ = ["AlgoCore", "GameMap", "GameState", "GameUnit", "debug_write"]


def debug_write(*msg):
    # Only the two order arrays belong on stdout.
    print(*msg, sep=", ", file=sys.stderr, flush=True)


class AlgoCore:
    def __init__(self):
        self.config = None

    def on_game_start(self, config):
        self.config = config

    def on_turn(self, game_state):
        raise NotImplementedError

    def on_action_frame(self, frame):
        pass

    def start(self):
        for line in sys.stdin:
            if not line.strip():
                continue
            state = json.loads(line)
            if "turnInfo" not in state:
                self.on_game_start(state)
                continue
            phase = int(state["turnInfo"][0])
            if phase == 0:
                self.on_turn(line)
            elif phase == 1:
                self.on_action_frame(line)
            elif phase == 2:
                break
            else:
                raise ValueError(f"Unknown turn phase {phase}")

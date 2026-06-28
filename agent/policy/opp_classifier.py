"""Recognise concentrated launches over a rolling ten-turn window."""

from collections import Counter, deque

from .opponent_model import mobile_spawns

ARCHETYPE_SINGLE = "single_archetype"
ARCHETYPE_MULTI = "multi_archetype"
WINDOW_TURNS = 10
MIN_SPAWN_TURNS = 4
MIN_SPAWN_EVENTS = 8
CONCENTRATION_HIGH = 0.6
CONCENTRATION_LOW = 0.4
TYPES_MULTI_MIN = 3


class OpponentClassifier:
    def __init__(self, self_player_id: int = 1):
        self.opp_player_id = 3 - self_player_id
        self.window = deque(maxlen=WINDOW_TURNS)
        self._current = []

    def consume_frame(self, frame: dict) -> None:
        self._current.extend(mobile_spawns(frame, self.opp_player_id))

    def advance_turn(self) -> None:
        # Empty turns also age the observations.
        self.window.append(self._current)
        self._current = []

    def classify(self) -> str | None:
        if sum(bool(turn) for turn in self.window) < MIN_SPAWN_TURNS:
            return None
        launches = Counter()
        unit_types = set()
        for turn in self.window:
            for x, y, unit in turn:
                launches[x, y] += 1
                unit_types.add(unit)
        if launches.total() < MIN_SPAWN_EVENTS:
            return None
        share = max(launches.values()) / launches.total()
        if share >= CONCENTRATION_HIGH:
            return ARCHETYPE_SINGLE
        if share <= CONCENTRATION_LOW and len(unit_types) >= TYPES_MULTI_MIN:
            return ARCHETYPE_MULTI
        return None

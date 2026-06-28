"""Correlation One's starter policy, using the same game library as F2."""

import json
import random
from sys import maxsize

from agent import gamelib


class AlgoStrategy(gamelib.AlgoCore):
    def __init__(self):
        super().__init__()
        seed = random.randrange(maxsize)
        random.seed(seed)
        gamelib.debug_write(f"Random seed: {seed}")
        self.breaches = []

    def on_game_start(self, config):
        self.config = config
        self.wall, self.support, self.turret, self.scout, self.demo, self.interceptor = (
            u["shorthand"] for u in config["unitInformation"][:6]
        )

    def on_turn(self, turn_state):
        state = gamelib.GameState(self.config, turn_state)
        state.attempt_spawn(self.turret, [[0, 13], [27, 13], [8, 11], [19, 11], [13, 11], [14, 11]])
        walls = [[8, 12], [19, 12]]
        state.attempt_spawn(self.wall, walls)
        state.attempt_upgrade(walls)
        for x, y in self.breaches:
            state.attempt_spawn(self.turret, [x, y + 1])

        if state.turn_number < 5:
            self.stall(state)
        elif self.front_count(state) > 10:
            # A row of walls keeps demolishers in range of the opposing front.
            for x in range(27, 5, -1):
                state.attempt_spawn(self.wall, [x, 11])
            state.attempt_spawn(self.demo, [24, 10], 1000)
        else:
            if state.turn_number % 2:
                spawn = min(([13, 0], [14, 0]), key=lambda xy: self.exposure(state, xy))
                state.attempt_spawn(self.scout, spawn, 1000)
            state.attempt_spawn(self.support, [[13, 2], [14, 2], [13, 3], [14, 3]])
        state.submit_turn()

    def stall(self, state):
        board = state.game_map
        locations = [
            xy
            for edge in (board.BOTTOM_LEFT, board.BOTTOM_RIGHT)
            for xy in board.get_edge_locations(edge)
            if not state.contains_stationary_unit(xy)
        ]
        if locations:
            for _ in range(state.number_affordable(self.interceptor)):
                state.attempt_spawn(self.interceptor, random.choice(locations))

    @staticmethod
    def front_count(state):
        return sum(
            unit.player_index == 1 and unit.stationary
            for (x, y), units in state.game_map.cells.items()
            if y in (14, 15)
            for unit in units
        )

    @staticmethod
    def exposure(state, spawn):
        # The starter values every hit equally, even from upgraded turrets.
        return sum(len(state.get_attackers(tile, 0)) for tile in state.find_path_to_edge(spawn))

    def on_action_frame(self, frame):
        for breach in json.loads(frame)["events"]["breach"]:
            if breach[4] != 1:
                self.breaches.append(breach[0])


if __name__ == "__main__":
    AlgoStrategy().start()

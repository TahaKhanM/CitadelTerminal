"""Parse one deployment frame and queue the two command lists the engine expects."""

import json
import math

from ..sim.map import ARENA, HALF, spawn_tile_target_edge
from .game_map import GameMap, GameUnit


def _locations(locations):
    if locations and isinstance(locations[0], int):
        return [locations]
    return locations


class GameState:
    SP, MP = 0, 1
    ARENA_SIZE, HALF_ARENA = ARENA, HALF

    def __init__(self, config, serialized_string):
        self.config = config
        self.game_map = GameMap(config)
        self._build_stack = []
        self._deploy_stack = []
        self._specs = {u["shorthand"]: u for u in config["unitInformation"]}
        self._remove, self._upgrade = (u["shorthand"] for u in config["unitInformation"][6:8])
        state = json.loads(serialized_string)
        self.turn_number = int(state["turnInfo"][1])
        self.my_health, self.enemy_health = float(state["p1Stats"][0]), float(state["p2Stats"][0])
        self._resources = [list(map(float, state[key][1:3])) for key in ("p1Stats", "p2Stats")]
        for player, key in enumerate(("p1Units", "p2Units")):
            self._read_units(state[key], player)

    def _read_units(self, groups, player):
        for spec, units in zip(self.config["unitInformation"][:6], groups):
            for x, y, health, *extra in units:
                x, y = int(x), int(y)
                unit = GameUnit(spec["shorthand"], self.config, player, float(health), x, y)
                unit.unit_id = extra[0] if extra else None
                self.game_map[x, y].append(unit)

        # Resolve upgrades first. They can change how long removal takes.
        if len(groups) > 7:
            for x, y, *_ in groups[7]:
                if unit := self.contains_stationary_unit((int(x), int(y))):
                    unit.upgrade()
        if len(groups) > 6:
            for x, y, remaining, *_ in groups[6]:
                if unit := self.contains_stationary_unit((int(x), int(y))):
                    delay = int(unit.spec.get("turnsRequiredToRemove", 2))
                    unit.pending_removal = True
                    unit.turn_start_removal = self.turn_number - delay + int(float(remaining))

    def submit_turn(self):
        print(json.dumps(self._build_stack), json.dumps(self._deploy_stack), sep="\n", flush=True)

    def get_resource(self, resource_type, player_index=0):
        return self._resources[player_index][resource_type]

    def get_resources(self, player_index=0):
        return self._resources[player_index].copy()

    def type_cost(self, unit_type, upgrade=False):
        spec = self._specs[unit_type]
        changes = spec.get("upgrade", {}) if upgrade else {}
        return [changes.get(key, spec.get(key, 0)) for key in ("cost1", "cost2")]

    def number_affordable(self, unit_type):
        costs = self.type_cost(unit_type)
        return min(
            (math.floor(have / cost) for have, cost in zip(self._resources[0], costs) if cost > 0),
            default=0,
        )

    def _spend(self, costs):
        if any(have < cost for have, cost in zip(self._resources[0], costs)):
            return False
        for i, cost in enumerate(costs):
            self._resources[0][i] -= cost
        return True

    def contains_stationary_unit(self, location):
        if not self.game_map.in_arena_bounds(location):
            return False
        return next((u for u in self.game_map[location] if u.stationary), False)

    def can_spawn(self, unit_type, location, num=1):
        x, y = location
        if y >= HALF or not self.game_map.in_arena_bounds(location):
            return False
        if num < 1 or num > self.number_affordable(unit_type):
            return False
        if self._specs[unit_type]["unitCategory"] == 0:
            return num == 1 and not self.game_map[location]
        return (x + y == HALF - 1 or x - y == HALF) and not self.contains_stationary_unit(location)

    def attempt_spawn(self, unit_type, locations, num=1):
        spawned = 0
        costs = self.type_cost(unit_type)
        for x, y in _locations(locations):
            for _ in range(num):
                if not self.can_spawn(unit_type, (x, y)) or not self._spend(costs):
                    break
                unit = GameUnit(unit_type, self.config, 0, None, x, y)
                self.game_map[x, y].append(unit)
                commands = self._build_stack if unit.stationary else self._deploy_stack
                commands.append((unit_type, x, y))
                spawned += 1
        return spawned

    def _friendly_structures(self, locations):
        for x, y in _locations(locations):
            unit = self.contains_stationary_unit((x, y))
            if unit and unit.player_index == 0:
                yield unit

    def attempt_remove(self, locations):
        removed = 0
        for unit in self._friendly_structures(locations):
            if unit.pending_removal:
                continue
            self._build_stack.append((self._remove, unit.x, unit.y))
            unit.pending_removal = True
            unit.turn_start_removal = self.turn_number
            removed += 1
        return removed

    def attempt_upgrade(self, locations):
        upgraded = 0
        for unit in self._friendly_structures(locations):
            if unit.upgraded or "upgrade" not in unit.spec:
                continue
            if self._spend(self.type_cost(unit.unit_type, upgrade=True)):
                damage = unit.max_health - unit.health
                unit.upgrade()
                unit.health = unit.max_health - damage
                unit.turn_start_removal = None
                unit.pending_removal = False
                self._build_stack.append((self._upgrade, unit.x, unit.y))
                upgraded += 1
        return upgraded

    def find_path_to_edge(self, start_location, target_edge=None):
        if self.contains_stationary_unit(start_location):
            return []
        if target_edge is None:
            target_edge = spawn_tile_target_edge(start_location)
        return self.game_map.path_to_edge(start_location, target_edge)

    def get_attackers(self, location, player_index):
        return [
            unit
            for pos, units in self.game_map.cells.items()
            for unit in units
            if unit.player_index != player_index
            and (unit.damage_i or unit.damage_f)
            and math.dist(pos, location) <= unit.spec.get("attackRange", 0)
        ]

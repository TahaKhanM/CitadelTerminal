"""The board during deployment. A cell holds one structure or several mobiles."""

from collections import deque

from ..sim.map import (
    ARENA,
    EDGE_BOTTOM_LEFT,
    EDGE_BOTTOM_RIGHT,
    EDGE_TOP_LEFT,
    EDGE_TOP_RIGHT,
    HALF,
    edge_tiles,
    on_diamond,
)


class GameUnit:
    def __init__(self, unit_type, config, player_index=None, health=None, x=-1, y=-1):
        self.unit_type = unit_type
        self.player_index = player_index
        self.x, self.y = x, y
        self.unit_id = None
        self.turn_start_removal = None
        self.upgraded = False
        self.pending_removal = False
        self.spec = next(u for u in config["unitInformation"] if u["shorthand"] == unit_type)
        self.stationary = self.spec["unitCategory"] == 0
        self.health = self.spec["startHealth"] if health is None else health

    def upgrade(self):
        if self.upgraded or "upgrade" not in self.spec:
            return
        upgrade = self.spec["upgrade"]
        self.spec = {**self.spec, **upgrade}
        self.upgraded = True

    @property
    def max_health(self):
        return self.spec["startHealth"]

    @property
    def damage_i(self):
        return self.spec.get("attackDamageWalker", 0)

    @property
    def damage_f(self):
        return self.spec.get("attackDamageTower", 0)


class GameMap:
    ARENA_SIZE, HALF_ARENA = ARENA, HALF
    TOP_LEFT, TOP_RIGHT = EDGE_TOP_LEFT, EDGE_TOP_RIGHT
    BOTTOM_LEFT, BOTTOM_RIGHT = EDGE_BOTTOM_LEFT, EDGE_BOTTOM_RIGHT

    def __init__(self, config):
        self.config = config
        self.cells = {(x, y): [] for y in range(ARENA) for x in range(ARENA) if on_diamond(x, y)}

    def __getitem__(self, location):
        return self.cells[tuple(location)]

    def __iter__(self):
        return (list(pos) for pos in self.cells)

    @staticmethod
    def in_arena_bounds(location):
        return on_diamond(*location)

    @staticmethod
    def get_edge_locations(edge):
        tiles = edge_tiles(edge)
        # The starter orders each edge from the centre outwards.
        if edge in (EDGE_TOP_LEFT, EDGE_TOP_RIGHT):
            tiles.reverse()
        return [list(tile) for tile in tiles]

    def path_to_edge(self, start, edge):
        """Reproduce the starter's route estimate for choosing a spawn point."""
        start = tuple(start)
        targets = set(edge_tiles(edge))
        dx = 1 if edge in (EDGE_TOP_RIGHT, EDGE_BOTTOM_RIGHT) else -1
        dy = 1 if edge in (EDGE_TOP_RIGHT, EDGE_TOP_LEFT) else -1

        def neighbours(pos):
            x, y = pos
            for tile in ((x, y + 1), (x, y - 1), (x + 1, y), (x - 1, y)):
                if tile in self.cells and not any(u.stationary for u in self.cells[tile]):
                    yield tile

        def distances(origins):
            distance = {pos: 0 for pos in origins}
            queue = deque(distance)
            while queue:
                pos = queue.popleft()
                for tile in neighbours(pos):
                    if tile not in distance:
                        distance[tile] = distance[pos] + 1
                        queue.append(tile)
            return distance

        # If walls cut off the entire edge, head for the most advanced reachable tile.
        distance = distances(pos for pos in targets if not any(u.stationary for u in self[pos]))
        if start not in distance:
            reachable = distances([start])
            best = max(reachable, key=lambda p: (dy * p[1], dx * p[0]))
            distance = distances([best])

        path = [list(start)]
        pos = start
        vertical = True
        while distance[pos]:
            # Alternate axes when two equally short routes are available.
            def priority(tile):
                return distance[tile], (tile[0] == pos[0]) != vertical, -dy * tile[1], -dx * tile[0]

            nxt = min(neighbours(pos), key=priority)
            vertical = nxt[0] != pos[0]
            pos = nxt
            path.append(list(pos))
        return path

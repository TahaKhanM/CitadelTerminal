"""Incremental distance fields, one per target edge.

An open tile has a known route. An invalid tile needs a search before its
distance can be used. Keep the engine's neighbour order when resolving ties.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence

Tile = tuple[int, int]
_INVALID, _OPEN, _WALL = range(3)
_SPAWNED, _HORIZONTAL, _VERTICAL = range(3)
_LEFT, _RIGHT, _DOWN, _UP = 1, 2, 4, 8
# A search records the direction back to each parent. The return pass visits
# parents in a different order from the outward search.
_NEIGHBORS = ((1, 0, _LEFT), (-1, 0, _RIGHT), (0, 1, _DOWN), (0, -1, _UP))
_PARENTS = ((_LEFT, -1, 0), (_UP, 0, 1), (_RIGHT, 1, 0), (_DOWN, 0, -1))
_PERFECT = 0x7FFFFFFF


class PathFinder:
    """Cache shortest routes to one edge and handle disconnected areas."""

    def __init__(
        self,
        dimension: int,
        direction: Tile,
        walls: Sequence[Tile],
        perfect: Sequence[Tile],
    ):
        self._dimension = dimension
        self._size = dimension * dimension
        self._direction = direction
        self._perfect_list = list(perfect)
        self._status = bytearray(self._size)
        self._pathlength = [0] * self._size
        self._idealness_arr = [_PERFECT] * self._size
        self._perfect_lookup = bytearray(self._size)
        self.board_invalid = True

        half = dimension // 2
        for y in range(dimension):
            inset = max(half - 1 - y, y - half)
            for x in range(inset):
                self._status[self._index(x, y)] = _WALL
                self._status[self._index(dimension - x - 1, y)] = _WALL
        for x, y in perfect:
            idx = self._index(x, y)
            self._perfect_lookup[idx] = True
            self._status[idx] = _OPEN
        for x, y in walls:
            self._status[self._index(x, y)] = _WALL

    def _index(self, x: int, y: int) -> int:
        # The corner at index zero doubles as the off-board wall.
        if 0 <= x < self._dimension and 0 <= y < self._dimension:
            return y * self._dimension + x
        return 0

    def _idealness(self, x: int, y: int) -> int:
        """If the edge is unreachable, maximise progress in y, then x."""
        if self._perfect_lookup[self._index(x, y)]:
            return _PERFECT
        dx, dy = self._direction
        x_id = x if dx == 1 else self._dimension - x - 1
        y_id = y if dy == 1 else self._dimension - y - 1
        return (y_id << 16) | x_id

    def _min_distance(self, goal: int, x: int, y: int) -> int:
        if goal == _PERFECT:
            return min(abs(tx - x) + abs(ty - y) for tx, ty in self._perfect_list)
        # Java decodes a reflected coordinate as dimension - id, one past
        # the inverse of the encoding above. This affects which paths it prunes.
        tx, ty = goal & 0xFFFF, goal >> 16
        if self._direction[0] != 1:
            tx = self._dimension - tx
        if self._direction[1] != 1:
            ty = self._dimension - ty
        return abs(tx - x) + abs(ty - y)

    def put(self, target_x: int, target_y: int) -> None:
        """Invalidate routes that depended on the newly blocked tile."""
        idx = self._index(target_x, target_y)
        if self._status[idx] == _WALL:
            return
        self._status[idx] = _WALL
        queue = deque()
        seen = bytearray(self._size)
        for dx, dy, _ in _NEIGHBORS:
            x, y = target_x + dx, target_y + dy
            if self._status[self._index(x, y)] == _OPEN:
                queue.append((x, y))
        while queue:
            x, y = queue.popleft()
            idx = self._index(x, y)
            distance = self._pathlength[idx]
            if self._status[idx] == _OPEN and distance == 0:
                continue
            # Any neighbour one step closer can sustain the old route.
            for dx, dy, _ in _NEIGHBORS:
                other = self._index(x + dx, y + dy)
                if self._status[other] == _OPEN and self._pathlength[other] == distance - 1:
                    break
            else:
                self._status[idx] = _INVALID
                for dx, dy, _ in _NEIGHBORS:
                    other = self._index(x + dx, y + dy)
                    if self._status[other] == _OPEN and not seen[other]:
                        seen[other] = True
                        queue.append((x + dx, y + dy))

    def remove(self, target_x: int, target_y: int) -> None:
        """Removing a wall can shorten any route. Keep only edge distances."""
        idx = self._index(target_x, target_y)
        if self._status[idx] != _WALL:
            return
        if self._perfect_lookup[idx]:
            self._status[idx] = _OPEN
            self._pathlength[idx] = 0
            self._idealness_arr[idx] = _PERFECT
        else:
            self._status[idx] = _INVALID
        if not self.board_invalid:
            self.board_invalid = True
            for i, status in enumerate(self._status):
                if status == _OPEN and not self._perfect_lookup[i]:
                    self._status[i] = _INVALID

    def _search(self, start: Tile):
        """Find the nearest known routes or, if cut off, the best reachable tile."""
        parents = bytearray(self._size)
        visited = [-1] * self._size
        visited[self._index(*start)] = 0
        frontier = [start]
        distance = 0
        best_length = None
        goal = -1
        remaining = 0
        endpoints = []
        while frontier:
            following = []
            for x, y in frontier:
                idx = self._index(x, y)
                if self._status[idx] == _OPEN:
                    length = self._pathlength[idx] + distance
                    if best_length is None or length < best_length:
                        best_length = length
                        goal = self._idealness_arr[idx]
                        remaining = self._pathlength[idx]
                        endpoints.clear()
                    if length == best_length:
                        endpoints.append((x, y))
                    continue

                if (
                    best_length is not None
                    and self._min_distance(goal, x, y) + distance >= best_length
                ):
                    continue
                for dx, dy, parent in _NEIGHBORS:
                    nx, ny = x + dx, y + dy
                    other = self._index(nx, ny)
                    if self._status[other] == _WALL:
                        continue
                    if visited[other] == -1:
                        following.append((nx, ny))
                        visited[other] = distance + 1
                    if visited[other] == distance + 1:
                        parents[other] |= parent

                if best_length is None:
                    score = self._idealness(x, y)
                    if score > goal:
                        endpoints.clear()
                        goal = score
                    if score == goal:
                        endpoints.append((x, y))
            frontier = following
            distance += 1
        return endpoints, remaining, goal, parents

    def _validate(self, tile: Tile) -> None:
        """Walk back along shortest paths and save their distance to the goal."""
        target = self._index(*tile)
        if self._status[target] == _OPEN:
            return
        self.board_invalid = False
        frontier, remaining, goal, parents = self._search(tile)
        seen = bytearray(self._size)
        while frontier:
            following = []
            for x, y in frontier:
                idx = self._index(x, y)
                if self._status[idx] == _OPEN and self._pathlength[idx] < remaining:
                    continue
                self._idealness_arr[idx] = goal
                self._status[idx] = _OPEN
                self._pathlength[idx] = remaining
                if idx == target:
                    return
                for direction, dx, dy in _PARENTS:
                    if parents[idx] & direction:
                        other = self._index(x + dx, y + dy)
                        if not seen[other]:
                            seen[other] = True
                            following.append((x + dx, y + dy))
            remaining += 1
            frontier = following

    def get_step(self, unit_x: int, unit_y: int, prev_direction: int) -> Tile:
        """Prefer the shortest path, alternate axes, then head toward the edge."""
        start = (unit_x, unit_y)
        candidates = [start]
        pending = [start]
        for dx, dy, _ in _NEIGHBORS:
            tile = (unit_x + dx, unit_y + dy)
            status = self._status[self._index(*tile)]
            if status == _INVALID:
                pending.append(tile)
            if status != _WALL:
                candidates.append(tile)
        for tile in pending:
            self._validate(tile)

        lengths = [self._pathlength[self._index(*tile)] for tile in candidates]
        shortest = min(lengths)
        steps = [tile for tile, length in zip(candidates, lengths) if length == shortest]
        if len(steps) > 1:
            # A newly deployed unit tries to move vertically first.
            axis = 0 if prev_direction == _VERTICAL else 1
            turns = [tile for tile in steps if tile[axis] != start[axis]]
            # An empty Java queue retains the last coordinate it read.
            if not turns:
                return steps[-1]
            steps = turns
        if len(steps) > 1:
            dx, dy = self._direction
            for x, y in steps:
                if x == unit_x + dx or y == unit_y + dy:
                    return x, y
            return steps[-1]
        return steps[0]


EDGE_DIRECTION = {
    0: (1, 1),
    1: (-1, 1),
    2: (-1, -1),
    3: (1, -1),
}


def make_pathfinders(
    dimension: int,
    walls: Sequence[Tile],
    edge_to_perfects: dict[int, Sequence[Tile]],
) -> dict[int, PathFinder]:
    return {
        edge: PathFinder(dimension, direction, walls, edge_to_perfects[edge])
        for edge, direction in EDGE_DIRECTION.items()
    }

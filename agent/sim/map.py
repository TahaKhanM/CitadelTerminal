"""Geometry shared by deployment and the action simulator."""

from __future__ import annotations

from math import dist

ARENA = 28
HALF = ARENA // 2

# Edge IDs follow the starter library.
EDGE_TOP_RIGHT = 0
EDGE_TOP_LEFT = 1
EDGE_BOTTOM_LEFT = 2
EDGE_BOTTOM_RIGHT = 3


def on_diamond(x: int, y: int) -> bool:
    """The two centre rows span the board. Each row outward loses a tile per side."""
    inset = max(HALF - 1 - y, y - HALF)
    return inset <= x < ARENA - inset


def tile_owner(y: int) -> int:
    return 1 if y < HALF else 2


def edge_tiles(edge: int) -> list[tuple[int, int]]:
    """Return a fresh list in ascending row order."""
    if edge == EDGE_TOP_RIGHT:
        return [(ARENA - 1 - i, HALF + i) for i in range(HALF)]
    if edge == EDGE_TOP_LEFT:
        return [(i, HALF + i) for i in range(HALF)]
    if edge == EDGE_BOTTOM_LEFT:
        return [(HALF - 1 - i, i) for i in range(HALF)]
    if edge == EDGE_BOTTOM_RIGHT:
        return [(HALF + i, i) for i in range(HALF)]
    return []


def spawn_tile_target_edge(spawn_xy: tuple[int, int]) -> int:
    """A mobile targets the edge opposite its starting tile."""
    x, y = spawn_xy
    if y < HALF:
        return EDGE_TOP_RIGHT if x < HALF else EDGE_TOP_LEFT
    return EDGE_BOTTOM_RIGHT if x < HALF else EDGE_BOTTOM_LEFT


def euclidean(a: tuple[int, int], b: tuple[int, int]) -> float:
    return dist(a, b)


def manhattan(a: tuple[int, int], b: tuple[int, int]) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])

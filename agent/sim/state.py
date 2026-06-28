"""Mutable action-phase state. Unit IDs follow the replay and health uses float32."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .pathfinder import PathFinder

FP32 = np.float32
Tile = tuple[int, int]


@dataclass(slots=True)
class Structure:
    xy: Tile
    type_idx: int
    upgraded: bool
    hp: np.float32
    uid: str
    player: int
    # The replay stores the remaining delay, while the engine tracks the order turn.
    turn_start_removal: int | None = None
    shielded_already: set[str] = field(default_factory=set)


@dataclass(slots=True)
class Mobile:
    xy: Tile
    type_idx: int
    hp: np.float32
    shield: np.float32
    uid: str
    player: int
    spawn_xy: Tile
    target_edge: int
    steps_taken: int = 0
    move_buildup: np.float32 = FP32(0)
    last_move: int = 0  # 0 spawned, 1 horizontal, 2 vertical
    finished_navigating: bool = False
    reached_target: bool = False
    # Only breaching cancels the unit's attack on its last frame.
    breached: bool = False


@dataclass(slots=True)
class PlayerStats:
    hp: np.float32
    sp: np.float32
    mp: np.float32


@dataclass
class SimState:
    """Keep structures and mobiles in creation order for replay events."""

    turn: int
    structures: dict[Tile, Structure]
    mobiles: list[Mobile]
    p1: PlayerStats
    p2: PlayerStats
    pathfinders: dict[int, PathFinder] | None = None
    pending_removal_xys: set[Tile] = field(default_factory=set)
    _move_step_cache: dict[tuple[int, Tile, int], Tile] = field(default_factory=dict, repr=False)

    def struct_at(self, xy: Tile) -> Structure | None:
        return self.structures.get(xy)

    def mobiles_at(self, xy: Tile) -> list[Mobile]:
        return [m for m in self.mobiles if m.xy == xy]

    def add_structure(self, s: Structure) -> None:
        self.structures[s.xy] = s
        self._move_step_cache.clear()
        if self.pathfinders is not None:
            for pf in self.pathfinders.values():
                pf.put(*s.xy)

    def remove_structure(self, s: Structure) -> None:
        if self.structures.get(s.xy) is not s:
            return
        del self.structures[s.xy]
        self.pending_removal_xys.discard(s.xy)
        self._move_step_cache.clear()
        if self.pathfinders is not None:
            for pf in self.pathfinders.values():
                pf.remove(*s.xy)

    def is_occupied(self, xy: Tile) -> bool:
        return xy in self.structures

    def player_stats(self, player: int) -> PlayerStats:
        return self.p1 if player == 1 else self.p2

    def enemy_player(self, player: int) -> int:
        return 2 if player == 1 else 1


@dataclass
class ActionResult:
    """Cumulative player damage and the flat event log for an action phase."""

    final_state: SimState
    p1_damage_dealt: float
    p2_damage_dealt: float
    structure_damage_by_player: dict[int, float] = field(default_factory=dict)
    frame_events: list[dict] = field(default_factory=list)
    frame_count: int = 0

    @property
    def winner(self) -> int | None:
        if self.final_state.p1.hp > self.final_state.p2.hp:
            return 1
        if self.final_state.p2.hp > self.final_state.p1.hp:
            return 2
        return None

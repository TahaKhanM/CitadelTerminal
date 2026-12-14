//! Mutable action-phase state. IDs come from the caller. Unit iteration order
//! affects targeting and the order of events emitted in a replay.

use indexmap::IndexMap;

use crate::pathfinder::PathFinder;

/// A stationary unit. Removal orders take effect after the configured delay.
#[derive(Debug, Clone)]
pub struct Structure {
    pub xy: (i32, i32),
    pub type_idx: i32,
    pub upgraded: bool,
    pub hp: f32,
    /// Numeric identifier from the replay spawn event.
    pub uid: u32,
    /// The wire format uses players 1 and 2. The starter API uses 0 and 1.
    pub player: u8,
    /// Engine's `RefundComponent.turnStartRemoval`. `None` = not pending removal;
    /// otherwise the integer turn number on which type-6 was issued.
    pub turn_start_removal: Option<i32>,
    /// Supports-only: uids already shielded by THIS structure this action phase.
    /// Mirrors `ShieldingSystem.java`'s per-support "already shielded" tracking;
    /// Supports cannot re-shield a mobile they already touched in the same phase.
    pub shielded_already: Vec<u32>,
}

/// Mobile unit with navigation state retained between frames.
#[derive(Debug, Clone)]
pub struct Mobile {
    /// Current tile. Engine's `PositionComponent.java`.
    pub xy: (i32, i32),
    pub type_idx: i32,
    pub hp: f32,
    pub shield: f32,
    /// See `Structure.uid` — same u32 interning story.
    pub uid: u32,
    pub player: u8,
    /// Original spawn tile. Used by `PathFinder.java` to compute the route.
    pub spawn_xy: (i32, i32),
    /// `game_map` edge constant (see `sim/map.rs`).
    pub target_edge: i32,
    /// Number of completed moves (`MovementComponent.stepsTaken`).
    pub steps_taken: i32,
    /// Engine uses a float accumulator: `buildup += speed` per frame; a move
    /// fires and `buildup -= 1.0` when `buildup >= 0.9999`. See
    /// `systems/MoveSystem.java`.
    pub move_buildup: f32,
    /// `lastMove` hint passed into `PathFinder.get_step()`:
    /// 0=SPAWNED, 1=HORIZONTAL, 2=VERTICAL. Updated after every successful move.
    pub last_move: i32,
    /// True when pathfinder returned the same tile (delta=0).
    /// See `systems/MoveSystem.java`.
    pub finished_navigating: bool,
    /// True when `finished_navigating` AND `xy` is in nav targets.
    pub reached_target: bool,
    /// A breach disables the final attack that other destroyed units can still make.
    pub breached: bool,
}

/// Per-player scoreboard. Engine citation: `game/PlayerStats.java`.
/// All three fields are Java `float` (32-bit). `roundDecimals` in
/// `PlayerStats.java` snaps SP/MP to 0.1 precision at turn boundaries.
#[derive(Debug, Clone)]
pub struct PlayerStats {
    pub hp: f32,
    pub sp: f32,
    pub mp: f32,
}

/// Board, player balances and reusable frame buffers.
#[derive(Debug, Clone)]
pub struct SimState {
    pub turn: i32,
    /// Preserve placement order across removals and copies.
    pub structures: IndexMap<(i32, i32), Structure>,
    /// Mobiles in insertion order — engine uses an ArrayList in
    /// `systems/MoveSystem.java` + `TargetAndAttackSystem.java`; iteration
    /// order matters for targeting ties.
    pub mobiles: Vec<Mobile>,
    pub p1: PlayerStats,
    pub p2: PlayerStats,
    /// Index pending orders so a frame with none can skip the structure scan.
    pub pending_removal_xys: IndexMap<(i32, i32), ()>,
    /// Initialise an edge lazily when a mobile first targets it.
    pub pathfinders: [Option<Box<PathFinder>>; 4],
    /// Per-frame scratch buffers — cleared (not freed) between frames so
    /// hot systems do zero-alloc work after capacity is seeded. See
    /// `Scratch` for the per-field docs.
    #[doc(hidden)]
    pub scratch: Scratch,
}

/// Cache one turret’s attack parameters and its range in the candidate buffer.
#[derive(Debug, Clone, Copy, Default)]
pub struct TurretInfo {
    pub xy: (i32, i32),
    pub player: u8,
    pub dmg_walker: f32,
    pub dmg_tower: f32,
    pub range_sq_eps: f32,
    /// Precomputed `ceil(sqrt(range_sq_eps))` for the per-frame bbox
    /// pre-filter in `system_attack`. Saved here so the hot turret loop
    /// doesn't re-do a sqrt + ceil + cast per turret per frame.
    pub range_bound: i32,
    pub enemy_cand_start: u32,
    pub enemy_cand_end: u32,
}

/// Per-frame scratch buffers reused across frames to avoid per-frame heap
/// allocations inside `system_attack`, `system_shield_give`, and
/// `system_self_destruct`.
#[derive(Debug, Clone, Default)]
pub struct Scratch {
    /// `system_attack`: attacker structure tile list (turrets).
    pub attacker_struct_xys: Vec<(i32, i32)>,
    /// `system_attack`: pre-extracted turret attack info so the hot fire
    /// loop doesn't hash-lookup the structure each pass.
    pub turret_infos: Vec<TurretInfo>,
    /// `system_attack`: attacker mobile index list.
    pub attacker_mobile_idxs: Vec<usize>,
    /// `fire_one`: walker target candidate records.
    pub walker_cands: Vec<WalkerCand>,
    /// `fire_one`: structure target candidate tiles.
    pub struct_cand_xys: Vec<(i32, i32)>,
    /// `system_shield_give`: live Support xy list (one entry per support).
    pub support_xys: Vec<(i32, i32)>,
    /// `system_shield_give`: uids newly shielded by the current support;
    /// dumped onto `Structure.shielded_already` at the end of each support's
    /// inner loop to avoid simultaneous borrow of `state.structures` +
    /// `state.mobiles`.
    pub newly_shielded: Vec<u32>,
    /// `clear_destroyed`: dead structure xys discovered this frame.
    pub dead_struct_xys: Vec<(i32, i32)>,
    /// `system_attack`: player-1 owned structure xys (refreshed at system
    /// start). Enables O(p1_struct_count) iteration for p2 turrets instead of
    /// O(all_structures).
    pub p1_struct_xys: Vec<(i32, i32)>,
    /// `system_attack`: player-2 owned structure xys.
    pub p2_struct_xys: Vec<(i32, i32)>,
    /// Indices corresponding to the per-side tile lists.
    pub p1_struct_idxs: Vec<u32>,
    /// `system_attack`: parallel IndexMap indices for `p2_struct_xys`.
    pub p2_struct_idxs: Vec<u32>,
    /// Contiguous candidate ranges for each turret, rebuilt after structural changes.
    pub turret_enemy_cands_flat: Vec<u32>,
    /// Dense copies of structure fields indexed in map order. Each hit must
    /// update both health values before another attacker scans the cache.
    pub struct_hp_soa: Vec<f32>,
    pub struct_xy_soa: Vec<(i32, i32)>,
    pub struct_uid_soa: Vec<u32>,
    /// Rebuild the lists of targetable mobiles after each movement phase.
    pub p1_live_mobs: Vec<WalkerCand>,
    pub p2_live_mobs: Vec<WalkerCand>,
    /// Bounding-box over the enemy-mobile positions, per player.
    /// `(x_lo, x_hi, y_lo, y_hi)`; turrets outside this bbox + range skip
    /// the walker_cands build entirely and jump straight to struct fallback.
    pub p1_mob_bbox: (i32, i32, i32, i32),
    pub p2_mob_bbox: (i32, i32, i32, i32),
    /// A placement or removal invalidates cached structure indices.
    pub structures_dirty: bool,
}

/// Walker target candidate — indices + copyable data only, no String clone.
#[derive(Debug, Clone, Copy, Default)]
pub struct WalkerCand {
    pub idx: usize,
    pub hp: f32,
    pub shield: f32,
    pub xy: (i32, i32),
}

impl SimState {
    /// Start with the competition balances. Replay snapshots override them.
    pub fn new(turn: i32) -> Self {
        Self {
            turn,
            structures: IndexMap::new(),
            mobiles: Vec::new(),
            p1: PlayerStats { hp: 40.0, sp: 8.0, mp: 1.0 },
            p2: PlayerStats { hp: 40.0, sp: 8.0, mp: 1.0 },
            pending_removal_xys: IndexMap::new(),
            pathfinders: [None, None, None, None],
            scratch: Scratch {
                // Force initial scratch rebuild on first `system_attack` /
                // `system_shield_give` — the freshly-constructed scratch is
                // empty and callers may insert structures before the first
                // system runs.
                structures_dirty: true,
                ..Default::default()
            },
        }
    }

    /// Validate freshly deserialised units before indexing the fixed-size
    /// pathfinder tables. The wire format stores removal orders per structure.
    pub fn finish_loading(&mut self) -> Result<(), String> {
        use crate::map::on_diamond;
        self.pending_removal_xys.clear();
        for (&xy, s) in &self.structures {
            if !on_diamond(xy.0, xy.1)
                || !(0..=2).contains(&s.type_idx)
                || !(1..=2).contains(&s.player)
                || !s.hp.is_finite()
            {
                return Err(format!("invalid structure at {xy:?}"));
            }
            if s.turn_start_removal.is_some() {
                self.pending_removal_xys.insert(xy, ());
            }
        }
        for m in &self.mobiles {
            if !on_diamond(m.xy.0, m.xy.1)
                || !on_diamond(m.spawn_xy.0, m.spawn_xy.1)
                || !(3..=5).contains(&m.type_idx)
                || !(1..=2).contains(&m.player)
                || !(0..=3).contains(&m.target_edge)
                || !m.hp.is_finite()
                || !m.shield.is_finite()
                || !m.move_buildup.is_finite()
            {
                return Err(format!("invalid mobile at {:?}", m.xy));
            }
        }
        Ok(())
    }

    /// Look up the structure at a tile. Engine citation: engine allows only
    /// one structure per tile (see `BlocksUnitsComponent.java`).
    pub fn struct_at(&self, xy: (i32, i32)) -> Option<&Structure> {
        self.structures.get(&xy)
    }

    /// Return every mobile currently standing on `xy`. Iteration order is
    /// insertion order, matching engine's ArrayList traversal in
    /// `TargetAndAttackSystem.java`.
    pub fn mobiles_at(&self, xy: (i32, i32)) -> Vec<&Mobile> {
        self.mobiles.iter().filter(|m| m.xy == xy).collect()
    }

    /// Remove by ID as well as tile so stale references cannot remove replacements.
    pub fn remove_structure(&mut self, s: &Structure) {
        let xy = s.xy;
        if let Some(existing) = self.structures.get(&xy) {
            if existing.uid == s.uid {
                self.structures.shift_remove(&xy);
                self.pending_removal_xys.shift_remove(&xy);
                self.scratch.structures_dirty = true;
                for pf in self.pathfinders.iter_mut().flatten() {
                    pf.remove(xy.0, xy.1);
                }
            }
        }
    }

    /// `true` if any structure occupies `xy`. Engine citation: tile-occupancy
    /// check used by `SpawnUnitsSystem.java` pre-spawn validation and by the
    /// pathfinder's `blocked` grid.
    pub fn is_occupied(&self, xy: (i32, i32)) -> bool {
        self.structures.contains_key(&xy)
    }

    /// Copy gameplay state and rebuild the derived caches on demand.
    pub fn clone_no_scratch(&self) -> Self {
        Self {
            turn: self.turn,
            structures: self.structures.clone(),
            mobiles: self.mobiles.clone(),
            p1: self.p1.clone(),
            p2: self.p2.clone(),
            pending_removal_xys: self.pending_removal_xys.clone(),
            pathfinders: [
                self.pathfinders[0].clone(),
                self.pathfinders[1].clone(),
                self.pathfinders[2].clone(),
                self.pathfinders[3].clone(),
            ],
            scratch: Scratch {
                structures_dirty: true,
                ..Default::default()
            },
        }
    }

    /// Player-indexed scoreboard accessor. Engine citation:
    /// `PlayerStats.java` instances are stored in `Game.players[0..1]`.
    pub fn player_stats(&self, player: u8) -> &PlayerStats {
        if player == 1 { &self.p1 } else { &self.p2 }
    }

    /// Mutable scoreboard accessor.
    pub fn player_stats_mut(&mut self, player: u8) -> &mut PlayerStats {
        if player == 1 { &mut self.p1 } else { &mut self.p2 }
    }

    /// Return the opposing player id. Engine citation: player ids are 1/2
    /// in raw-JSON and action-frame replay formats.
    pub fn enemy_player(&self, player: u8) -> u8 {
        if player == 1 { 2 } else { 1 }
    }
}

/// Action-phase summary. Use the frame iterator for event history.
#[derive(Debug, Clone)]
pub struct ActionResult {
    pub final_state: SimState,
    /// HP damage dealt TO p2 (by p1). See `PlayerDamageSystem.java`.
    pub p1_damage_dealt: f32,
    /// HP damage dealt TO p1 (by p2).
    pub p2_damage_dealt: f32,
    /// Structure damage dealt by player 1 vs player 2 (insertion-ordered map).
    pub structure_damage_by_player: IndexMap<u8, f32>,
    /// Event log accumulated across frames — tuple-of-strings in insertion
    /// order to mirror raw replay JSON.
    pub frame_events: Vec<IndexMap<String, serde_json::Value>>,
    pub frame_count: i32,
}

impl ActionResult {
    /// Return the player with more health or no player for a tie.
    pub fn winner(&self) -> Option<u8> {
        let p1 = self.final_state.p1.hp;
        let p2 = self.final_state.p2.hp;
        if p1 <= 0.0 && p2 > 0.0 { return Some(2); }
        if p2 <= 0.0 && p1 > 0.0 { return Some(1); }
        if p1 > p2 { return Some(1); }
        if p2 > p1 { return Some(2); }
        None
    }
}

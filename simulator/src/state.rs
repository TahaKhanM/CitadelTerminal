//! Mutable action-phase state. IDs come from the caller. Unit iteration order
//! affects targeting and the order of events emitted in a replay.

use indexmap::IndexMap;
use serde::{Deserialize, Deserializer};

use crate::config::{MOBILE_TYPES, STRUCTURE_TYPES};
use crate::pathfinder::PathFinder;

// Replay snapshots carry numeric IDs as strings.
fn parse_uid<'de, D: Deserializer<'de>>(input: D) -> Result<u32, D::Error> {
    String::deserialize(input)?
        .parse()
        .map_err(serde::de::Error::custom)
}

/// A stationary unit. Removal orders take effect after the configured delay.
#[derive(Debug, Clone, Deserialize)]
pub struct Structure {
    pub xy: (i32, i32),
    pub type_idx: i32,
    pub upgraded: bool,
    pub hp: f32,
    /// Numeric identifier from the replay spawn event.
    #[serde(deserialize_with = "parse_uid")]
    pub uid: u32,
    /// The wire format uses players 1 and 2. The starter API uses 0 and 1.
    pub player: u8,
    /// Turn when the owner requested removal.
    pub turn_start_removal: Option<i32>,
    /// A support can shield each mobile once per action phase.
    #[serde(skip)]
    pub shielded_already: Vec<u32>,
}

/// Mobile unit with navigation state retained between frames.
#[derive(Debug, Clone, Deserialize)]
pub struct Mobile {
    pub xy: (i32, i32),
    pub type_idx: i32,
    pub hp: f32,
    pub shield: f32,
    #[serde(deserialize_with = "parse_uid")]
    pub uid: u32,
    pub player: u8,
    pub spawn_xy: (i32, i32),
    pub target_edge: i32,
    pub steps_taken: i32,
    /// Accumulate speed until the unit can move one tile.
    pub move_buildup: f32,
    /// Direction of the previous step, used to break pathfinding ties.
    pub last_move: i32,
    /// Navigation stops when the next step is the current tile.
    pub finished_navigating: bool,
    /// Only stopping on the assigned edge counts as a breach.
    pub reached_target: bool,
    /// A breach disables the final attack that other destroyed units can still make.
    pub breached: bool,
}

/// SP and MP round to tenths when the balance changes.
#[derive(Debug, Clone, Deserialize)]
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
    /// Resolve mobile attacks in spawn order.
    pub mobiles: Vec<Mobile>,
    pub p1: PlayerStats,
    pub p2: PlayerStats,
    /// Index pending orders so a frame with none can skip the structure scan.
    pub pending_removal_xys: IndexMap<(i32, i32), ()>,
    /// Initialise an edge lazily when a mobile first targets it.
    pub pathfinders: [Option<Box<PathFinder>>; 4],
    /// Reuse buffer capacity across frames.
    #[doc(hidden)]
    pub scratch: Scratch,
}

/// Positions stay fixed during combat. Read health from the board after each hit.
#[derive(Debug, Clone, Default)]
pub(crate) struct Targets {
    pub structures: Vec<(usize, (i32, i32))>,
    pub mobiles: Vec<usize>,
}

/// Structure indices remain valid until the next placement or removal.
#[derive(Debug, Clone, Default)]
pub struct Scratch {
    pub structures_dirty: bool,
    pub(crate) turrets: Vec<usize>,
    pub(crate) supports: Vec<usize>,
    pub(crate) targets: [Targets; 2],
    pub(crate) dead_struct_xys: Vec<(i32, i32)>,
}

impl SimState {
    /// Start with the competition balances. Replay snapshots override them.
    pub fn new(turn: i32) -> Self {
        Self {
            turn,
            structures: IndexMap::new(),
            mobiles: Vec::new(),
            p1: PlayerStats {
                hp: 40.0,
                sp: 8.0,
                mp: 1.0,
            },
            p2: PlayerStats {
                hp: 40.0,
                sp: 8.0,
                mp: 1.0,
            },
            pending_removal_xys: IndexMap::new(),
            pathfinders: [None, None, None, None],
            scratch: Scratch {
                // Build the initial cache after deployment.
                structures_dirty: true,
                ..Default::default()
            },
        }
    }

    /// Validate a deployment and rebuild the index of pending removal orders.
    pub fn finish_loading(&mut self) -> Result<(), String> {
        use crate::map::on_diamond;
        if [&self.p1, &self.p2]
            .iter()
            .any(|p| !p.hp.is_finite() || !p.mp.is_finite() || !p.sp.is_finite())
        {
            return Err("non-finite player balance".into());
        }
        self.pathfinders = Default::default();
        self.scratch.structures_dirty = true;
        self.pending_removal_xys.clear();
        for (&xy, s) in &self.structures {
            if !on_diamond(xy.0, xy.1)
                || xy != s.xy
                || !STRUCTURE_TYPES.contains(&s.type_idx)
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
                || !MOBILE_TYPES.contains(&m.type_idx)
                || !(1..=2).contains(&m.player)
                || !(0..=3).contains(&m.target_edge)
                || !(0..=2).contains(&m.last_move)
                || !m.hp.is_finite()
                || !m.shield.is_finite()
                || !m.move_buildup.is_finite()
            {
                return Err(format!("invalid mobile at {:?}", m.xy));
            }
        }
        Ok(())
    }

    pub fn struct_at(&self, xy: (i32, i32)) -> Option<&Structure> {
        self.structures.get(&xy)
    }

    /// Return all mobiles at a tile in spawn order.
    pub fn mobiles_at(&self, xy: (i32, i32)) -> Vec<&Mobile> {
        self.mobiles.iter().filter(|m| m.xy == xy).collect()
    }

    /// Remove by ID as well as tile so stale references cannot remove replacements.
    pub fn remove_structure(&mut self, s: &Structure) {
        if self
            .structures
            .get(&s.xy)
            .is_some_and(|current| current.uid == s.uid)
        {
            self.remove_at(s.xy);
        }
    }

    pub(crate) fn remove_at(&mut self, xy: (i32, i32)) {
        self.structures.shift_remove(&xy);
        self.pending_removal_xys.shift_remove(&xy);
        self.scratch.structures_dirty = true;
        for pf in self.pathfinders.iter_mut().flatten() {
            pf.remove(xy.0, xy.1);
        }
    }

    pub fn is_occupied(&self, xy: (i32, i32)) -> bool {
        self.structures.contains_key(&xy)
    }

    /// Keep the pathfinders when forking candidates on the same board.
    pub fn clone_no_scratch(&self) -> Self {
        Self {
            pathfinders: self.pathfinders.clone(),
            ..self.snapshot()
        }
    }

    pub(crate) fn snapshot(&self) -> Self {
        Self {
            turn: self.turn,
            structures: self.structures.clone(),
            mobiles: self.mobiles.clone(),
            p1: self.p1.clone(),
            p2: self.p2.clone(),
            pending_removal_xys: self.pending_removal_xys.clone(),
            pathfinders: Default::default(),
            scratch: Scratch {
                structures_dirty: true,
                ..Default::default()
            },
        }
    }

    pub fn player_stats(&self, player: u8) -> &PlayerStats {
        if player == 1 {
            &self.p1
        } else {
            &self.p2
        }
    }

    pub fn player_stats_mut(&mut self, player: u8) -> &mut PlayerStats {
        if player == 1 {
            &mut self.p1
        } else {
            &mut self.p2
        }
    }

    pub fn enemy_player(&self, player: u8) -> u8 {
        if player == 1 {
            2
        } else {
            1
        }
    }
}

/// Action-phase summary. Use the frame iterator for event history.
#[derive(Debug, Clone)]
pub struct ActionResult {
    pub final_state: SimState,
    pub p1_damage_dealt: f32,
    pub p2_damage_dealt: f32,
    /// The summary runner leaves this map empty.
    pub structure_damage_by_player: IndexMap<u8, f32>,
    /// Use `simulate_action_phase_iter` for events. The summary leaves this empty.
    pub frame_events: Vec<IndexMap<String, serde_json::Value>>,
    pub frame_count: i32,
}

impl ActionResult {
    /// Return the player with more health or no player for a tie.
    pub fn winner(&self) -> Option<u8> {
        let p1 = self.final_state.p1.hp;
        let p2 = self.final_state.p2.hp;
        if p1 > p2 {
            return Some(1);
        }
        if p2 > p1 {
            return Some(2);
        }
        None
    }
}

//! Insertion-ordered range queries for simulation experiments.
//! The frame loop uses its own cached candidate lists.

use indexmap::IndexMap;

/// Scan each side of the index in insertion order. Range queries are linear.
#[derive(Debug, Clone)]
pub struct ProximityArena {
    /// Mobiles can share a tile, so key their positions by ID.
    mobiles: IndexMap<u32, (i32, i32)>,
    /// Each tile can hold at most one structure.
    structures: IndexMap<(i32, i32), u32>,
}

impl Default for ProximityArena {
    fn default() -> Self {
        Self::new()
    }
}

impl ProximityArena {
    /// Start with empty mobile and structure indices.
    pub fn new() -> Self {
        Self {
            mobiles: IndexMap::new(),
            structures: IndexMap::new(),
        }
    }

    /// Update a mobile’s position without changing insertion order.
    pub fn insert_mobile(&mut self, uid: u32, xy: (i32, i32)) {
        self.mobiles.insert(uid, xy);
    }

    /// Insert a structure at `xy`. One structure per tile; re-inserting
    /// overwrites (engine citation: `StructureSystem.java` placement check).
    ///
    /// Engine citation: `ProximityArena.java:24-31 addSensor`.
    pub fn insert_structure(&mut self, xy: (i32, i32), uid: u32) {
        self.structures.insert(xy, uid);
    }

    /// Keep the relative order of surviving units.
    pub fn remove_mobile(&mut self, uid: u32) {
        self.mobiles.shift_remove(&uid);
    }

    /// Remove a structure by coordinate. Shift-remove preserves surviving
    /// insertion order.
    ///
    /// Engine citation: `ProximityArena.java:33-40 removeSensor`.
    pub fn remove_structure(&mut self, xy: (i32, i32)) {
        self.structures.shift_remove(&xy);
    }

    /// Return mobile IDs in insertion order within the specified squared radius.
    pub fn mobiles_in_range(&self, xy: (i32, i32), range_sq: f32) -> Vec<u32> {
        let mut out = Vec::new();
        let (cx, cy) = (xy.0 as f32, xy.1 as f32);
        for (uid, &(mx, my)) in self.mobiles.iter() {
            let dx = mx as f32 - cx;
            let dy = my as f32 - cy;
            if dx * dx + dy * dy <= range_sq {
                out.push(*uid);
            }
        }
        out
    }

    /// Return structure tiles in insertion order within the specified squared radius.
    pub fn structures_in_range(&self, xy: (i32, i32), range_sq: f32) -> Vec<(i32, i32)> {
        let mut out = Vec::new();
        let (cx, cy) = (xy.0 as f32, xy.1 as f32);
        for (&(sx, sy), _) in self.structures.iter() {
            let dx = sx as f32 - cx;
            let dy = sy as f32 - cy;
            if dx * dx + dy * dy <= range_sq {
                out.push((sx, sy));
            }
        }
        out
    }

    /// Test-only: number of mobiles currently tracked.
    pub fn mobile_count(&self) -> usize {
        self.mobiles.len()
    }

    /// Test-only: number of structures currently tracked.
    pub fn structure_count(&self) -> usize {
        self.structures.len()
    }

    /// Test-only: look up a mobile's position.
    pub fn mobile_position(&self, uid: u32) -> Option<(i32, i32)> {
        self.mobiles.get(&uid).copied()
    }

    /// Test-only: look up a structure's uid at `xy`.
    pub fn structure_uid(&self, xy: (i32, i32)) -> Option<u32> {
        self.structures.get(&xy).copied()
    }
}

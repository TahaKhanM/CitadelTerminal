//! Canonical keys for replay events whose order can vary across JVM runs.
//! Sort these buckets before comparison while preserving duplicate events.

// ---------------------------------------------------------------------------
// Canonical key types
// ---------------------------------------------------------------------------

/// Match shielding by source, target and amount.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct ShieldKey {
    pub src_uid: u32,
    pub tgt_uid: u32,
    pub amount_bits: u32, // f32::to_bits() — see module doc re: ordering
    pub type_id: i32,
}

/// Match damage by victim and amount.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct DamageKey {
    pub victim_uid: u32,
    pub amount_bits: u32,
    pub type_id: i32,
    pub xy: (i32, i32),
    pub pid: i32,
}

/// Include the removal flag to distinguish refunds from destruction.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct DeathKey {
    pub uid: u32,
    pub type_id: i32,
    pub pid: i32,
    pub removed: bool,
    pub xy: (i32, i32),
}

/// Sort the target tiles before comparing area damage.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct SelfDestructKey {
    pub src_uid: u32,
    pub src_xy: (i32, i32),
    pub damage_bits: u32,
    pub type_id: i32,
    pub target_xys: Vec<(i32, i32)>, // sorted on construction
}


/// Neutral event-entry wrapper used by `canonicalize_bucket`. Each variant
/// carries exactly the fields drawn from the engine wire format (see module
/// doc) that the corresponding canonical key reads.
#[derive(Debug, Clone, PartialEq)]
pub enum EventEntry {
    /// Engine wire: `[[src_xy], [tgt_xy], amount, typeID, src_uid, tgt_uid, pid]`
    Shield {
        src_xy: (i32, i32),
        tgt_xy: (i32, i32),
        amount: f32,
        type_id: i32,
        src_uid: u32,
        tgt_uid: u32,
        pid: i32,
    },
    /// Engine wire: `[[xy], dmg, typeID, uid, pid]`
    Damage {
        xy: (i32, i32),
        amount: f32,
        type_id: i32,
        victim_uid: u32,
        pid: i32,
    },
    /// Engine wire: `[[xy], typeID, uid, pid, removed]`
    Death {
        xy: (i32, i32),
        type_id: i32,
        uid: u32,
        pid: i32,
        removed: bool,
    },
    /// Engine wire: `[[src_xy], [target_xys], dmg, typeID, uid, pid]`
    SelfDestruct {
        src_xy: (i32, i32),
        target_xys: Vec<(i32, i32)>,
        damage: f32,
        type_id: i32,
        src_uid: u32,
        pid: i32,
    },
}

impl EventEntry {
    /// Build a sortable key for this event.
    fn shield_key(&self) -> Option<ShieldKey> {
        if let EventEntry::Shield { src_uid, tgt_uid, amount, type_id, .. } = self {
            Some(ShieldKey {
                src_uid: *src_uid,
                tgt_uid: *tgt_uid,
                amount_bits: amount.to_bits(),
                type_id: *type_id,
            })
        } else {
            None
        }
    }

    fn damage_key(&self) -> Option<DamageKey> {
        if let EventEntry::Damage { xy, amount, type_id, victim_uid, pid } = self {
            Some(DamageKey {
                victim_uid: *victim_uid,
                amount_bits: amount.to_bits(),
                type_id: *type_id,
                xy: *xy,
                pid: *pid,
            })
        } else {
            None
        }
    }

    fn death_key(&self) -> Option<DeathKey> {
        if let EventEntry::Death { xy, type_id, uid, pid, removed } = self {
            Some(DeathKey {
                uid: *uid,
                type_id: *type_id,
                pid: *pid,
                removed: *removed,
                xy: *xy,
            })
        } else {
            None
        }
    }

    fn self_destruct_key(&self) -> Option<SelfDestructKey> {
        if let EventEntry::SelfDestruct { src_xy, target_xys, damage, type_id, src_uid, .. } = self
        {
            let mut sorted_targets = target_xys.clone();
            sorted_targets.sort();
            Some(SelfDestructKey {
                src_uid: *src_uid,
                src_xy: *src_xy,
                damage_bits: damage.to_bits(),
                type_id: *type_id,
                target_xys: sorted_targets,
            })
        } else {
            None
        }
    }
}

// ---------------------------------------------------------------------------
// Public canonicalisation API — matches `event_canonical.canonicalize_bucket`.
// ---------------------------------------------------------------------------

/// Sort only buckets with a canonical key. Other event order is significant.
pub fn canonicalize_bucket(bucket_name: &str, entries: &mut Vec<EventEntry>) {
    match bucket_name {
        "shield" => {
            entries.sort_by(|a, b| {
                a.shield_key().cmp(&b.shield_key())
            });
        }
        "damage" => {
            entries.sort_by(|a, b| {
                a.damage_key().cmp(&b.damage_key())
            });
        }
        "death" => {
            // Normalise any SelfDestruct-internal `target_xys` ordering by
            // sorting entries by their derived DeathKey.
            entries.sort_by(|a, b| {
                a.death_key().cmp(&b.death_key())
            });
        }
        "selfDestruct" => {
            // Also normalise each entry's own `target_xys` list so the
            // downstream serialised form is canonical, not just the sort
            // order. (Python does the same via `sorted(target_xys)` inside
            // `_key_self_destruct`.)
            for e in entries.iter_mut() {
                if let EventEntry::SelfDestruct { target_xys, .. } = e {
                    target_xys.sort();
                }
            }
            entries.sort_by(|a, b| {
                a.self_destruct_key().cmp(&b.self_destruct_key())
            });
        }
        _ => {
            // Strict-ordered bucket — no-op, matches Python's `return list(entries)`
            // semantics (caller already owns the Vec).
        }
    }
}

/// Return sorted keys with multiplicities preserved.
pub fn bucket_keys(bucket_name: &str, entries: &[EventEntry]) -> Vec<BucketKey> {
    let mut out: Vec<BucketKey> = match bucket_name {
        "shield" => entries
            .iter()
            .filter_map(|e| e.shield_key().map(BucketKey::Shield))
            .collect(),
        "damage" => entries
            .iter()
            .filter_map(|e| e.damage_key().map(BucketKey::Damage))
            .collect(),
        "death" => entries
            .iter()
            .filter_map(|e| e.death_key().map(BucketKey::Death))
            .collect(),
        "selfDestruct" => entries
            .iter()
            .filter_map(|e| e.self_destruct_key().map(BucketKey::SelfDestruct))
            .collect(),
        _ => Vec::new(),
    };
    out.sort();
    out
}

/// Unified key enum so `bucket_keys` can return a homogeneous sorted list.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum BucketKey {
    Shield(ShieldKey),
    Damage(DamageKey),
    Death(DeathKey),
    SelfDestruct(SelfDestructKey),
}

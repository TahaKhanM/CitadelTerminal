//! Canonical keys for replay events whose order varies across JVM runs.
//! Compare float amounts by their exact f32 bits and preserve duplicates.

/// Match shielding by source, target and amount.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct ShieldKey {
    pub src_uid: u32,
    pub tgt_uid: u32,
    pub amount_bits: u32,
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
    pub target_xys: Vec<(i32, i32)>,
}

/// Replay fields used to compare events within a bucket.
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
    fn key(&self, bucket: &str) -> Option<BucketKey> {
        match (bucket, self) {
            (
                "shield",
                Self::Shield {
                    src_uid,
                    tgt_uid,
                    amount,
                    type_id,
                    ..
                },
            ) => Some(BucketKey::Shield(ShieldKey {
                src_uid: *src_uid,
                tgt_uid: *tgt_uid,
                amount_bits: amount.to_bits(),
                type_id: *type_id,
            })),
            (
                "damage",
                Self::Damage {
                    xy,
                    amount,
                    type_id,
                    victim_uid,
                    pid,
                },
            ) => Some(BucketKey::Damage(DamageKey {
                victim_uid: *victim_uid,
                amount_bits: amount.to_bits(),
                type_id: *type_id,
                xy: *xy,
                pid: *pid,
            })),
            (
                "death",
                Self::Death {
                    xy,
                    type_id,
                    uid,
                    pid,
                    removed,
                },
            ) => Some(BucketKey::Death(DeathKey {
                uid: *uid,
                type_id: *type_id,
                pid: *pid,
                removed: *removed,
                xy: *xy,
            })),
            (
                "selfDestruct",
                Self::SelfDestruct {
                    src_xy,
                    target_xys,
                    damage,
                    type_id,
                    src_uid,
                    ..
                },
            ) => {
                let mut targets = target_xys.clone();
                targets.sort_unstable();
                Some(BucketKey::SelfDestruct(SelfDestructKey {
                    src_uid: *src_uid,
                    src_xy: *src_xy,
                    damage_bits: damage.to_bits(),
                    type_id: *type_id,
                    target_xys: targets,
                }))
            }
            _ => None,
        }
    }
}

/// Preserve emission order for buckets whose order is significant.
pub fn canonicalize_bucket(bucket_name: &str, entries: &mut [EventEntry]) {
    match bucket_name {
        "shield" | "damage" | "death" => entries.sort_by_key(|e| e.key(bucket_name)),
        "selfDestruct" => {
            for entry in entries.iter_mut() {
                if let EventEntry::SelfDestruct { target_xys, .. } = entry {
                    target_xys.sort_unstable();
                }
            }
            entries.sort_by_cached_key(|e| e.key(bucket_name));
        }
        _ => {}
    }
}

/// Return sorted keys with multiplicities preserved.
pub fn bucket_keys(bucket_name: &str, entries: &[EventEntry]) -> Vec<BucketKey> {
    let mut keys: Vec<_> = entries.iter().filter_map(|e| e.key(bucket_name)).collect();
    keys.sort_unstable();
    keys
}

#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum BucketKey {
    Shield(ShieldKey),
    Damage(DamageKey),
    Death(DeathKey),
    SelfDestruct(SelfDestructKey),
}

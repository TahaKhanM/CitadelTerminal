//! Unordered replay buckets preserve duplicates and exact float values.

use sim_rs::events::{bucket_keys, canonicalize_bucket, EventEntry};

fn shield(src_uid: u32, tgt_uid: u32, amount: f32) -> EventEntry {
    EventEntry::Shield {
        src_xy: (0, 0),
        tgt_xy: (1, 1),
        amount,
        type_id: 1,
        src_uid,
        tgt_uid,
        pid: 1,
    }
}

#[test]
fn shield_order_is_irrelevant_but_one_float_step_matters() {
    let first = shield(1, 11, 3.0);
    let second = shield(2, 11, 5.0);
    let expected = bucket_keys("shield", &[first.clone(), second.clone()]);
    assert_eq!(bucket_keys("shield", &[second.clone(), first]), expected);
    let next = f32::from_bits(3.0f32.to_bits() + 1);
    assert_ne!(
        bucket_keys("shield", &[shield(1, 11, next), second]),
        expected
    );
}

#[test]
fn refunds_and_combat_deaths_are_distinct() {
    let death = |removed| EventEntry::Death {
        xy: (1, 1),
        type_id: 2,
        uid: 3,
        pid: 1,
        removed,
    };
    assert_ne!(
        bucket_keys("death", &[death(true)]),
        bucket_keys("death", &[death(false)])
    );
}

#[test]
fn blasts_sort_targets_and_preserve_duplicates() {
    let blast = |src_uid, target_xys| EventEntry::SelfDestruct {
        src_xy: (1, 1),
        target_xys,
        damage: 5.0,
        type_id: 4,
        src_uid,
        pid: 1,
    };
    let a = (2, 2);
    let b = (3, 3);
    let mut entries = [blast(1, vec![b, a]), blast(1, vec![a, b])];
    canonicalize_bucket("selfDestruct", &mut entries);
    assert_eq!(entries, [blast(1, vec![a, b]), blast(1, vec![a, b])]);
}

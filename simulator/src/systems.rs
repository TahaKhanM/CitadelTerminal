//! Frame systems for the action phase. The driver in sim.rs fixes their order.
//! Health, speed and shield arithmetic use the same precision as Java floats.

use crate::config::{SimConfig, IDX_SUPPORT, IDX_TURRET};
use crate::events::EventEntry;
use crate::map::{edge_tiles_slice, ARENA};
use crate::pathfinder::{edge_direction, PathFinder, HORIZONTAL, VERTICAL};
use crate::state::{Mobile, SimState, Structure};
use std::cmp::Reverse;

macro_rules! push_event {
    ($events:expr, $entry:expr) => {
        if cfg!(feature = "instrumented") {
            $events.push($entry);
        }
    };
}

const MOVE_THRESHOLD: f32 = 0.9999;
const DEATH_EPS: f32 = 0.001;

/// Java rounds the scaled float toward positive infinity on ties.
#[inline]
pub fn round01(x: f32) -> f32 {
    (f64::from(x * 10.0) + 0.5).floor() as f32 / 10.0
}

#[inline]
fn distance_sq(a: (i32, i32), b: (i32, i32)) -> i32 {
    let dx = a.0 - b.0;
    let dy = a.1 - b.1;
    dx * dx + dy * dy
}

/// Return health, shield and whether the hit crossed the death threshold.
/// Only the first transition from positive HP can emit a death event.
pub fn apply_damage(target_hp: f32, target_shield: f32, dmg: f32) -> (f32, f32, bool) {
    if dmg <= 0.0 {
        return (target_hp, target_shield, false);
    }
    if target_shield >= dmg {
        return (target_hp, target_shield - dmg, false);
    }
    let new_hp = target_hp - (dmg - target_shield);
    let died = new_hp <= DEATH_EPS && target_hp > 0.0;
    (if died { 0.0 } else { new_hp }, 0.0, died)
}

/// Build only the edges in use. Query steps in movement order because
/// different routes can share the same partially explored distance field.
pub fn ensure_pathfinders(state: &mut SimState) {
    let mut walls: Option<Vec<_>> = None;
    for m in &state.mobiles {
        if m.hp <= 0.0 || m.finished_navigating {
            continue;
        }
        let slot = &mut state.pathfinders[m.target_edge as usize];
        if slot.is_none() {
            let blocked = walls.get_or_insert_with(|| state.structures.keys().copied().collect());
            *slot = Some(Box::new(PathFinder::new(
                ARENA,
                edge_direction(m.target_edge),
                blocked,
                edge_tiles_slice(m.target_edge),
            )));
        }
    }
}

/// Advance fractional speed until the unit can move. Returning the current
/// tile ends navigation, but a breach requires the assigned target edge.
pub fn system_move(state: &mut SimState, config: &SimConfig, _events: &mut Vec<EventEntry>) {
    ensure_pathfinders(state);
    let SimState {
        pathfinders,
        mobiles,
        ..
    } = state;
    for m in mobiles.iter_mut() {
        if m.hp <= 0.0 || m.finished_navigating {
            continue;
        }
        let spec = config.mobile_spec(m.type_idx);
        m.move_buildup += spec.speed;
        if m.move_buildup < MOVE_THRESHOLD {
            continue;
        }
        m.move_buildup -= 1.0;
        let pf = pathfinders[m.target_edge as usize]
            .as_mut()
            .expect("per-edge pathfinder missing");
        let (nx, ny) = pf.get_step(m.xy.0, m.xy.1, m.last_move as u8);
        m.last_move = if ny == m.xy.1 {
            HORIZONTAL as i32
        } else {
            VERTICAL as i32
        };
        if (nx, ny) == m.xy {
            m.finished_navigating = true;
            m.reached_target = edge_tiles_slice(m.target_edge).contains(&m.xy);
            continue;
        }
        m.xy = (nx, ny);
        m.steps_taken += 1;
    }
}

/// Collisions cause no direct damage in the competition rules.
pub fn system_collision(_state: &mut SimState, _config: &SimConfig, _events: &mut Vec<EventEntry>) {
}

/// Shield decay is zero in the competition rules.
pub fn system_shield_decay(
    _state: &mut SimState,
    _config: &SimConfig,
    _events: &mut Vec<EventEntry>,
) {
}

/// Both shielding and attacks use indices into the same placement order.
fn index_structures(state: &mut SimState) {
    let cache = &mut state.scratch;
    if !cache.structures_dirty {
        return;
    }
    cache.supports.clear();
    cache.turrets.clear();
    for side in &mut cache.targets {
        side.structures.clear();
    }
    for (idx, s) in state.structures.values().enumerate() {
        match s.type_idx {
            IDX_SUPPORT => cache.supports.push(idx),
            IDX_TURRET => cache.turrets.push(idx),
            _ => {}
        }
        cache.targets[s.player as usize - 1]
            .structures
            .push((idx, s.xy));
    }
    cache.structures_dirty = false;
}

/// The upgrade bonus is symmetric about the centre line.
pub fn system_shield_give(state: &mut SimState, config: &SimConfig, events: &mut Vec<EventEntry>) {
    index_structures(state);
    for &idx in &state.scratch.supports {
        let support = &mut state.structures[idx];
        let spec = config.structure_spec(IDX_SUPPORT, support.upgraded);
        if support.hp <= 0.0 || spec.shield_per_unit <= 0.0 {
            continue;
        }
        let depth = 13.5 - (13.5 - support.xy.1 as f32).abs();
        let amount = spec.shield_per_unit + depth * spec.shield_bonus_per_y;
        let range_sq = spec.shield_range * spec.shield_range;
        for m in &mut state.mobiles {
            if m.hp <= 0.0
                || m.player != support.player
                || distance_sq(support.xy, m.xy) as f32 > range_sq
                || support.shielded_already.contains(&m.uid)
            {
                continue;
            }
            m.shield += amount;
            support.shielded_already.push(m.uid);
            push_event!(
                events,
                EventEntry::Shield {
                    src_xy: support.xy,
                    tgt_xy: m.xy,
                    amount,
                    type_id: support.type_idx,
                    src_uid: support.uid,
                    tgt_uid: m.uid,
                    pid: support.player as i32,
                }
            );
        }
    }
}

/// Score a unit on its target edge, credit the refund and disable its attack.
pub fn system_breach(state: &mut SimState, config: &SimConfig, events: &mut Vec<EventEntry>) {
    for m in &mut state.mobiles {
        if m.hp <= 0.0 || !m.finished_navigating || !m.reached_target {
            continue;
        }
        let spec = config.mobile_spec(m.type_idx);
        let (owner, opponent) = if m.player == 1 {
            (&mut state.p1, &mut state.p2)
        } else {
            (&mut state.p2, &mut state.p1)
        };
        opponent.hp -= spec.breach_damage;
        owner.sp = round01(owner.sp + spec.metal_for_breach);
        push_event!(
            events,
            EventEntry::Death {
                xy: m.xy,
                type_id: m.type_idx,
                uid: m.uid,
                pid: m.player as i32,
                removed: false,
            }
        );
        m.breached = true;
        m.hp = 0.0;
        m.shield = 0.0;
    }
}

fn record_hit(
    events: &mut Vec<EventEntry>,
    xy: (i32, i32),
    type_id: i32,
    uid: u32,
    player: u8,
    amount: f32,
    died: bool,
) {
    let pid = player as i32;
    push_event!(
        events,
        EventEntry::Damage {
            xy,
            amount,
            type_id,
            victim_uid: uid,
            pid
        }
    );
    if died {
        push_event!(
            events,
            EventEntry::Death {
                xy,
                type_id,
                uid,
                pid,
                removed: false
            }
        );
    }
}

fn hit_mobile(m: &mut Mobile, damage: f32, events: &mut Vec<EventEntry>) {
    let (hp, shield, died) = apply_damage(m.hp, m.shield, damage);
    m.hp = hp;
    m.shield = shield;
    record_hit(events, m.xy, m.type_idx, m.uid, m.player, damage, died);
}

fn hit_structure(s: &mut Structure, damage: f32, events: &mut Vec<EventEntry>) {
    let (hp, _, died) = apply_damage(s.hp, 0.0, damage);
    s.hp = hp;
    record_hit(events, s.xy, s.type_idx, s.uid, s.player, damage, died);
}

/// The engine records collisions before resolving any blasts. Two blasts can
/// hit the same target even when the first one already killed it.
pub fn system_self_destruct(
    state: &mut SimState,
    config: &SimConfig,
    events: &mut Vec<EventEntry>,
) {
    for i in 0..state.mobiles.len() {
        let m = &state.mobiles[i];
        if !m.finished_navigating || m.reached_target || m.breached {
            continue;
        }
        let (xy, player, uid, type_id) = (m.xy, m.player, m.uid, m.type_idx);
        let pid = player as i32;
        let spec = config.mobile_spec(type_id);
        if m.steps_taken >= spec.self_destruct_steps_required {
            let range_sq = spec.self_destruct_range * spec.self_destruct_range;
            let walker_damage = spec.self_destruct_damage_walker;
            let tower_damage = spec.self_destruct_damage_tower;
            let mut walkers = Vec::new();
            let mut towers = Vec::new();
            for other in &mut state.mobiles {
                if other.player != player && distance_sq(xy, other.xy) as f32 <= range_sq {
                    hit_mobile(other, walker_damage, events);
                    if cfg!(feature = "instrumented") {
                        walkers.push(other.xy);
                    }
                }
            }
            for s in state.structures.values_mut() {
                if s.player != player && distance_sq(xy, s.xy) as f32 <= range_sq {
                    hit_structure(s, tower_damage, events);
                    if cfg!(feature = "instrumented") {
                        towers.push(s.xy);
                    }
                }
            }

            // Equal damage amounts share a single replay event.
            let blast = |damage, target_xys| EventEntry::SelfDestruct {
                src_xy: xy,
                target_xys,
                damage,
                type_id,
                src_uid: uid,
                pid,
            };
            if walker_damage == tower_damage {
                walkers.extend(towers);
                push_event!(events, blast(walker_damage, walkers));
            } else {
                push_event!(events, blast(walker_damage, walkers));
                push_event!(events, blast(tower_damage, towers));
            }
        }
        // Stopped units disappear even before reaching the minimum step count.
        push_event!(
            events,
            EventEntry::Death {
                xy,
                type_id,
                uid,
                pid,
                removed: false
            }
        );
        state.mobiles[i].hp = 0.0;
        state.mobiles[i].shield = 0.0;
    }
}

/// Prefer the nearest, weakest target, then the one closest to home,
/// farthest from the centre line and finally the one with the largest ID.
#[derive(PartialEq, PartialOrd)]
struct TargetRank {
    distance_sq: i32,
    health: f32,
    home_distance: i32,
    centre_distance: Reverse<i32>,
    uid: Reverse<u32>,
}

struct Attack {
    xy: (i32, i32),
    player: u8,
    range: f32,
    walker_damage: f32,
    tower_damage: f32,
}

impl Attack {
    fn rank(&self, distance_sq: i32, xy: (i32, i32), health: f32, uid: u32) -> TargetRank {
        TargetRank {
            distance_sq,
            health,
            home_distance: if self.player == 1 { xy.1 } else { ARENA - xy.1 },
            centre_distance: Reverse((2 * xy.0 - (ARENA - 1)).abs()),
            uid: Reverse(uid),
        }
    }

    fn fire(&self, state: &mut SimState, events: &mut Vec<EventEntry>) {
        let targets = &state.scratch.targets[2 - self.player as usize];
        let range_sq = self.range * self.range + 1e-9;
        let mut best: Option<(TargetRank, usize)> = None;
        if self.walker_damage > 0.0 {
            for &idx in &targets.mobiles {
                let m = &state.mobiles[idx];
                let d = distance_sq(self.xy, m.xy);
                if m.hp <= 0.0 || d as f32 > range_sq {
                    continue;
                }
                let rank = self.rank(d, m.xy, m.hp + m.shield, m.uid);
                if best.as_ref().is_none_or(|(old, _)| rank < *old) {
                    best = Some((rank, idx));
                }
            }
            if let Some((_, idx)) = best {
                hit_mobile(&mut state.mobiles[idx], self.walker_damage, events);
                return;
            }
        }
        if self.tower_damage > 0.0 {
            for &(idx, xy) in &targets.structures {
                let d = distance_sq(self.xy, xy);
                if d as f32 > range_sq {
                    continue;
                }
                let s = &state.structures[idx];
                if s.hp <= 0.0 {
                    continue;
                }
                let rank = self.rank(d, xy, s.hp, s.uid);
                if best.as_ref().is_none_or(|(old, _)| rank < *old) {
                    best = Some((rank, idx));
                }
            }
            if let Some((_, idx)) = best {
                hit_structure(&mut state.structures[idx], self.tower_damage, events);
            }
        }
    }
}

/// Attackers keep their final shot until cleanup, including turrets destroyed
/// by blasts. Only a breach disables an attacker immediately.
pub fn system_attack(state: &mut SimState, config: &SimConfig, events: &mut Vec<EventEntry>) {
    index_structures(state);
    for side in &mut state.scratch.targets {
        side.mobiles.clear();
    }
    for (i, m) in state.mobiles.iter().enumerate() {
        if m.hp > 0.0 {
            state.scratch.targets[m.player as usize - 1].mobiles.push(i);
        }
    }

    for i in 0..state.scratch.turrets.len() {
        let turret = &state.structures[state.scratch.turrets[i]];
        let spec = config.structure_spec(IDX_TURRET, turret.upgraded);
        Attack {
            xy: turret.xy,
            player: turret.player,
            range: spec.attack_range,
            walker_damage: spec.attack_damage_walker,
            tower_damage: spec.attack_damage_tower,
        }
        .fire(state, events);
    }
    for i in 0..state.mobiles.len() {
        let m = &state.mobiles[i];
        if m.breached {
            continue;
        }
        let spec = config.mobile_spec(m.type_idx);
        Attack {
            xy: m.xy,
            player: m.player,
            range: spec.attack_range,
            walker_damage: spec.attack_damage_walker,
            tower_damage: spec.attack_damage_tower,
        }
        .fire(state, events);
    }
}

pub fn clear_destroyed(state: &mut SimState, _events: &mut Vec<EventEntry>) {
    state.mobiles.retain(|m| m.hp > 0.0);
    let dead = &mut state.scratch.dead_struct_xys;
    dead.clear();
    for (&xy, s) in &state.structures {
        if s.hp <= 0.0 {
            dead.push(xy);
        }
    }
    for i in 0..dead.len() {
        state.remove_at(state.scratch.dead_struct_xys[i]);
    }
}

/// Refund the surviving fraction of the build and upgrade costs.
pub fn system_remove_own_unit(
    state: &mut SimState,
    config: &SimConfig,
    events: &mut Vec<EventEntry>,
) {
    if state.pending_removal_xys.is_empty() {
        return;
    }
    let pending: Vec<_> = state.pending_removal_xys.keys().copied().collect();
    for xy in pending {
        let Some(s) = state.structures.get(&xy).filter(|s| s.hp > 0.0) else {
            state.pending_removal_xys.shift_remove(&xy);
            continue;
        };
        let Some(start) = s.turn_start_removal else {
            state.pending_removal_xys.shift_remove(&xy);
            continue;
        };
        let spec = config.structure_spec(s.type_idx, s.upgraded);
        if start.saturating_add(spec.turns_required_to_remove) > state.turn {
            continue;
        }
        let cost = config.structure_spec(s.type_idx, false).cost_sp
            + if s.upgraded { spec.cost_sp } else { 0.0 };
        let fraction = if spec.hp > 0.0 { s.hp / spec.hp } else { 0.0 };
        let refund = cost * fraction * spec.refund_pct;
        push_event!(
            events,
            EventEntry::Death {
                xy,
                type_id: s.type_idx,
                uid: s.uid,
                pid: s.player as i32,
                removed: true,
            }
        );
        let owner = state.player_stats_mut(s.player);
        owner.sp = round01(owner.sp + refund);
        state.remove_at(xy);
    }
}

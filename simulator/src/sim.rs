//! Run movement, shielding, breaches, self-destruction and attacks, then
//! clean up casualties and due removals. Termination is checked after each
//! frame so a turn with no moving units still has one observation.

use crate::config::SimConfig;
use crate::events::EventEntry;
use crate::state::{ActionResult, SimState};
use crate::systems::{
    clear_destroyed, system_attack, system_breach, system_collision, system_move,
    system_remove_own_unit, system_self_destruct, system_shield_decay, system_shield_give,
};
use indexmap::IndexMap;

/// Player stats after cleanup and the events emitted during this frame.
#[derive(Debug, Clone)]
pub struct FrameObservation {
    /// Post-frame player-1 HP / SP / MP.
    pub p1_hp: f32,
    pub p1_sp: f32,
    pub p1_mp: f32,
    /// Post-frame player-2 HP / SP / MP.
    pub p2_hp: f32,
    pub p2_sp: f32,
    pub p2_mp: f32,
    /// Events in emission order, before grouping into replay buckets.
    pub events: Vec<EventEntry>,
    /// Frame index (0-based).
    pub frame_idx: i32,
    /// Number of live mobiles post-clear.
    pub mobile_count: usize,
}

/// Run from a deployed position and return a snapshot of the final state.
/// Use `simulate_action_phase_iter` to collect events.
pub fn simulate_action_phase(
    state: &mut SimState,
    config: &SimConfig,
    max_frames: i32,
) -> ActionResult {
    let (p1_dmg, p2_dmg, frames) = simulate_action_phase_lite(state, config, max_frames);

    // Keep the pathfinders and scratch buffers on the live state only.
    let final_state = state.snapshot();

    ActionResult {
        final_state,
        p1_damage_dealt: p1_dmg,
        p2_damage_dealt: p2_dmg,
        structure_damage_by_player: IndexMap::new(),
        frame_events: Vec::new(),
        frame_count: frames,
    }
}

/// Update the position in place and return damage dealt by each player
/// and the number of frames simulated.
pub fn simulate_action_phase_lite(
    state: &mut SimState,
    config: &SimConfig,
    max_frames: i32,
) -> (f32, f32, i32) {
    let p1_start_hp = state.p1.hp;
    let p2_start_hp = state.p2.hp;

    let mut events = Vec::new();
    let mut frames = 0;
    while frames < max_frames {
        events.clear();
        frames += 1;
        if run_frame(state, config, &mut events) {
            break;
        }
    }

    let p1_dmg = (p2_start_hp - state.p2.hp).max(0.0);
    let p2_dmg = (p1_start_hp - state.p1.hp).max(0.0);
    (p1_dmg, p2_dmg, frames)
}

/// Check termination after cleanup, even when the deployment has no mobiles.
fn run_frame(state: &mut SimState, config: &SimConfig, events: &mut Vec<EventEntry>) -> bool {
    system_move(state, config, events);
    system_collision(state, config, events);
    system_shield_decay(state, config, events);
    system_shield_give(state, config, events);
    system_breach(state, config, events);
    system_self_destruct(state, config, events);
    system_attack(state, config, events);
    clear_destroyed(state, events);
    system_remove_own_unit(state, config, events);
    state.p1.hp <= 0.0 || state.p2.hp <= 0.0 || state.mobiles.is_empty()
}

/// Record one observation per frame, including the terminal frame.
pub fn simulate_action_phase_iter(
    state: &mut SimState,
    config: &SimConfig,
    max_frames: i32,
) -> Vec<FrameObservation> {
    let mut out = Vec::new();
    for frame_idx in 0..max_frames {
        let mut events = Vec::new();
        let finished = run_frame(state, config, &mut events);
        out.push(FrameObservation {
            p1_hp: state.p1.hp,
            p1_sp: state.p1.sp,
            p1_mp: state.p1.mp,
            p2_hp: state.p2.hp,
            p2_sp: state.p2.sp,
            p2_mp: state.p2.mp,
            events,
            frame_idx,
            mobile_count: state.mobiles.len(),
        });

        if finished {
            break;
        }
    }

    out
}

/// Run independent copies of `template` in parallel, preserving input order.
/// Call `systems::ensure_pathfinders` first to reuse the initial search state.
pub fn simulate_batch_parallel(
    template: &SimState,
    cfg: &SimConfig,
    n: usize,
    max_frames: i32,
) -> Vec<(f32, f32, i32)> {
    use rayon::prelude::*;
    (0..n)
        .into_par_iter()
        .map(|_| {
            let mut state = template.clone_no_scratch();
            simulate_action_phase_lite(&mut state, cfg, max_frames)
        })
        .collect()
}

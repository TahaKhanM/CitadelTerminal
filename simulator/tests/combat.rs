//! End-of-turn results and the order of damage within a frame.

use sim_rs::config::{SimConfig, IDX_SCOUT, IDX_SUPPORT, IDX_TURRET, IDX_WALL};
use sim_rs::map::{EDGE_TOP_LEFT, EDGE_TOP_RIGHT};
use sim_rs::sim::simulate_action_phase;
use sim_rs::state::{Mobile, SimState, Structure};
use sim_rs::systems::{system_attack, system_self_destruct};

fn rules() -> SimConfig {
    let path =
        std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../agent/data/game-configs.json");
    SimConfig::load(&path).unwrap()
}

fn scout(uid: u32, xy: (i32, i32), target_edge: i32) -> Mobile {
    Mobile {
        xy,
        type_idx: IDX_SCOUT,
        hp: 15.0,
        shield: 0.0,
        uid,
        player: 1,
        spawn_xy: xy,
        target_edge,
        steps_taken: 0,
        move_buildup: 0.0,
        last_move: 0,
        finished_navigating: false,
        reached_target: false,
        breached: false,
    }
}

fn turret(uid: u32, xy: (i32, i32)) -> Structure {
    Structure {
        xy,
        type_idx: IDX_TURRET,
        upgraded: true,
        hp: 100.0,
        uid,
        player: 2,
        turn_start_removal: None,
        shielded_already: Vec::new(),
    }
}

#[test]
fn two_scouts_breach_p2_edge() {
    let mut state = SimState::new(5);
    let support = Structure {
        type_idx: IDX_SUPPORT,
        hp: 40.0,
        ..turret(102, (13, 17))
    };
    for s in [turret(100, (13, 14)), turret(101, (14, 14)), support] {
        state.structures.insert(s.xy, s);
    }
    state.mobiles.push(scout(200, (13, 0), EDGE_TOP_RIGHT));
    state.mobiles.push(scout(201, (14, 0), EDGE_TOP_LEFT));

    let result = simulate_action_phase(&mut state, &rules(), 200);
    let board = result.final_state;
    assert_eq!(result.frame_count, 29);
    assert_eq!((board.p1.hp, board.p2.hp), (40.0, 38.0));
    assert_eq!((board.p1.sp, board.p2.sp), (10.0, 8.0));
    assert_eq!((result.p1_damage_dealt, result.p2_damage_dealt), (2.0, 0.0));
    assert!(board.mobiles.is_empty());
    assert_eq!(board.structures.len(), 3);
}

#[test]
fn resumed_board_skips_destroyed_targets() {
    let mut state = SimState::new(5);
    let rules = rules();
    let target = Structure {
        hp: 2.0,
        ..turret(1, (13, 14))
    };
    state.structures.insert(target.xy, target);
    for uid in [2, 3] {
        state.mobiles.push(scout(uid, (13, 12), EDGE_TOP_RIGHT));
    }

    let mut board = simulate_action_phase(&mut state, &rules, 0).final_state;
    let mut events = Vec::new();
    system_attack(&mut board, &rules, &mut events);
    // The turret fires first. Both scouts get a shot, but the first destroys the target.
    assert_eq!(board.mobiles[1].hp, 0.0);
    assert_eq!(board.structures[0].hp, 0.0);
    #[cfg(feature = "instrumented")]
    assert_eq!(damage_count(&events, 1), 1);
}

#[cfg(feature = "instrumented")]
fn damage_count(events: &[sim_rs::events::EventEntry], uid: u32) -> usize {
    use sim_rs::events::EventEntry;
    events
        .iter()
        .filter(|e| matches!(e, EventEntry::Damage { victim_uid, .. } if *victim_uid == uid))
        .count()
}

#[test]
fn repeated_blasts_and_the_turrets_last_shot() {
    let mut state = SimState::new(5);
    let rules = rules();
    let target = Structure {
        hp: 15.0,
        ..turret(1, (13, 14))
    };
    state.structures.insert(target.xy, target);
    for uid in [2, 3] {
        state.mobiles.push(Mobile {
            steps_taken: 5,
            finished_navigating: true,
            ..scout(uid, (13, 13), EDGE_TOP_RIGHT)
        });
    }
    state.mobiles.push(scout(4, (13, 12), EDGE_TOP_RIGHT));
    let mut events = Vec::new();
    system_self_destruct(&mut state, &rules, &mut events);
    system_attack(&mut state, &rules, &mut events);
    assert_eq!(state.mobiles[2].hp, 0.0);
    #[cfg(feature = "instrumented")]
    {
        use sim_rs::events::EventEntry;
        let deaths = events
            .iter()
            .filter(|e| matches!(e, EventEntry::Death { uid: 1, .. }))
            .count();
        assert_eq!((damage_count(&events, 1), deaths), (2, 1));
    }
}

#[test]
fn upgrade_prices_inherit_unless_overridden() {
    let cfg = rules();
    for (unit, base, upgraded) in [(IDX_SUPPORT, 4.0, 4.0), (IDX_WALL, 1.0, 2.0)] {
        assert_eq!(cfg.structure_spec(unit, false).cost_sp, base);
        assert_eq!(cfg.structure_spec(unit, true).cost_sp, upgraded);
    }
}

#[test]
fn resource_rounding_matches_java_halfway_cases() {
    use sim_rs::systems::round01;
    assert_eq!(round01(0.25), 0.3);
    assert_eq!(round01(-0.25), -0.2);
    assert_eq!(round01(-0.26), -0.3);
}

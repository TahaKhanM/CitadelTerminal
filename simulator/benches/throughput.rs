//! Compare turn 38 (108 structures, five mobiles) with a small baseline
//! of five structures and three mobiles.

use std::path::Path;

use criterion::{black_box, criterion_group, criterion_main, Criterion, Throughput};
use serde::Deserialize;

use sim_rs::config::{SimConfig, IDX_SCOUT, IDX_SUPPORT, IDX_TURRET, IDX_WALL};
use sim_rs::map::{EDGE_TOP_LEFT, EDGE_TOP_RIGHT};
use sim_rs::sim::{simulate_action_phase, simulate_action_phase_lite};
use sim_rs::state::{Mobile, PlayerStats, SimState, Structure};

fn build_state_toy() -> SimState {
    let mut state = SimState::new(5);
    let structs = [
        ((13, 14), IDX_TURRET, false, 60.0, 100),
        ((14, 14), IDX_TURRET, true, 100.0, 101),
        ((13, 17), IDX_SUPPORT, true, 40.0, 102),
        ((12, 14), IDX_WALL, false, 60.0, 103),
        ((15, 14), IDX_WALL, true, 200.0, 104),
    ];
    for (xy, type_idx, upgraded, hp, uid) in structs {
        state.structures.insert(
            xy,
            Structure {
                xy,
                type_idx,
                upgraded,
                hp,
                uid,
                player: 2,
                turn_start_removal: None,
                shielded_already: Vec::new(),
            },
        );
    }
    let scouts = [
        ((13, 0), EDGE_TOP_RIGHT, 200),
        ((14, 0), EDGE_TOP_LEFT, 201),
        ((12, 1), EDGE_TOP_RIGHT, 202),
    ];
    for (xy, target_edge, uid) in scouts {
        state.mobiles.push(Mobile {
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
        });
    }
    state
}

fn build_state_fixture() -> SimState {
    #[derive(Deserialize)]
    struct Snapshot {
        turn: i32,
        p1: PlayerStats,
        p2: PlayerStats,
        structures: Vec<Structure>,
        mobiles: Vec<Mobile>,
    }

    let snapshot: Snapshot = serde_json::from_str(include_str!("../fixtures/mid_game_turn.json"))
        .expect("mid-game snapshot");
    let mut state = SimState::new(snapshot.turn);
    state.p1 = snapshot.p1;
    state.p2 = snapshot.p2;
    state.structures = snapshot.structures.into_iter().map(|s| (s.xy, s)).collect();
    state.mobiles = snapshot.mobiles;
    state.finish_loading().expect("valid fixture");
    state
}

fn throughput_bench(c: &mut Criterion) {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let cfg = SimConfig::load(&root.join("../agent/data/game-configs.json")).expect("config");
    let mut group = c.benchmark_group("simulate_action_phase");
    group.throughput(Throughput::Elements(1));

    // Include pathfinding in the timing, as the search starts from a fresh board.
    let toy = build_state_toy();
    let mid_game = build_state_fixture();
    for (name, template) in [
        ("3_mob_5_struct", &toy),
        ("mid_game_108_struct_5_mob", &mid_game),
    ] {
        group.bench_function(name, |b| {
            b.iter(|| simulate_action_phase(&mut template.clone(), black_box(&cfg), 200));
        });
    }
    group.bench_function("mid_game_108_struct_5_mob_lite", |b| {
        b.iter(|| simulate_action_phase_lite(&mut mid_game.clone(), black_box(&cfg), 200));
    });
    group.finish();
}

criterion_group!(benches, throughput_bench);
criterion_main!(benches);

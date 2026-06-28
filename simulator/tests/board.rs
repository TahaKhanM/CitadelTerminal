//! Movement ties, blocked routes and targeting order on the Terminal board.

use sim_rs::map::{edge_tiles, on_diamond};
use sim_rs::pathfinder::{
    edge_direction, PathFinder, EDGE_BOTTOM_LEFT, EDGE_TOP_RIGHT, HORIZONTAL, SPAWNED, VERTICAL,
};
use sim_rs::proximity::ProximityArena;

#[test]
fn spawn_tiles_follow_the_diamond_boundary() {
    for (x, y) in (0..4).flat_map(edge_tiles) {
        assert!(on_diamond(x, y));
        assert!(!on_diamond(if x < 14 { x - 1 } else { x + 1 }, y));
    }
}

fn check_step(edge: i32, walls: &[(i32, i32)], unit: (i32, i32), prev: u8, expected: (i32, i32)) {
    let mut pf = PathFinder::new(28, edge_direction(edge), walls, &edge_tiles(edge));
    assert_eq!(pf.get_step(unit.0, unit.1, prev), expected);
}

#[test]
fn direction_breaks_ties_on_open_board() {
    for incoming in [SPAWNED, HORIZONTAL] {
        check_step(EDGE_TOP_RIGHT, &[], (13, 12), incoming, (13, 13));
    }
    check_step(EDGE_TOP_RIGHT, &[], (13, 12), VERTICAL, (14, 12));
    check_step(EDGE_BOTTOM_LEFT, &[], (14, 15), SPAWNED, (14, 14));
    check_step(EDGE_TOP_RIGHT, &[], (14, 27), HORIZONTAL, (14, 27));
}

#[test]
fn steps_around_walls() {
    check_step(EDGE_TOP_RIGHT, &[(14, 13)], (13, 12), SPAWNED, (13, 13));
    check_step(EDGE_BOTTOM_LEFT, &[(12, 12)], (13, 13), SPAWNED, (13, 12));
    let walls = [(14, 13), (15, 13), (15, 14), (15, 15)];
    check_step(EDGE_TOP_RIGHT, &walls, (13, 12), SPAWNED, (13, 13));
    check_step(EDGE_TOP_RIGHT, &walls, (13, 13), VERTICAL, (13, 14));
    check_step(EDGE_TOP_RIGHT, &walls, (13, 14), HORIZONTAL, (13, 15));
}

#[test]
fn equal_horizontal_detours_use_last_candidate() {
    // Both detours reach the only open edge tile in the same number of steps.
    let mut walls = edge_tiles(EDGE_TOP_RIGHT);
    walls.retain(|tile| *tile != (14, 27));
    walls.push((14, 13));
    check_step(EDGE_TOP_RIGHT, &walls, (14, 12), SPAWNED, (13, 12));
}

#[test]
fn wall_changes_invalidate_cached_steps() {
    let perf = edge_tiles(EDGE_TOP_RIGHT);
    let mut pf = PathFinder::new(28, edge_direction(EDGE_TOP_RIGHT), &[], &perf);
    let before = pf.get_step(13, 12, SPAWNED);
    pf.put(13, 13);
    let during = pf.get_step(13, 12, SPAWNED);
    pf.remove(13, 13);
    let after = pf.get_step(13, 12, SPAWNED);
    assert_eq!([before, during, after], [(13, 13), (14, 12), (13, 13)]);
}

#[test]
fn range_queries_keep_insertion_order_at_the_boundary_and_after_movement() {
    let mut arena = ProximityArena::new();
    let centre = (13, 10);
    for (id, tile) in [(3, centre), (2, (10, 10)), (1, (17, 10)), (4, (18, 10))] {
        arena.insert_mobile(id, tile);
        arena.insert_structure(tile, id);
    }
    assert_eq!(arena.mobiles_in_range(centre, 16.0), [3, 2, 1]);
    arena.remove_mobile(2);
    arena.remove_structure((10, 10));
    arena.insert_mobile(4, centre);
    assert_eq!(arena.mobiles_in_range(centre, 16.0), [3, 1, 4]);
    assert_eq!(arena.structures_in_range(centre, 16.0), [centre, (17, 10)]);
}

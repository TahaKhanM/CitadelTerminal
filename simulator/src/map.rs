//! The 28×28 diamond splits at y = 14 (`MapBounds.java:9-70`).

pub const ARENA: i32 = 28;
pub const HALF: i32 = 14;

pub const EDGE_TOP_RIGHT: i32 = 0;
pub const EDGE_TOP_LEFT: i32 = 1;
pub const EDGE_BOTTOM_LEFT: i32 = 2;
pub const EDGE_BOTTOM_RIGHT: i32 = 3;

/// Diamond-bounds check — matches `MapBounds.java:54-70` scanline fill.
pub fn on_diamond(x: i32, y: i32) -> bool {
    if !(0..ARENA).contains(&x) || !(0..ARENA).contains(&y) {
        return false;
    }
    if y < HALF {
        // Bottom half: x ∈ [13 - y, 14 + y].
        x >= 13 - y && x <= 14 + y
    } else {
        // Top half: x ∈ [y - 14, 41 - y].
        x >= y - HALF && x <= 41 - y
    }
}

/// Follow `MapBounds.java:30-43` edge order. The bottom left runs from
/// (13, 0) to (0, 13). The other edges mirror it.
pub const EDGE_TILES_BOTTOM_LEFT: [(i32, i32); 14] = {
    let mut out = [(0, 0); 14];
    let mut i = 0;
    while i < 14 {
        out[i as usize] = (13 - i, i);
        i += 1;
    }
    out
};
pub const EDGE_TILES_BOTTOM_RIGHT: [(i32, i32); 14] = {
    let mut out = [(0, 0); 14];
    let mut i = 0;
    while i < 14 {
        out[i as usize] = (14 + i, i);
        i += 1;
    }
    out
};
pub const EDGE_TILES_TOP_LEFT: [(i32, i32); 14] = {
    let mut out = [(0, 0); 14];
    let mut i = 0;
    while i < 14 {
        out[i as usize] = (i, 14 + i);
        i += 1;
    }
    out
};
pub const EDGE_TILES_TOP_RIGHT: [(i32, i32); 14] = {
    let mut out = [(0, 0); 14];
    let mut i = 0;
    while i < 14 {
        out[i as usize] = (27 - i, 14 + i);
        i += 1;
    }
    out
};

/// Borrow the precomputed tiles in engine order.
#[inline]
pub fn edge_tiles_slice(edge: i32) -> &'static [(i32, i32)] {
    match edge {
        EDGE_BOTTOM_LEFT => &EDGE_TILES_BOTTOM_LEFT,
        EDGE_BOTTOM_RIGHT => &EDGE_TILES_BOTTOM_RIGHT,
        EDGE_TOP_LEFT => &EDGE_TILES_TOP_LEFT,
        EDGE_TOP_RIGHT => &EDGE_TILES_TOP_RIGHT,
        _ => unreachable!(),
    }
}

/// Return an owned copy of the edge tiles.
pub fn edge_tiles(edge: i32) -> Vec<(i32, i32)> {
    edge_tiles_slice(edge).to_vec()
}

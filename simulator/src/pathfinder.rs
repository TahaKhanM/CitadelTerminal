//! Incremental pathfinding on the diamond board. Each target edge owns a
//! distance field and a next-step cache. Obstacle updates invalidate cached steps.

pub use crate::map::{EDGE_BOTTOM_LEFT, EDGE_BOTTOM_RIGHT, EDGE_TOP_LEFT, EDGE_TOP_RIGHT};
use indexmap::IndexMap;
use std::collections::VecDeque;

// Status byte values (PathFinder.java:10-12).
pub const STATUS_INVALID: u8 = 0;
pub const STATUS_OPEN: u8 = 1;
pub const STATUS_WALL: u8 = 2;

// Direction byte values (PathFinder.java:13-17).
pub const NONE: u8 = 0;
pub const LEFT: u8 = 1;
pub const RIGHT: u8 = 2;
pub const DOWN: u8 = 3;
pub const UP: u8 = 4;

// getStep() last-move constants (PathFinder.java:351-353).
pub const SPAWNED: u8 = 0;
pub const HORIZONTAL: u8 = 1;
pub const VERTICAL: u8 = 2;

// Neighbour order breaks ties in the first filter (`PathFinder.java:19-21`).
pub const NEIGHBOR_X: [i32; 4] = [1, -1, 0, 0];
pub const NEIGHBOR_Y: [i32; 4] = [0, 0, 1, -1];
const PARENT_DIRECTION: [u8; 4] = [LEFT, RIGHT, DOWN, UP];

/// One distance field per target edge.
#[derive(Debug, Clone)]
pub struct PathFinder {
    pub dimension: i32,
    pub direction: (i32, i32),
    perfect_list: Vec<(i32, i32)>,

    pub status: Vec<u8>,
    pub parent_direction: Vec<i16>,
    pub pathlength: Vec<i16>,
    pub idealness_arr: Vec<i32>,
    visited: Vec<i32>,
    explored: Vec<bool>,
    perfect_lookup: Vec<bool>,

    current_queue: VecDeque<(i32, i32)>,
    frontier_queue: VecDeque<(i32, i32)>,
    start_search_at: VecDeque<(i32, i32)>,
    requires_validation: VecDeque<(i32, i32)>,

    /// A generation counter invalidates cached steps after a wall changes.
    /// The incoming direction matters when several steps have equal distance.
    step_cache: Vec<[(i32, i32); 3]>,
    step_cache_gen: Vec<[u32; 3]>,
    current_gen: u32,

    searched_best_idealness: i32,
    searched_curr_pathlength: i32,

    pub board_invalid: bool,
}

impl PathFinder {
    /// Construct a distance field for one target edge.
    pub fn new(
        dimension: i32,
        direction: (i32, i32),
        walls: &[(i32, i32)],
        perfect: &[(i32, i32)],
    ) -> Self {
        let size = (dimension * dimension) as usize;
        let mut pf = Self {
            dimension,
            direction,
            perfect_list: perfect.to_vec(),
            status: vec![STATUS_INVALID; size],
            parent_direction: vec![0i16; size],
            pathlength: vec![0i16; size],
            idealness_arr: vec![i32::MAX; size],
            visited: vec![i32::MAX; size],
            explored: vec![false; size],
            perfect_lookup: vec![false; size],
            current_queue: VecDeque::with_capacity(32),
            frontier_queue: VecDeque::with_capacity(32),
            start_search_at: VecDeque::with_capacity(32),
            requires_validation: VecDeque::with_capacity(32),
            searched_best_idealness: 0,
            searched_curr_pathlength: 0,
            board_invalid: true,
            step_cache: vec![[(0, 0); 3]; size],
            step_cache_gen: vec![[0; 3]; size],
            current_gen: 1, // 0 is the "never written" sentinel
        };

        // Triangular corners (PathFinder.java:62-70).
        let half = dimension / 2;
        for i in 0..half {
            for j in 0..half {
                if i + j >= half - 1 {
                    continue;
                }
                let idx1 = pf.index(i, j);
                let idx2 = pf.index(dimension - i - 1, j);
                let idx3 = pf.index(dimension - i - 1, dimension - j - 1);
                let idx4 = pf.index(i, dimension - j - 1);
                pf.status[idx1] = STATUS_WALL;
                pf.status[idx2] = STATUS_WALL;
                pf.status[idx3] = STATUS_WALL;
                pf.status[idx4] = STATUS_WALL;
            }
        }

        // Perfect (edge) tiles (PathFinder.java:71-76).
        for &(cx, cy) in perfect {
            let idx = pf.index(cx, cy);
            pf.perfect_lookup[idx] = true;
            pf.status[idx] = STATUS_OPEN;
            pf.pathlength[idx] = 0;
            pf.idealness_arr[idx] = i32::MAX;
        }

        // Initial walls (PathFinder.java:77-79).
        for &(wx, wy) in walls {
            let idx = pf.index(wx, wy);
            pf.status[idx] = STATUS_WALL;
        }

        pf
    }

    /// The engine maps out-of-bounds neighbours to the blocked origin.
    #[inline]
    pub fn index(&self, x: i32, y: i32) -> usize {
        if x < 0 || y < 0 || y >= self.dimension || x >= self.dimension {
            return 0;
        }
        (y * self.dimension + x) as usize
    }

    #[inline]
    fn swap_queues(&mut self) {
        std::mem::swap(&mut self.current_queue, &mut self.frontier_queue);
    }

    /// If the target edge is blocked, prefer progress along y, then x.
    fn idealness(&self, x: i32, y: i32) -> i32 {
        let idx = self.index(x, y);
        if self.perfect_lookup[idx] {
            return i32::MAX;
        }
        let x_id = if self.direction.0 == 1 {
            x
        } else {
            self.dimension - x - 1
        };
        let y_id = if self.direction.1 == 1 {
            y
        } else {
            self.dimension - y - 1
        };
        (y_id << 16) | x_id
    }

    /// Lower bound for the remaining path, used to prune the search.
    fn get_min_distance_from_idealness(&self, idealness: i32, x: i32, y: i32) -> i32 {
        let distance = |&(tx, ty): &(i32, i32)| (tx - x).abs() + (ty - y).abs();
        if idealness == i32::MAX {
            return self
                .perfect_list
                .iter()
                .map(distance)
                .min()
                .unwrap_or(i32::MAX);
        }

        // The engine uses dimension - id for both mirrored coordinates here.
        let x_id = idealness & 0xFFFF;
        let y_id = (idealness >> 16) & 0xFFFF;
        let tx = if self.direction.0 == 1 {
            x_id
        } else {
            self.dimension - x_id
        };
        let ty = if self.direction.1 == 1 {
            y_id
        } else {
            self.dimension - y_id
        };
        distance(&(tx, ty))
    }

    /// Store up to four three-bit parent directions for equally short routes.
    fn add_direction_to_mask(current_mask: i16, new_direction: u8) -> i16 {
        let mut i = 0i32;
        let mut mask = current_mask as u32;
        while i < 4 && (mask & (7u32 << (i * 3))) != 0 {
            i += 1;
        }
        mask |= (new_direction as u32) << (i * 3);
        mask as i16
    }

    #[inline]
    fn get_direction_from_mask(mask: i16, index: i32) -> u8 {
        let m = mask as u32;
        ((m & (7u32 << (index * 3))) >> (index * 3)) as u8
    }

    fn is_direction_in_map(mask: i16, direction: u8) -> bool {
        for i in 0..4 {
            if Self::get_direction_from_mask(mask, i) == direction {
                return true;
            }
        }
        false
    }

    /// Invalidate cells that depended on the newly blocked tile.
    pub fn put(&mut self, target_x: i32, target_y: i32) {
        let idx = self.index(target_x, target_y);
        if self.status[idx] == STATUS_WALL {
            return;
        }
        self.invalidate_step_cache();
        self.status[idx] = STATUS_WALL;
        for i in 0..4 {
            let nx = NEIGHBOR_X[i] + target_x;
            let ny = NEIGHBOR_Y[i] + target_y;
            if self.status[self.index(nx, ny)] != STATUS_OPEN {
                continue;
            }
            self.current_queue.push_back((nx, ny));
        }
        self.explored.fill(false);
        while let Some((cell_x, cell_y)) = self.current_queue.pop_front() {
            let cell_idx = self.index(cell_x, cell_y);
            // Edge tiles have no parents to invalidate.
            if self.status[cell_idx] == STATUS_OPEN && self.pathlength[cell_idx] == 0 {
                continue;
            }
            // Is the cell's pathlength still achievable via any neighbor?
            let cell_pl = self.pathlength[cell_idx];
            let mut found = false;
            for i in 0..4 {
                let nx = NEIGHBOR_X[i] + cell_x;
                let ny = NEIGHBOR_Y[i] + cell_y;
                let n_idx = self.index(nx, ny);
                if self.status[n_idx] != STATUS_OPEN || self.pathlength[n_idx] != cell_pl - 1 {
                    continue;
                }
                found = true;
                break;
            }
            if found {
                continue;
            }
            // Queue each reachable neighbour at most once.
            self.status[cell_idx] = STATUS_INVALID;
            for i in 0..4 {
                let nx = NEIGHBOR_X[i] + cell_x;
                let ny = NEIGHBOR_Y[i] + cell_y;
                let n_idx = self.index(nx, ny);
                if self.status[n_idx] != STATUS_OPEN || self.explored[n_idx] {
                    continue;
                }
                self.explored[n_idx] = true;
                self.current_queue.push_back((nx, ny));
            }
        }
    }

    /// The first removal since validation may shorten routes across the board.
    pub fn remove(&mut self, target_x: i32, target_y: i32) {
        let idx = self.index(target_x, target_y);
        if self.status[idx] != STATUS_WALL {
            return;
        }
        self.invalidate_step_cache();
        if self.idealness(target_x, target_y) == i32::MAX {
            self.status[idx] = STATUS_OPEN;
            self.pathlength[idx] = 0;
            self.idealness_arr[idx] = i32::MAX;
        } else {
            self.status[idx] = STATUS_INVALID;
        }
        if !self.board_invalid {
            self.board_invalid = true;
            for i in 0..self.dimension {
                for j in 0..self.dimension {
                    let pos = self.index(i, j);
                    if self.status[pos] != STATUS_OPEN {
                        continue;
                    }
                    if self.idealness(i, j) == i32::MAX {
                        continue;
                    }
                    self.status[pos] = STATUS_INVALID;
                }
            }
        }
    }

    #[inline]
    fn handle_parent(&mut self, x: i32, y: i32) {
        let idx = self.index(x, y);
        if !self.explored[idx] {
            self.explored[idx] = true;
            self.frontier_queue.push_back((x, y));
        }
    }

    /// Recompute distances for the affected region.
    fn idealness_search(&mut self, target_x: i32, target_y: i32) {
        self.explored.fill(false);
        self.visited.fill(i32::MAX);
        self.parent_direction.fill(0);
        self.start_search_at.clear();
        self.searched_best_idealness = i32::MIN;
        self.searched_curr_pathlength = 0;
        self.current_queue.push_back((target_x, target_y));
        let t_idx = self.index(target_x, target_y);
        self.explored[t_idx] = true;
        let mut distance_explored: i32 = 0;
        let mut current_best: i32 = i32::MAX;
        let mut open_found = false;
        self.visited[t_idx] = 0;

        while !self.current_queue.is_empty() {
            while let Some((cell_x, cell_y)) = self.current_queue.pop_front() {
                let cell_idx = self.index(cell_x, cell_y);
                let current_idealness = self.idealness_arr[cell_idx];

                // Keep open cells on tied paths, but prune unexplored detours.
                if open_found {
                    if self.status[cell_idx] != STATUS_INVALID {
                        if (self.pathlength[cell_idx] as i32) + distance_explored > current_best {
                            continue;
                        }
                    } else {
                        let min_dist = self.get_min_distance_from_idealness(
                            self.searched_best_idealness,
                            cell_x,
                            cell_y,
                        );
                        if min_dist + distance_explored >= current_best {
                            continue;
                        }
                    }
                }

                if self.status[cell_idx] == STATUS_OPEN {
                    let current_pathlength = self.pathlength[cell_idx] as i32;
                    if open_found && distance_explored + current_pathlength >= current_best {
                        if distance_explored + current_pathlength == current_best {
                            self.start_search_at.push_back((cell_x, cell_y));
                        }
                    } else {
                        open_found = true;
                        self.searched_best_idealness = current_idealness;
                        self.start_search_at.clear();
                        self.start_search_at.push_back((cell_x, cell_y));
                        self.searched_curr_pathlength = current_pathlength;
                        current_best = current_pathlength + distance_explored;
                    }
                    // A known path ends this branch.
                    continue;
                }

                for i in 0..4 {
                    let nx = NEIGHBOR_X[i] + cell_x;
                    let ny = NEIGHBOR_Y[i] + cell_y;
                    let n_idx = self.index(nx, ny);
                    if distance_explored < self.visited[n_idx] && self.status[n_idx] != STATUS_WALL
                    {
                        self.parent_direction[n_idx] = Self::add_direction_to_mask(
                            self.parent_direction[n_idx],
                            PARENT_DIRECTION[i],
                        );
                        self.visited[n_idx] = distance_explored + 1;
                    }
                    if self.explored[n_idx] || self.status[n_idx] == STATUS_WALL {
                        continue;
                    }
                    self.frontier_queue.push_back((nx, ny));
                    self.explored[n_idx] = true;
                }

                if open_found {
                    continue;
                }

                let cell_idealness = self.idealness(cell_x, cell_y);
                if cell_idealness > self.searched_best_idealness {
                    self.start_search_at.clear();
                    self.start_search_at.push_back((cell_x, cell_y));
                    self.searched_best_idealness = cell_idealness;
                    continue;
                }
                if cell_idealness != self.searched_best_idealness {
                    continue;
                }
                self.start_search_at.push_back((cell_x, cell_y));
            }
            distance_explored += 1;
            self.swap_queues();
        }
    }

    /// Walk back from the best reachable cells along the recorded parents.
    fn validate_steps(&mut self) {
        while let Some((target_x, target_y)) = self.requires_validation.pop_front() {
            let t_idx = self.index(target_x, target_y);
            if self.status[t_idx] == STATUS_OPEN {
                continue;
            }
            self.board_invalid = false;
            self.idealness_search(target_x, target_y);
            let mut current_path_length: i32 = self.searched_curr_pathlength;
            std::mem::swap(&mut self.current_queue, &mut self.start_search_at);
            self.explored.fill(false);

            'layers: while !self.current_queue.is_empty() {
                while let Some((cell_x, cell_y)) = self.current_queue.pop_front() {
                    let cell_idx = self.index(cell_x, cell_y);
                    if self.status[cell_idx] == STATUS_OPEN
                        && (self.pathlength[cell_idx] as i32) < current_path_length
                    {
                        continue;
                    }
                    self.idealness_arr[cell_idx] = self.searched_best_idealness;
                    self.status[cell_idx] = STATUS_OPEN;
                    self.pathlength[cell_idx] = current_path_length as i16;
                    if cell_idx == t_idx {
                        self.current_queue.clear();
                        self.frontier_queue.clear();
                        break 'layers;
                    }
                    let mask = self.parent_direction[cell_idx];
                    if Self::is_direction_in_map(mask, LEFT) {
                        self.handle_parent(cell_x - 1, cell_y);
                    }
                    if Self::is_direction_in_map(mask, UP) {
                        self.handle_parent(cell_x, cell_y + 1);
                    }
                    if Self::is_direction_in_map(mask, RIGHT) {
                        self.handle_parent(cell_x + 1, cell_y);
                    }
                    if Self::is_direction_in_map(mask, DOWN) {
                        self.handle_parent(cell_x, cell_y - 1);
                    }
                }
                current_path_length += 1;
                self.swap_queues();
            }
        }
    }

    /// Precompute steps on traversable tiles only. Querying a wall can mark
    /// it as reachable, corrupting subsequent searches.
    pub fn prewarm_step_cache(&mut self) {
        for y in 0..self.dimension {
            for x in 0..self.dimension {
                let idx = (y * self.dimension + x) as usize;
                if self.status[idx] == STATUS_WALL {
                    continue;
                }
                for d in 0..3u8 {
                    let _ = self.get_step(x, y, d);
                }
            }
        }
    }

    /// Select the next tile from the current cell and its four neighbours.
    /// Use the incoming direction to resolve equally short paths.
    #[inline]
    pub fn get_step(&mut self, unit_x: i32, unit_y: i32, prev_direction: u8) -> (i32, i32) {
        let idx = self.index(unit_x, unit_y);
        let direction = prev_direction as usize;
        let cacheable = direction < 3
            && (0..self.dimension).contains(&unit_x)
            && (0..self.dimension).contains(&unit_y);
        if cacheable && self.step_cache_gen[idx][direction] == self.current_gen {
            return self.step_cache[idx][direction];
        }

        // Include the current tile so a unit can stop on its target.
        let mut steps: [(i32, i32); 5] = [(unit_x, unit_y); 5];
        let mut step_count: usize = 1;
        self.requires_validation.clear();
        self.requires_validation.push_back((unit_x, unit_y));

        for i in 0..4 {
            let nx = NEIGHBOR_X[i] + unit_x;
            let ny = NEIGHBOR_Y[i] + unit_y;
            let n_idx = self.index(nx, ny);
            if self.status[n_idx] == STATUS_INVALID {
                self.requires_validation.push_back((nx, ny));
            }
            if self.status[n_idx] != STATUS_WALL {
                steps[step_count] = (nx, ny);
                step_count += 1;
            }
        }
        self.validate_steps();

        // Keep all shortest steps in neighbour order.
        let mut best = i16::MAX;
        let mut count = 0;
        for i in 0..step_count {
            let (x, y) = steps[i];
            let distance = self.pathlength[self.index(x, y)];
            if distance < best {
                best = distance;
                count = 0;
            }
            if distance == best {
                steps[count] = (x, y);
                count += 1;
            }
        }

        // Java's queue retains the last tile read when a filter empties it.
        let mut fallback = steps[count - 1];
        if count > 1 {
            let mut kept = 0;
            for i in 0..count {
                let (x, y) = steps[i];
                let same_axis = match prev_direction {
                    VERTICAL => x == unit_x,
                    HORIZONTAL | SPAWNED => y == unit_y,
                    _ => false,
                };
                if !same_axis {
                    steps[kept] = (x, y);
                    kept += 1;
                }
            }
            count = kept;
        }
        if count > 1 {
            fallback = steps[count - 1];
            let mut kept = 0;
            for i in 0..count {
                let (x, y) = steps[i];
                if self.direction.0 + unit_x == x || self.direction.1 + unit_y == y {
                    steps[kept] = (x, y);
                    kept += 1;
                }
            }
            count = kept;
        }

        let result = if count == 0 { fallback } else { steps[0] };
        if cacheable {
            self.step_cache[idx][direction] = result;
            self.step_cache_gen[idx][direction] = self.current_gen;
        }
        result
    }

    /// Invalidate all entries in constant time unless the generation wraps.
    #[inline]
    fn invalidate_step_cache(&mut self) {
        self.current_gen = self.current_gen.wrapping_add(1);
        if self.current_gen == 0 {
            self.step_cache_gen.fill([0; 3]);
            self.current_gen = 1;
        }
    }
}

#[inline]
pub fn edge_direction(edge: i32) -> (i32, i32) {
    match edge {
        EDGE_TOP_RIGHT => (1, 1),
        EDGE_TOP_LEFT => (-1, 1),
        EDGE_BOTTOM_LEFT => (-1, -1),
        EDGE_BOTTOM_RIGHT => (1, -1),
        _ => panic!("invalid edge id"),
    }
}

/// Construct one pathfinder per target edge.
pub fn make_pathfinders(
    dimension: i32,
    walls: &[(i32, i32)],
    edge_to_perfects: &IndexMap<i32, Vec<(i32, i32)>>,
) -> IndexMap<i32, PathFinder> {
    let mut out = IndexMap::with_capacity(4);
    for &edge in &[
        EDGE_TOP_RIGHT,
        EDGE_TOP_LEFT,
        EDGE_BOTTOM_LEFT,
        EDGE_BOTTOM_RIGHT,
    ] {
        let perfects = edge_to_perfects
            .get(&edge)
            .expect("edge_to_perfects missing edge id");
        out.insert(
            edge,
            PathFinder::new(dimension, edge_direction(edge), walls, perfects),
        );
    }
    out
}

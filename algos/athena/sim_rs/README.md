# Rust action-phase simulator

The search calls `simulate_action_phase_py(state_dict, config_path)` in [lib.rs](src/lib.rs). The optional [stdio worker](src/bin/sim_stdio.rs) accepts one JSON request per line and loads its configuration at startup. Both interfaces validate coordinates, unit types and player IDs, and reconstruct pending removal orders.

[The frame loop](src/sim.rs) resolves movement, shielding, breaches, self-destruction, targeting and removals. It stops when a player runs out of health, no mobiles remain, or the caller’s frame cap is reached. The Python binding caps a rollout at 200 frames. [Pathfinding](src/pathfinder.rs) caches the next step by position, direction and target edge. A change to the blocked tiles invalidates cached steps. [Targeting](src/systems.rs) retains insertion order and uses a bounding box to skip turrets without nearby enemies.

Health and shield arithmetic use `f32` to reproduce rounding in the Java engine. The [comparison rules](../sim/SIM_PARITY.md) distinguish final-state checks from comparisons against Java replay frames.

```bash
# From this directory, in an activated Python environment.
cargo test --locked --lib --tests
python -m pip install .
cargo bench --locked --bench throughput -- --quick
```

The benchmark clones a pre-warmed state for each iteration. The full version returns an owned result, while the lighter version leaves the result in the input state. Neither timing includes Python conversion, JSON parsing, opponent modelling or search.

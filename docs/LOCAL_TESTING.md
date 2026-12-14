# Local testing

Run from the repository root in a Python 3.11+ environment. The maintained platforms are macOS and Linux, including WSL.

F2 is self-contained. Oracle and the historical baselines use relative symlinks for shared files. To package one outside this checkout, copy its directory with `cp -RL` to follow those links.

## Portable checks

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
ALGO_UNDER_TEST=oracle_pure python tests/test_strategy_regressions.py
python algos/oracle_pure/tests/test_components.py
python algos/oracle_pure/tests/test_prior_parity.py
python algos/athena/tests/test_action_frame_utils.py
python algos/athena/sim/regression_runner.py --scope quick
./tools/test.sh algos/smart_oracle_F2
```

Run the two agent suites in separate processes because the competition upload format uses identical module names. The quick verification report under `replays/verification/` includes seeded synthetic positions. Missing ranked replay checks are reported as skipped.

## Native checks

```bash
cargo test --locked --manifest-path algos/athena/sim_rs/Cargo.toml --lib --tests
python -m pip install ./algos/athena/sim_rs
python -m algos.athena.sim.cross_validate --fuzz 10000 --seed 42
```

Rebuild the wheel after changing Rust. Use [the Criterion benchmark](../algos/athena/sim_rs/README.md) to measure simulation throughput separately from the cost of the Python search.

## Java matches

Java 10+ is required. Set `PYTHON_CMD` explicitly when the engine should use a particular environment. Worker count changes deadline pressure, so keep it fixed across comparisons.

```bash
export PYTHON_CMD="$(command -v python)"
./tools/run.sh algos/smart_oracle_F2 C1GamesStarterKit-master/python-algo
python tools/evaluate.py algos/smart_oracle_F2 --n 1 --workers 1 \
  --replace-opponents --opponents C1GamesStarterKit-master/python-algo
```

Omitting `--replace-opponents` adds the bundled starter and three baselines. Each evaluation prints the path to a private run directory containing a JSON report and the replays. To compare one run against the simulator, pass the exact directory printed by the evaluator.

```bash
python -m algos.athena.sim.validate --full "$RUN_DIR"/vs_*/*.replay
```

A terminal replay must have a valid engine winner. Engine failures, bot crashes, timeouts and missing requested opponents make an evaluation incomplete and produce a nonzero exit code. Rates use completed games, including ties as non-wins. The report uses null when no games completed. Wilson intervals assume independent outcomes and can overstate precision when fixtures are repeated.

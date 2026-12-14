# Citadel Terminal

[![Verify simulation and evaluation](https://github.com/TahaKhanM/CitadelTerminal/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/TahaKhanM/CitadelTerminal/actions/workflows/verify.yml)

A Python agent for [Correlation One’s Terminal](https://terminal.c1games.com/) uses a Rust simulator to choose a deployment before the opponent reveals theirs. The main research question is how to spend an **11-second search budget** across more candidate plans, more opponent responses and a second turn of simulation.

## The decision rule

[Enumeration](algos/smart_oracle_F2/oracle_core/enumerator.py) combines structure layouts with mobile deployments, including the option to save resources. A cap of 2,500 plans makes the search sensitive to template order. A separate probe launches five scouts through each friendly layout to detect routes blocked by the agent’s own structures.

[Opponent modelling](algos/smart_oracle_F2/oracle_core/opponent_model.py) combines counts from 427 development replays, actions observed in the current match and a few synthetic responses. The model ranks affordable actions by weight. A seeded draw chooses a free tile within each launch region.

[Search](algos/smart_oracle_F2/oracle_core/search.py) screens plans against one response and keeps up to 30. On the second pass it scores each plan against up to six responses using

```text
score = mean(utility) − 0.1 × sample_standard_deviation(utility)
```

[Utility](algos/smart_oracle_F2/oracle_core/value.py) rewards health, breaches, surviving structures and reserves. It penalises unproductive spending and blocked routes. The scenario weights choose the shortlist, while the score gives each selected scenario equal weight. The spread penalty measures sensitivity to that particular set of responses. It has no probabilistic confidence interpretation.

If time remains, the top three plans get a second turn against the leading response. The search blends 60% of the first-turn score with 40% of the projected score. An interrupted projection leaves the one-turn ranking intact.

## Verification

| Check | Recorded result |
|---|---|
| Python against Rust | 10,000 synthetic positions with seed 42, no differences under the [comparison rules](algos/athena/sim/SIM_PARITY.md) |
| Python against Java | 2,540 action frames across 55 turns in two local matches, no differences in the 23 checked fields |
| F2 against the starter | Both sides completed without engine-reported crashes or timeouts. F2 finished on 38 and 31 HP. [Run record](docs/verification/2026-12-14.json) |
| Native throughput | About 4,700 rollouts/s in a short [Criterion benchmark](algos/athena/sim_rs/benches/throughput.rs) on a fixed midgame state with 108 structures and five mobiles |

The starter games check integration. They give little information about strength against unseen opponents. The strongest evidence for the search design would come from freezing the templates and prior, then evaluating on a separate pool with paired sides and seeds. The original ranked replay corpus is absent from this checkout.

## Run locally

Use Python 3.11+ on macOS, Linux or WSL. NumPy runs the portable simulator. The optional native extension needs Rust, and full games need Java 10+.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests
./tools/test.sh algos/smart_oracle_F2

# Build the native extension and compare it to the reference.
python -m pip install ./algos/athena/sim_rs
python -m algos.athena.sim.cross_validate --fuzz 1200 --seed 42

# One game per side against the bundled starter.
python tools/evaluate.py algos/smart_oracle_F2 --n 1 --workers 1 \
  --replace-opponents --opponents C1GamesStarterKit-master/python-algo
```

Every engine process gets a private copy of the [competition config](configs/competition-game-configs.json). Each evaluation writes its own replay directory and JSON report. [Local testing](docs/LOCAL_TESTING.md) covers replay validation and benchmarks.

## Competition context

Team Wick was **TAHA and Rham**. Muhammad Taha worked on the search, simulator integration and replay tooling. A [reconstructed snapshot](docs/research/competition/CITADEL_LEADERBOARD.md) on 26 April 2026 put Wick fifth by observed team peak rating with the earlier Oracle agent. The snapshot predates the deadline and cannot establish final placement.

The [competition-era revision](https://github.com/TahaKhanM/CitadelTerminal/tree/ce2142efe5c516f759410b3178bfe30907224377) predates the [correctness changes](docs/ENGINEERING_REVIEW.md) on this branch. The engine, starter agent and game library come from [Correlation One’s starter kit](https://github.com/correlation-one/C1GamesStarterKit) and remain subject to its [licence](C1GamesStarterKit-master/License.md), including restrictions on commercial use.

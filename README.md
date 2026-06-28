# Citadel Terminal

Rham and I entered the April 2026 challenge as **Wick**. I was selected as a **top-five finalist** from over 1,000 applicants. I wrote the search, simulator integration and replay tools.

- **Our Oracle entry went 21–3.** Four wins came against the introductory bots. On 26 April 2026 its rating of 2,167 was the highest among the 92 active agents in [this snapshot](https://github.com/TahaKhanM/CitadelTerminal/blob/721c0be97c9384cd164ad6ca3bea5d635e56003e/docs/research/competition/citadel_leaderboard_algo.json#L1-L24). The [matches](https://github.com/TahaKhanM/CitadelTerminal/blob/721c0be97c9384cd164ad6ca3bea5d635e56003e/docs/research/competition/citadel_matches.json) show our record before the deadline. The snapshot doesn’t establish a final ladder rank.
- **The Python simulator matched all 13,046 action frames** in ten local games against the starter. I checked 23 fields per frame against the Java engine, including health, resources, unit positions and combat events.

This repository contains **F2**, the June revision of Oracle. The [earlier agents and competition research](https://github.com/TahaKhanM/CitadelTerminal/tree/721c0be97c9384cd164ad6ca3bea5d635e56003e) are in Git history.

## How F2 plays a turn

Both players choose their moves in secret. I gave F2 eleven seconds to decide what to build, where to send units and whether to save resources for the next turn.

1. **Read the board.** Start at [`on_turn`](agent/algo_strategy.py). The [state adapter](agent/policy/state_adapter.py) preserves unit IDs and placement order. Two identical boards can play out differently if the older turret fires first.
2. **Predict the reply.** The [opponent model](agent/policy/opponent_model.py) uses counts from 427 development replays until the first enemy breach. After three comparable turns it cuts the historical weight by 80%. Once the opponent breaches, F2 relies on this match and a few fixed attack patterns.
3. **Build a shortlist.** The [enumerator](agent/policy/enumerator.py) pairs layouts with attacks, up to 2,500 plans. Each layout gets a chance to save its mobile points. I also send five scouts through the layout in an empty opposing half to catch walls that block my own route.
4. **Compare plans.** The [search](agent/policy/search.py) screens plans against one reply, then compares the best 30 against up to six. The [score](agent/policy/value.py) rewards health, surviving structures and reserves. F2 ranks plans by their mean score minus a tenth of the sample standard deviation. A plan has to finish every reply in that pass to qualify.
5. **Look one turn ahead.** When time allows, the top three face the leading reply again. I weight the first turn at 60% and the projection at 40%. If time runs out halfway through, F2 keeps the one-turn ranking.

## Inside the simulator

The [Python reference](agent/sim/pysim.py) exposes each frame for replay comparison. The [Rust implementation](simulator/src/sim.rs) runs the same turn inside the search. Both read the [competition rules](agent/data/game-configs.json) and use 32-bit floats to match Java rounding. Rust loads the rules once and reuses them across candidate boards.

The [pathfinder](simulator/src/pathfinder.rs) caches the next step for a tile, incoming direction and destination edge. Removing a wall invalidates those steps. That matters when deciding whether to sell a structure to open a route.

A turret destroyed by a blast still gets its last shot that frame. I check the events as well as the final board to catch differences like this. The [replay check](tools/validate.py) ignores the order of shield, damage, death and self-destruct events but preserves duplicates. It matches mobile units by identity and allows their health to differ by one step in 32-bit floating point.

## Try it

From the repository root, use Python 3.12 on macOS or Linux. The first two commands run a turn in Python. Building the search extension requires Rust and Cargo. Running matches requires Java 10 or later.

```sh
python -m pip install -r requirements.txt
python -m tools.smoke_algo
python -m pip install ./simulator
python -m tools.compare --positions 10000 --seed 42
python -m tools.evaluate
```

[Evaluation](tools/evaluate.py) plays one game on each side against the starter. It saves the match summary and replays together. To inspect a run, pass its replay files to [the frame comparison](tools/validate.py), for example `python -m tools.validate replays/evaluate_*/vs_starter/*.replay`.

F2 and the [starter opponent](engine/starter/algo_strategy.py) share a [Python library](agent/gamelib/) for reading the board and sending commands. Upgrading a structure preserves the damage it has taken and cancels any pending removal. For structures still awaiting removal, the simulator tracks the start turn and remaining health to calculate the refund.

The engine comes from [Correlation One](https://github.com/correlation-one/C1GamesStarterKit). I adapted their starter policy and game library. Their [licence](engine/License.md) restricts commercial use.

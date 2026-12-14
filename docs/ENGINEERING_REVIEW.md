# Changes after the competition

The [competition revision](https://github.com/TahaKhanM/CitadelTerminal/tree/ce2142efe5c516f759410b3178bfe30907224377) and the [September verification run](verification/2026-09-08.json) describe earlier versions. The current implementation changes the decisions made under the same time budget.

## Search and state

A timed-out comparison used to retain whatever scenario scores had arrived. A plan with one favourable result could beat another tested against the whole set. Both policies now require complete scenario coverage for each ranked plan. The second-turn pass keeps its results only when every finalist finishes. Its first-turn term preserves the full scenario score. The continuation repeats the leading response, including demolishers and interceptors, subject to the next turn’s available points.

The previous callback waited for phase 2 to update the opponent model, but the starter library forwards only phase 1 action frames. The next deploy callback records the completed turn once, including turns with no mobile deployments.

The state adapter retains engine IDs, pending removal dates and placement order. Upgrades preserve absolute damage and replace the old structure’s removal order. A new wall excludes its tile from the launch list. Breachers disappear from the mobile list during cleanup, so the oracle estimates breach counts using health changes. This is valid for the checked ruleset because every mobile inflicts one point of player damage.

## Verification

The [December run](verification/2026-12-14.json) used a release build of the PyO3 extension and the bundled Java engine. During development, comparing three local replays exposed 43 frames with reversed attack events. Python grouped turrets by side, but the engine emitted events in creation order. A [synthetic regression](../tests/test_simulation.py) puts the older turret on player two so this distinction remains testable without ranked replays.

[Evaluation](../tools/match_runner.py) reads the engine’s winner even when final health is equal. Sampling compute time from deploy frames shifted all timings back one turn and omitted the final decision. The first action frame of each turn includes the current decision. In the recorded matches these times sum to the engine totals for both players.

## Evidence limits

The offline prior groups every replay in the zero-breach band. Outside this band, decisions rely on current-match observations and synthetic responses. The [experimental prior](../algos/oracle_pure/README.md) trades a richer context for fewer observations per bucket. [Shared-opponent results](research/competition/oracle_full_pairwise_analysis.md) illustrate why a strong local result can change when the opponent mix changes.

The [earlier development reports](https://github.com/TahaKhanM/CitadelTerminal/tree/eb6918161cad92c91e05f4069480e8cf7adeedff/docs/devlog) contain exploratory comparisons and rejected variants. Several predate the corrected outcome parser. Only a prospective comparison with frozen opponent and seed selection can estimate performance on that population.

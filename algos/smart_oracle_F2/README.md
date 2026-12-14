# F2 search policy

The entry point is [algo_strategy.py](algo_strategy.py). Each turn supplies a deploy snapshot and a stream of action frames. The next deploy callback records the previous opponent response against the resources available **before** either player spent anything.

## When to narrow the response set

A fixed defence can be exploited by repeatedly attacking the same tile. F2 looks for both of these signals before changing its search.

* [Spawn concentration](oracle_core/opp_classifier.py) requires at least eight mobile spawns in four or more of the last ten turns. One tile must account for at least 60% of those spawns.
* [Breach concentration](oracle_core/funnel_detector.py) requires at least six breaches. Among the latest twelve, at least 75% must lie in one zone and at least 40% on one tile.

The agent adds zone-specific defence templates and favours responses from plausible launch regions. If the filter removes every response, search keeps the unfiltered set. It can still misclassify an opponent that switches its strategy after the window fills.

[Four historical losses](VARIANT_SMART_ORACLE_F2_REPORT.md) motivated these thresholds. The same matches informed the design, so detecting their patterns after tuning measures in-sample fit.

## Execution

[Search](oracle_core/search.py) uses the [Rust simulator](../athena/sim_rs) through PyO3 when available. The standalone directory includes the Python reference and the starter game library so it also runs without a compiled extension. Slower backends can change how much of the candidate list is evaluated.

```bash
# Run from the repository root.
./tools/test.sh algos/smart_oracle_F2
python tests/test_strategy_regressions.py
```

The bundled starter library is covered by [Correlation One’s licence](../../C1GamesStarterKit-master/License.md).

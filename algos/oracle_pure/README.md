# Oracle baseline

This directory contains the earlier policy used for comparison with [F2](../smart_oracle_F2). Both agents screen candidate deployments and simulate a shortlist against representative responses. Oracle ranks by mean utility. F2 adds a dispersion penalty, a route probe and a response to concentrated attacks.

The deployed [prior](data/opp_model_priors.json) contains 40 buckets. An [experimental prior](data/opp_model_priors.M1_breach_context.json) further split observations by breach history, yielding 116 buckets. That split reduced the counts available to estimate early responses. The experiment was set aside after mixed development results. The [prior test](tests/test_prior_parity.py) checks that the experimental version retains the baseline’s keys and signature coverage. It does not compare playing strength.

```bash
# Run from the repository root.
ALGO_UNDER_TEST=oracle_pure python tests/test_strategy_regressions.py
python algos/oracle_pure/tests/test_components.py
python algos/oracle_pure/tests/test_prior_parity.py
```

Oracle shares its simulator, adapter and starter library with F2 through relative symlinks. Run it from this checkout, or use `cp -RL algos/oracle_pure /path/to/copy` to create a self-contained copy.

The bundled starter library is covered by [Correlation One’s licence](../../C1GamesStarterKit-master/License.md).

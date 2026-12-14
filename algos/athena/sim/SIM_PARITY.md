# What the simulator checks

## Replay comparison

[validate.py](validate.py) reconstructs the deploy state of each turn from the Java replay. It restores unit creation order using numeric IDs, applies that turn’s deploy events, then compares the Python simulation with the observed action frames. Each turn begins from the recorded state, so this check cannot establish that a policy would have chosen the same actions.

The comparison requires equal frame counts. The following 19 columns must match after normalising float32 fields and applying the [event ordering rules](event_canonical.py).

* Both players’ HP, structure points and mobile points
* Both players’ structures, pending removals and upgrade markers
* Attack, breach, death, melee, movement, shield and spawn events

The two mobile lists, damage and self-destruction allow residual differences on fewer than 1% of frames. Multiple differing fields on the same frame count once. The tolerance reflects sensitivity to Java collection order. The automated check measures frequency and cannot establish the cause of a difference. The full command also checks a historical throughput threshold of 50 turns/s, so machine load can affect the exit status.

Two local games in [December 2026](../../../docs/verification/2026-12-14.json) covered 2,540 frames with zero differing fields. The [April comparison](../../../docs/verification/replay_metrics.md) used a separate set of 23 ranked matches. It recorded 87,677 frames with exact agreement in the 19 strict columns. The old validator summed differences by column and recorded 262 residual differences. The original ranked corpus is unavailable here.

## Synthetic checks

* [fuzz.py](fuzz.py) compares the final states reached by Python’s fast and instrumented paths. Twelve generators cover empty boards, walls, shields, attacks and other cases. Historical large runs are preserved for [seed 42](PARITY_REPORTS/fuzz_1M_s42.md) and [seed 17](PARITY_REPORTS/fuzz_1M_s17.md).
* [cross_validate.py](cross_validate.py) sends the same input to Python and Rust. Player balances and surviving structures must match. It compares surviving mobiles by ID, location, owner and type, with a one-ULP allowance on health and shield. These checks do not establish equality of every intermediate event.
* [The attack profile](PARITY_REPORTS/attack_profile_2026-04-24.md) records the cost of candidate selection in an older single-fixture benchmark. Benchmark results depend on hardware, compile flags, initial state and cache warm-up.

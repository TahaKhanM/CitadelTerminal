# Engine behaviours that affect replay agreement

The references below identify methods in the bundled Java engine. The
[Python reference](../../../algos/athena/sim/pysim.py) and [Rust frame systems](../../../algos/athena/sim_rs/src/systems.rs) implement these rules.

## Resources

* A breach awards the unit’s metalForBreach value. The competition config omits the older coresForPlayerDamage rule. Adding a second reward for lost health would double count the same event (BreachSystem.java, line 27).
* An upgrade overrides only the fields present in its configuration. A support inherits its four-point cost. A wall explicitly specifies a two-point upgrade (Config.java, lines 99–189).
* Resource balances are rounded to tenths. The engine multiplies in single precision and breaks ties toward positive infinity. For example, 0.25 becomes 0.3 and −0.25 becomes −0.2 (PlayerStats.java, lines 151–153).

## Movement and targeting

A mobile finishes navigating when the pathfinder returns its current tile.
It scores only if that tile belongs to its assigned edge
(NavigateToEdgeSystem.java, lines 46–56). A lethal breach ends the action
phase after that frame, even when other mobiles remain (GameMain.java, line 301).

After distance and effective health, ties favour the target closer to the
attacker’s starting edge, then the one farther from the centre line.
The last tie-break uses the larger numeric unit ID
(TargetAndAttackSystem.java, lines 80–87).

## Replay order

The Java collision set can yield a different iteration order across runs.
The [event comparator](../../../algos/athena/sim/event_canonical.py) preserves
multiplicities for damage, shield, death and self-destruction. Attack order
is checked directly. Creation order must be preserved across both players.

# Why F2 looks for concentrated breaches

Four losses on 27 April 2026 exposed a delay in the previous policy. Its classifier had identified a concentrated opponent, but the defence switch still waited for ten breaches and ignored the centre. The table preserves the original replay observations. The score column records the development log’s point totals.

| live loss | opp | result | top breach tiles | detector verdict (old MIN=10) | first detection turn |
|---|---|---|---|---|---|
| 15318198 | fluffffy | 37-42 (46t) | (25,11)×15, (24,10)×14, (23,9)×13 — 100% RIGHT | `right` | turn 32 |
| 15318231 | funnel-rush-v6 | 3-40 (71t) | **(16,2)×20** (CENTER), (1,12)×12, (2,11)×8 | `None` then briefly `left` | turn 68 |
| 15318300 | funnel-rush-v8 | 5-44 (79t) | (5,8)×20, (6,7)×13, (4,9)×11 — 100% LEFT | `left` | turn 38 |
| 15318661 | SwitchV4 | 6-42 (70t) | (2,16)×41 — LEFT (smart_F=P2) | `left` | turn 63 |

F2 reduces the minimum to six breaches, includes the centre and adds defence templates near the observed gaps. The [classifier](oracle_core/opp_classifier.py) and [detector](oracle_core/funnel_detector.py) still need to agree. These cases motivated the changes and cannot independently measure their effect.

## Historical development panel

These were mostly one-sided tests against opponents already used in development. The original log contained an opponent crash and an ambiguous equal-points entry. Both are identified below. No aggregate win rate is inferred.

| opponent | result | turns | points | comparison vs smart_F |
|---|---|---|---|---|
| `oracle_pure_M1Lite_IS6_upload` (base) | equal points, P1 adjudicated winner | 33 | 42-42 | matches baseline |
| `oracle_pure_M1Lite_VD_upload` | **W** | 59 | 42-37 | F also won 45-36 |
| `oracle_pure_M1Lite_upload` (M1Lite) | **W** | 47 | 43-38 | same result as F |
| `funnel_INTER` | **W** | 100 | 14-0 | same result as F |
| `funnel-rush-v9` | **W** | 22 | 41-0 | same result as F |
| `funnel-crush` | **W** | 23 | 40-1 | same result as F |
| `v13_second_ring` | **W** | 71 | 42-38 | smart_F won 48-7 (slight regression in margin) |
| `heuristic_v1` | **W** | 53 | 45-4 | same result as F |
| `Lostkids/python-2l-aet` | **W** | 37 | 42-9 | same result as F |
| `Lostkids/python-2l-md` | **W** | 44 | 41-0 | first recorded test |
| `Lostkids/python-algo` | **W** | 30 | 43-6 | first recorded test |
| `terminal-c1/python-algo` | **W** | 27 | 42-10 | first recorded test |
| `terminal_c1_gt/python-algo` (Harvard/GT) | invalid, opponent crashed | 0 | 41-0 | algo crashed at startup — incompatible with Citadel rules |

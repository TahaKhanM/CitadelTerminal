# Search strategy design notes

Historical candidate designs considered before the search-based agent. Proposals here are not measured results; see the root README and dated verification records for the implemented system.

## § A — Strategy Brainstorm

### The game, re-framed mathematically

Citadel Terminal is an **imperfect-information extensive-form game with simultaneous moves** but a **deterministic resolution function**. Each turn both players commit an "army plan" blind, then a deterministic engine (shield → move → attack → cleanup, per frame) resolves it. The resolved state is fully observable.

This means:
- **Given a forward simulator of the action phase, any candidate plan can be evaluated exactly.** This is the single biggest lever v1-v13 leaves on the table.
- Action space factorises: `plan = (structure_ops, mobile_ops)`, and within each, positions are discrete over ≤392 tiles × ≤6 unit types × {upgrade, build, remove}.
- Time horizon ≤100 turns; MP decays geometrically (γ=0.75) so the *optimal spending schedule* has a clean analytical structure.
- Compute budget is **15,000 ms/turn**; v13 uses **~47 ms max, ~15 ms mean**. Roughly **300–1000× headroom** unused.

The 300× headroom is the entire argument for switching away from rule-based. Everything below exploits it.

---

### Tier 0 — Foundation (prerequisite for Tiers 2-4)

**Idea 0.1: In-process forward simulator**
Port the engine's per-frame loop (shield → move → attack → cleanup; Euclidean ranges; targeting priority from TARGETING_AND_PATHING.md (`TARGETING_AND_PATHING.md`, historical workspace artifact)) into `gamelib_ext/simulator.py`. Inputs: a `GameState`-like snapshot + a list of (player, action) commits. Output: resolved state + per-frame event log (damage dealt, breaches, deaths).
- Rebuild `find_path_to_edge` as a cached BFS keyed by the wall-set fingerprint.
- Skip the JVM completely; target <2 ms per full-action-phase sim on Python.
- This single tool unlocks Tiers 2, 3, and parts of 4.

**Idea 0.2: Action-space discretiser**
Define a `Plan` as a small named-tuple: `(structure_adds, upgrades, removals, mobile_spawns)`. Provide a generator that emits a ranked shortlist of ~20 candidate plans from any state (budget-feasible, non-trivial, not dominated). This shrinks a 10^6-candidate space to something searchable.

---

### Tier 1 — Analytical / Mathematical (closed-form, no search)

**Idea 1.1: Kill-curve differential equation for Scout waves**
Along a known path, the number of alive scouts N(s) at arc-length s obeys

```
dN/ds = −( Σ_turret covers(s) * dmg(turret) ) / (scout_hp_eff · v_scout)
```

Solve analytically given upgraded-turret placement → **closed-form predictor of "how many scouts survive a given defense"**. Extend with Support shield by replacing `scout_hp_eff ← 15 + Σ 1+0.7y_i` for reachable supports. Makes offense-sizing deterministic — no more "spawn when MP ≥ 10x cost" heuristics.

**Idea 1.2: Defense layout as Integer Linear Program**
Variables: `b_{t,p} ∈ {0,1}` = "place unit type t at tile p", `u_{t,p} ∈ {0,1}` = "upgrade it". Constraints: SP budget, tile exclusivity, spawn-edge clearance, adjacency rules. Objective: minimise `max_{enemy_path P} Σ_{tile on P} enemy_breach_weight(tile) · (1 − coverage_probability(tile))`. Solve with `pulp` (CBC) — small enough to solve in <1 s. Re-solve every 3-5 turns when SP accumulates or enemy structure map changes.

**Idea 1.3: MP accumulation optimiser**
MP follows `MP_{t+1} = 0.75·MP_t + (1 + ⌊t/5⌋)` plus breach bonuses. Closed-form solution for "given current MP and future income schedule, when is the peak MP if I skip spending for k turns?" Use this to pick **optimal burst turns** for Scout rushes instead of the current "spawn when MP ≥ 10x cost" threshold. Solves the offensive-timing problem with calculus, not if-statements.

**Idea 1.4: Economic Pareto frontier**
For every (SP, MP) budget at turn t, precompute (offline, once) the Pareto-optimal allocation between (defense layout quality) and (offense wave strength). At runtime look up the frontier; pick a point on it weighted by current HP delta. Replaces all hand-tuned "upgrade schedule" code with a table lookup.

---

### Tier 2 — Search-Based (use the 300× headroom)

**Idea 2.1: 1-ply expectimax over the shortlisted plan set**
For each candidate plan from the discretiser: simulate against a fixed-policy opponent model (e.g. "opponent plays its mean historical plan"). Pick the plan with highest simulated HP delta. At ~2 ms/simulation × 20 plans = 40 ms/turn. Pure win.

**Idea 2.2: 2-ply minimax with action pruning**
Us → opponent → us. Prune each layer to top-5 plans by a heuristic evaluator (closed-form HP delta estimate from 1.1). Leaves: 5×5 = 25 full simulations. At 10 ms each = 250 ms/turn — well within budget.

**Idea 2.3: MCTS with UCB1**
Root = current state. Actions = shortlisted plans. Rollout policy = a cheap heuristic bot (v13-like) playing against itself until turn 100 or HP=0. Budget 500 rollouts/turn. Accumulated value estimates give a principled plan-ranking. More robust to opponent variance than minimax.

**Idea 2.4: Model-predictive control (MPC) with receding horizon**
Plan a full 5-turn sequence every turn, then only commit turn-1 and re-plan. Horizon depth lets us "bank MP for 3 turns, then burst on turn 4" emerge naturally from the optimiser without hand-coding the saving behaviour. Use beam search (width 10, depth 5) with the forward simulator as rollout.

---

### Tier 3 — Opponent Modelling

**Idea 3.1: Archetype classifier**
After turns 2-3, classify the opponent into one of ~6 archetypes (`scout_rush`, `demo_line`, `turret_castle`, `support_caravan`, `corner_spammer`, `balanced`) via a hand-crafted decision tree over observed features: turret count, wall density, front-row occupancy, first spawn edge, mobile type. Maintain one precomputed counter-strategy per archetype. Zero online compute. Should beat any fixed opponent ≥75 %.

**Idea 3.2: Bayesian opponent-policy posterior**
Treat opponent as a mixture over K base policies. Maintain `p_i(t) = P(opponent uses policy i | observations up to t)` with Bayesian updates frame-by-frame. Best-respond against the posterior. Handles opponents that switch phases mid-game (defensive → aggressive).

**Idea 3.3: Online no-regret learner (Hedge / CFR-lite)**
Keep a small strategy portfolio (~10 pure strategies). Each turn, play a Hedge-weighted mixture; update weights by "counterfactual regret" = "simulated HP delta if I'd played pure strategy i vs observed actual HP delta". Converges to equilibrium against self-play and exploits fixed opponents fast.

**Idea 3.4: Spawn-edge prediction from breach history**
Fit a simple Markov chain over opponent's spawn-edge choices per turn. Use the prediction to pre-position interceptors and to skew defense placement toward the predicted lane. Takes 2 KB of state, 30 lines of code, likely worth +30-50 ELO on its own.

---

### Tier 4 — Learning / Meta-Optimisation (offline)

**Idea 4.1: Evolutionary hyperparameter tuning over v13's knobs**
v13 has ~20 magic numbers (turn thresholds, position lists, upgrade priorities). Run CMA-ES offline with fitness = win rate in a mini-tournament against opp_scout_rush + opp_demo_line + opp_turret_castle + v12. ~1000 evaluations × 3 games each = one overnight run. Likely +40 ELO with zero algorithmic change.

**Idea 4.2: Self-play reinforcement learning**
Implement a lightweight PPO loop: state = (board tensor, resources, turn); action = categorical over ~30 plan templates; reward = HP delta. Train 10 k episodes. Export policy weights as numpy; inference = one 3-layer MLP forward pass (<0.5 ms). This is how the Rust #1 likely works.

**Idea 4.3: Imitation learning from own wins**
Take every winning replay, label each turn's action. Train a policy to imitate. Dead simple, gives a fast neural prior usable as the rollout policy inside MCTS (2.3).

**Idea 4.4: AlphaZero-style self-play with tree search**
MCTS rollouts guided by a policy net (what plan is likely good) + value net (is this state winning). Overkill to implement from scratch but the canonical "beat everyone" design.

---

### Tier 5 — Advanced Offensive Mechanics (unexplored in v1-v13)

**Idea 5.1: Support caravan offense**
None of v1-v13 use Supports. An upgraded Support at Y=13 grants `1 + 0.7·13 = 10.1` shield per Scout, range 7. Four back-row upgraded supports → +40 shield/Scout → each Scout has **effectively 55 HP**, not 15. A 10-Scout wave becomes 550 effective HP — enough to break any defense short of 8+ upgraded turrets. Cost: 32 SP, achievable by T12. **This is the single most-exploitable gap in current strategy.**

**Idea 5.2: Demolisher train behind Support screen**
Demolishers have 5 HP (glass cannon) but 8 dmg/frame at range 4.5. A single upgraded Support adds +10 HP (3× original). A caravan of 4 Supports + 3 Demolishers = 3 × (5+40) = 135 effective HP dealing 24 dmg/frame from range 4.5. Blows through upgraded walls and turrets from outside their range.

**Idea 5.3: Interceptor screen + Scout backline**
Interceptors (40 HP, 20 dmg vs mobile, 0 vs structure) are useless offensively alone — but deployed as a *screen*, they eat turret fire AND kill any enemy interceptors, letting scouts behind score freely. Mixed-unit waves are not in any v1-v13 strategy.

**Idea 5.4: Scripted self-destruct chains**
A self-destructing mobile deals its full starting HP as damage in a 1.5 Euclidean radius. A Scout that has travelled ≥5 tiles and is then forced to a dead-end SDs for 15 dmg to adjacent enemy structures. Deliberately engineer paths that force SD in the enemy's back row via temporary wall placements → zero-MP structure damage.

**Idea 5.5: Path-engineering via own walls**
Place and remove walls to *force* our own mobiles to take specific paths (longer but safer, or short but high-yield). The engine recomputes paths each frame, so mid-action phase our removal refunds + reroutes are allowed. Completely unused.

**Idea 5.6: Removal-and-rebuild adaptive defense**
Refund is 0.9 × cost × (HP/maxHP). A healthy unupgraded turret refunds 1.8 SP of 2 SP cost. Net cost of relocating = 0.2 SP. If breach patterns show the enemy is attacking the left 80 % of the time after T10, remove right-side turrets, rebuild them on the left. Currently no v1-v13 ever *removes* a structure.

---

### Tier 6 — Exotic / Clever

**Idea 6.1: Compute-budget adversarial exploitation**
We use 47 ms / turn. If the opponent uses ~2 s / turn (realistic for deep-search bots), we can *deliberately create high-branching states* (many mobile types, ambiguous pathing) to push them toward their 15 s timeout. Each second past 15 s costs them 1 HP.

**Idea 6.2: Opening book**
Precompute the perfect first 4-8 turns against each identified archetype. Ship them as a lookup table. Most human-designed algos are deterministic in the opening — a tailored counter-opening gives free HP in T0-T8.

**Idea 6.3: Endgame HP optimiser**
From T90 onward, the game is a timed HP-delta problem, not a win-the-breach problem. Switch policies: maximise own HP gain per remaining turn, ignore long-horizon defense investment. v1-v13 have no endgame distinction.

**Idea 6.4: Mirror-match asymmetry exploitation**
In self-play, v13 likely has deterministic tiebreakers that favour one side (engine's `MOST_RECENTLY_CREATED` target-priority interacts with spawn order). Identify and exploit.

---

### Recommended build order (highest-EV first)

1. **Tier 0 forward simulator** (gate for everything else) — 1-2 days
2. **Tier 5.1 Support caravan offense** — cheap, huge ELO gain, no simulator needed — half a day
3. **Tier 3.1 archetype classifier + 4 counters** — 1 day
4. **Tier 2.1 1-ply expectimax** using simulator — half a day
5. **Tier 1.2 ILP defense solver** — 1 day
6. **Tier 3.4 spawn-edge Markov predictor** — half a day
7. **Tier 4.1 evolutionary tuning on all the above** — overnight
8. **Tier 2.3 MCTS** — 1-2 days (if 1-7 plateau at ~ELO 1900)
9. **Tier 4.2 self-play RL** — only if Python caps out, then port to Rust

---


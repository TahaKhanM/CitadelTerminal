"""Terminal protocol callbacks for smart_oracle_F2.

Search has eleven seconds. A separate alarm leaves time to submit a
fallback if search or a simulator call fails to return promptly.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import traceback
from typing import List, Optional, Tuple

# Ensure local subpackage is importable
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import gamelib
from oracle_core.constants import (
    MP_RES,
    SCOUT_IDX,
    TURRET_IDX,
    shorthand_for_idx,
)
from oracle_core.funnel_detector import detect_funnel_target
from oracle_core.opp_classifier import (
    ARCHETYPE_SINGLE,
    OpponentClassifier,
)
from oracle_core.opponent_model import OpponentModel, TurnObserver
from oracle_core.plan import apply_to_game_state
from oracle_core.search import search

# Watchdog config (15s engine cap; we leave 2s margin)
TURN_WATCHDOG_S = 13
SEARCH_BUDGET_S = 11.0


class _TurnTimeout(BaseException):
    """Escape per-candidate exception handlers and stop the whole turn."""


def _sigalrm_handler(_signum, _frame):
    raise _TurnTimeout("on_turn exceeded TURN_WATCHDOG_S")


def _arm_watchdog(seconds: int):
    if hasattr(signal, "SIGALRM"):
        try:
            old_handler = signal.signal(signal.SIGALRM, _sigalrm_handler)
            signal.alarm(seconds)

            def disarm():
                signal.alarm(0)
                signal.signal(signal.SIGALRM, old_handler)

            return disarm
        except (ValueError, OSError):
            pass
    # Non-main threads and platforms without SIGALRM rely on the search deadline.
    return lambda: None


class AlgoStrategy(gamelib.AlgoCore):
    def __init__(self):
        super().__init__()
        self.config = None
        self.opp_model: Optional[OpponentModel] = None
        self.turn_observer = TurnObserver(self_player_id=1)
        self._observation_context = None
        self.recent_breaches: List[Tuple[int, int]] = []
        # smart_oracle_F: classify the opponent each turn so we know when
        # to engage the funnel response (only against single_archetype
        # attackers — see VARIANT_SMART_ORACLE_F_REPORT.md).
        self.opp_classifier = OpponentClassifier(self_player_id=1)
        self._opp_classifier_turn_advanced_for: int = -1
        self._turn_count = 0
        self._fallback_count = 0
        self._sim_rs_status = "unknown"

    # ------------------------------------------------------------------
    # Game start
    # ------------------------------------------------------------------
    def on_game_start(self, config):
        self.config = config

        # Eager-load sim_rs to surface load issues early.
        try:
            from oracle_core import sim_eval

            sim_eval._get_sim_rs()
            self._sim_rs_status = sim_eval._SIM_RS_LOAD_PATH
            gamelib.debug_write(f"Simulator backend: {self._sim_rs_status}")
        except Exception as e:
            gamelib.debug_write(f"[smart_oracle_F2] sim_rs probe failed: {e!r}")
            self._sim_rs_status = "failed"

        # Load opponent prior (offline-trained from 427 ranked replays).
        prior_path = os.path.join(_HERE, "data", "opp_model_priors.json")
        try:
            self.opp_model = OpponentModel(
                prior_path=prior_path,
                prior_weight=1.0,
                min_obs_for_posterior_dominance=3,
                rng_seed=42,
            )
            stats = self.opp_model.stats()
            gamelib.debug_write(f"[smart_oracle_F2] opp_model: {stats}")
        except Exception as e:
            gamelib.debug_write(f"[smart_oracle_F2] opp_model init failed: {e!r}")
            self.opp_model = OpponentModel(rng_seed=42)

        gamelib.debug_write("[smart_oracle_F2] on_game_start complete")

    # ------------------------------------------------------------------
    # Turn loop
    # ------------------------------------------------------------------
    def on_turn(self, turn_state):
        self._turn_count += 1
        disarm = _arm_watchdog(TURN_WATCHDOG_S)
        gs = None
        used_fallback = False

        try:
            gs = gamelib.GameState(self.config, turn_state)
            gs.suppress_warnings(True)
            self._begin_turn_observation(gs)

            # smart_oracle_F: advance the opponent classifier window for
            # the previous completed turn, then classify. The classifier
            # consumes spawn events in on_action_frame; here we flush the
            # turn into the rolling window. _opp_classifier_turn_advanced_for
            # is an idempotency guard — on_turn could in theory be called
            # twice for the same turn if the watchdog fires partway through.
            cur_turn = int(gs.turn_number)
            if cur_turn != self._opp_classifier_turn_advanced_for:
                try:
                    self.opp_classifier.advance_turn()
                except Exception as e:
                    gamelib.debug_write(f"[smart_oracle_F2] opp_classifier advance failed: {e!r}")
                self._opp_classifier_turn_advanced_for = cur_turn
            opp_archetype = None
            try:
                opp_archetype = self.opp_classifier.classify()
            except Exception as e:
                gamelib.debug_write(f"[smart_oracle_F2] opp_classifier classify failed: {e!r}")

            # Only narrow the search when both launch and breach locations concentrate.
            funnel_raw = detect_funnel_target(self.recent_breaches)
            funnel_target = None
            if funnel_raw is not None and opp_archetype == ARCHETYPE_SINGLE:
                funnel_target = funnel_raw
                gamelib.debug_write(
                    f"[smart_oracle_F2] FUNNEL ENGAGED → {funnel_target} "
                    f"(opp_archetype={opp_archetype}, "
                    f"recent_breaches={list(self.recent_breaches)[-6:]})"
                )
            elif funnel_raw is not None:
                gamelib.debug_write(
                    f"[smart_oracle_F2] FUNNEL detected but GATED → "
                    f"raw={funnel_raw} opp_archetype={opp_archetype} "
                    f"(response disabled — opp is not single_archetype)"
                )

            result = search(
                gs,
                self.config,
                self.opp_model,
                time_budget_s=SEARCH_BUDGET_S,
                k_opp=6,
                k_opp_phase1=1,
                phase2_top_n=30,
                do_depth2=True,
                depth2_top_n=3,
                max_plans=2500,
                recent_breaches=self.recent_breaches[-6:],
                funnel_target=funnel_target,
                debug_log=lambda m: gamelib.debug_write(m),
            )

            # Apply best plan
            report = apply_to_game_state(result.best_plan, gs, self.config)
            tel = result.telemetry
            gamelib.debug_write(
                f"[smart_oracle_F2] turn={gs.turn_number} "
                f"best={result.best_plan.name} score={tel.best_score:.1f} "
                f"cands={tel.candidates_total} "
                f"eval1={tel.candidates_evaluated_phase1} "
                f"eval2={tel.candidates_evaluated_phase2} "
                f"sims={tel.sims_run} "
                f"d2={tel.used_depth2} "
                f"opp_arch={opp_archetype} "
                f"funnel_raw={funnel_raw} "
                f"funnel_engaged={tel.funnel_target} "
                f"opp_p1={tel.opp_samples_after_filter_phase1} "
                f"opp_p2={tel.opp_samples_after_filter_phase2} "
                f"wall={tel.wall_clock_s:.2f}s "
                f"applied={report}"
            )
            # Log top-3 plans for telemetry quality
            top_str = ", ".join(f"{n}({s:.0f})" for n, s, _ in tel.top_n[:3])
            gamelib.debug_write(f"[smart_oracle_F2]  top3: {top_str}")

            gs.submit_turn()
            return
        except _TurnTimeout:
            gamelib.debug_write(
                f"[smart_oracle_F2] WATCHDOG fired @ {TURN_WATCHDOG_S}s - using safe fallback"
            )
            used_fallback = True
        except Exception as e:
            gamelib.debug_write(
                f"[smart_oracle_F2] on_turn exception: {e!r}\n{traceback.format_exc()}"
            )
            used_fallback = True
        finally:
            disarm()

        if used_fallback:
            self._fallback_count += 1
            self._safe_fallback(turn_state)
            gamelib.debug_write(
                f"[smart_oracle_F2] fallback count={self._fallback_count}/{self._turn_count}"
            )

    # ------------------------------------------------------------------
    # Submit a simple legal turn if search fails.
    # ------------------------------------------------------------------
    def _safe_fallback(self, turn_state):
        """Place corner turrets and launch available scouts from the centre."""
        try:
            gs = gamelib.GameState(self.config, turn_state)
            gs.suppress_warnings(True)
            turret_sh = shorthand_for_idx(self.config, TURRET_IDX)
            scout_sh = shorthand_for_idx(self.config, SCOUT_IDX)
            # 4 corner turrets — bare minimum
            for xy in ([0, 13], [27, 13], [1, 12], [26, 12]):
                if not gs.contains_stationary_unit(xy):
                    try:
                        gs.attempt_spawn(turret_sh, xy)
                    except Exception:
                        pass
            # Scout rush
            mp = gs.get_resource(MP_RES)
            if mp >= 1:
                try:
                    gs.attempt_spawn(scout_sh, [13, 0], int(mp))
                except Exception:
                    pass
            gs.submit_turn()
        except Exception as e:
            gamelib.debug_write(f"[smart_oracle_F2] safe_fallback failed: {e!r}")

    def _begin_turn_observation(self, game_state):
        """Finish the previous action phase when the next deploy state arrives.

        AlgoCore forwards phase 1 frames to on_action_frame; phase 2 is the
        final game message and never reaches that callback. Keep resource
        buckets from the previous deploy state, before either player spends.
        The turn guard avoids counting a repeated callback twice.
        """
        turn = int(game_state.turn_number)
        previous = self._observation_context
        if previous is not None and previous[0] == turn:
            return
        if previous is not None and self.opp_model is not None:
            old_turn, our_mp, opp_mp, breaches = previous
            self.opp_model.observe(
                old_turn,
                our_mp=our_mp,
                opp_mp=opp_mp,
                recent_breaches=breaches,
                sig=self.turn_observer.snapshot(),
            )
        self.turn_observer.reset()
        self._observation_context = (
            turn,
            float(game_state.get_resource(MP_RES)),
            float(game_state.get_resource(MP_RES, 1)),
            len(self.recent_breaches),
        )

    # ------------------------------------------------------------------
    # Action-frame tracking
    # ------------------------------------------------------------------
    def on_action_frame(self, turn_string):
        try:
            frame = json.loads(turn_string)
        except Exception:
            return

        # Track opp deploys for the opp model (live update).
        try:
            self.turn_observer.consume(frame)
        except Exception:
            pass

        # smart_oracle_F: feed the same opp-spawn data into the archetype
        # classifier. consume_frame is idempotent across repeated frames
        # of the same spawn (we accumulate into _current and dedup on
        # advance_turn at end of action phase).
        try:
            self.opp_classifier.consume_frame(frame)
        except Exception:
            pass

        # Track breaches against us.
        try:
            events = frame.get("events", {}) or {}
            for b in events.get("breach", []) or []:
                if not b or len(b) < 5:
                    continue
                loc, _dmg, _utype, _uid, owner = b[:5]
                if int(owner) != 2:
                    continue  # only count opp breaches against us
                try:
                    x, y = int(loc[0]), int(loc[1])
                except Exception:
                    continue
                self.recent_breaches.append((x, y))
                if len(self.recent_breaches) > 32:
                    self.recent_breaches.pop(0)
        except Exception:
            pass


if __name__ == "__main__":
    AlgoStrategy().start()

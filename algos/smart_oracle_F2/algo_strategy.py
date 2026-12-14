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
        self.opp_classifier = OpponentClassifier(self_player_id=1)

    def on_game_start(self, config):
        self.config = config

        from oracle_core import sim_eval

        sim_eval._get_sim_rs()
        gamelib.debug_write(f"Simulator backend: {sim_eval._SIM_RS_LOAD_PATH}")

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

    def on_turn(self, turn_state):
        disarm = _arm_watchdog(TURN_WATCHDOG_S)

        try:
            gs = gamelib.GameState(self.config, turn_state)
            gs.suppress_warnings(True)
            self._begin_turn_observation(gs)

            # Both the launch sites and the observed breaches must concentrate.
            archetype = self.opp_classifier.classify()
            funnel_target = (
                detect_funnel_target(self.recent_breaches)
                if archetype == ARCHETYPE_SINGLE
                else None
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
                debug_log=gamelib.debug_write,
            )

            report = apply_to_game_state(result.best_plan, gs, self.config)
            tel = result.telemetry
            gamelib.debug_write(
                f"[F2] turn={gs.turn_number} plan={result.best_plan.name} "
                f"score={tel.best_score:.1f} sims={tel.sims_run} "
                f"screened={tel.candidates_evaluated_phase1}/{tel.candidates_total} "
                f"reranked={tel.candidates_evaluated_phase2} depth2={tel.used_depth2} "
                f"funnel={funnel_target} wall={tel.wall_clock_s:.2f}s applied={report}"
            )
            gs.submit_turn()
            return
        except _TurnTimeout:
            gamelib.debug_write(f"[F2] WATCHDOG fired after {TURN_WATCHDOG_S}s")
        except Exception:
            gamelib.debug_write(f"[F2] on_turn exception: {traceback.format_exc()}")
        finally:
            disarm()
        self._safe_fallback(turn_state)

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
        self.opp_classifier.advance_turn()
        self._observation_context = (
            turn,
            float(game_state.get_resource(MP_RES)),
            float(game_state.get_resource(MP_RES, 1)),
            len(self.recent_breaches),
        )

    def on_action_frame(self, turn_string):
        try:
            frame = json.loads(turn_string)
        except Exception:
            return

        if not isinstance(frame, dict):
            return
        for consume in (self.turn_observer.consume, self.opp_classifier.consume_frame):
            try:
                consume(frame)
            except (TypeError, ValueError, IndexError, KeyError, AttributeError):
                continue
        events = frame.get("events")
        if not isinstance(events, dict) or not isinstance(events.get("breach"), list):
            return
        for breach in events["breach"]:
            try:
                location, _, _, _, owner = breach[:5]
                if int(owner) == 2:
                    self.recent_breaches.append((int(location[0]), int(location[1])))
            except (TypeError, ValueError, IndexError, KeyError):
                continue
        del self.recent_breaches[:-32]


if __name__ == "__main__":
    AlgoStrategy().start()

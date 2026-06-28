"""Terminal protocol callbacks for F2.

Search has eleven seconds. A separate alarm leaves time to submit a
fallback if search or a simulator call fails to return promptly.
"""

from __future__ import annotations

import json
import signal
import traceback
from pathlib import Path

from . import gamelib
from .policy import sim_eval
from .policy.constants import MP_RES, SCOUT_IDX, TURRET_IDX, shorthand_for_idx
from .policy.funnel_detector import detect_funnel_target
from .policy.opp_classifier import ARCHETYPE_SINGLE, OpponentClassifier
from .policy.opponent_model import OpponentModel, TurnObserver
from .policy.plan import apply_to_game_state
from .policy.search import search

# Leave two seconds before the engine’s 15-second soft limit.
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
        except (ValueError, OSError) as exc:
            gamelib.debug_write(f"Using the search deadline alone: {exc}")
    # Non-main threads and platforms without SIGALRM rely on the search deadline.
    return lambda: None


class AlgoStrategy(gamelib.AlgoCore):
    def __init__(self):
        super().__init__()
        self.opp_model: OpponentModel | None = None
        self.turn_observer = TurnObserver(self_player_id=1)
        self._observation_context = None
        self.recent_breaches: list[tuple[int, int]] = []
        self.opp_classifier = OpponentClassifier(self_player_id=1)

    def on_game_start(self, config):
        self.config = config

        backend = "Rust" if sim_eval.native_simulator(sim_eval.CONFIG_PATH) else "Python"
        gamelib.debug_write(f"Simulator backend: {backend}")

        prior_path = Path(__file__).parent / "data" / "opp_model_priors.json"
        try:
            self.opp_model = OpponentModel(prior_path=prior_path, rng_seed=42)
            stats = self.opp_model.stats()
            gamelib.debug_write(f"[F2] opp_model: {stats}")
        except (OSError, ValueError, KeyError, TypeError) as e:
            gamelib.debug_write(f"[F2] opp_model init failed: {e!r}")
            self.opp_model = OpponentModel(rng_seed=42)

    def on_turn(self, turn_state):
        gs = None
        disarm = _arm_watchdog(TURN_WATCHDOG_S)
        try:
            gs = self._plan_turn(turn_state)
        except _TurnTimeout:
            gamelib.debug_write(f"[F2] WATCHDOG fired after {TURN_WATCHDOG_S}s")
        except Exception:
            gamelib.debug_write(f"[F2] on_turn exception: {traceback.format_exc()}")
        finally:
            # Stop the alarm before writing either line of the response.
            disarm()
        if gs is None:
            self._safe_fallback(turn_state)
        else:
            gs.submit_turn()

    def _plan_turn(self, turn_state):
        gs = gamelib.GameState(self.config, turn_state)
        self._begin_turn_observation(gs)
        # Both the launch sites and the observed breaches must concentrate.
        archetype = self.opp_classifier.classify()
        funnel_target = (
            detect_funnel_target(self.recent_breaches) if archetype == ARCHETYPE_SINGLE else None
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
        return gs

    def _safe_fallback(self, turn_state):
        """Restart from the untouched frame if search or deployment failed."""
        try:
            gs = gamelib.GameState(self.config, turn_state)
            turret = shorthand_for_idx(self.config, TURRET_IDX)
            scout = shorthand_for_idx(self.config, SCOUT_IDX)
            gs.attempt_spawn(turret, [(0, 13), (27, 13), (1, 12), (26, 12)])
            gs.attempt_spawn(scout, (13, 0), gs.number_affordable(scout))
        except Exception as exc:
            gamelib.debug_write(f"[F2] safe_fallback failed: {exc!r}")
            print("[]", "[]", sep="\n", flush=True)
            return
        gs.submit_turn()

    def _begin_turn_observation(self, game_state):
        """Pair the previous action frames with resources held before spending."""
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
        frame = json.loads(turn_string)
        self.turn_observer.consume(frame)
        self.opp_classifier.consume_frame(frame)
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

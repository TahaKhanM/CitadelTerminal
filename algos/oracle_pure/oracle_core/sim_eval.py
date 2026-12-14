"""Run action phases through PyO3, the stdio worker, or the Python reference."""

from __future__ import annotations

import sys
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

UNIT_NAME_TO_IDX: Dict[str, int] = {
    # canonical Citadel-rename names
    "WALL": 0,
    "SUPPORT": 1,
    "TURRET": 2,
    "SCOUT": 3,
    "DEMOLISHER": 4,
    "INTERCEPTOR": 5,
    # pre-rename shorthands
    "FF": 0,
    "EF": 1,
    "DF": 2,
    "PI": 3,
    "EI": 4,
    "SI": 5,
}


def _normalize_unit(unit: Union[int, str]) -> int:
    if isinstance(unit, int):
        return unit
    s = str(unit).upper()
    if s not in UNIT_NAME_TO_IDX:
        raise ValueError(f"Unknown unit name: {unit!r}")
    return UNIT_NAME_TO_IDX[s]


# ---------------------------------------------------------------------------
# State serializers (Python SimState <-> Rust dict)
# ---------------------------------------------------------------------------


def py_state_to_dict(state) -> Dict[str, Any]:
    """Mirror of cross_validate._py_state_to_dict — sim_rs ingests this."""
    return {
        "turn": int(state.turn),
        "p1": {"hp": float(state.p1.hp), "sp": float(state.p1.sp), "mp": float(state.p1.mp)},
        "p2": {"hp": float(state.p2.hp), "sp": float(state.p2.sp), "mp": float(state.p2.mp)},
        "structures": [
            {
                "xy": list(s.xy),
                "type_idx": int(s.type_idx),
                "upgraded": bool(s.upgraded),
                "hp": float(s.hp),
                "uid": str(s.uid),
                "player": int(s.player),
                "turn_start_removal": s.turn_start_removal,
            }
            for s in state.structures.values()
        ],
        "mobiles": [
            {
                "xy": list(m.xy),
                "type_idx": int(m.type_idx),
                "hp": float(m.hp),
                "shield": float(m.shield),
                "uid": str(m.uid),
                "player": int(m.player),
                "spawn_xy": list(m.spawn_xy),
                "target_edge": int(m.target_edge),
                "steps_taken": int(m.steps_taken),
                "move_buildup": float(m.move_buildup),
                "last_move": int(m.last_move),
                "finished_navigating": bool(m.finished_navigating),
                "reached_target": bool(m.reached_target),
                "breached": bool(m.breached),
            }
            for m in state.mobiles
        ],
    }


# ---------------------------------------------------------------------------
# Lazy sim_rs import (so unit tests that don't need sim still import)
# ---------------------------------------------------------------------------

_SIM_RS = None
_SIM_RS_TRIED = False

_SIM_RS_LOAD_PATH = "untried"


def _get_sim_rs():
    """Select a usable extension once. The Rust source directory can import as a namespace."""
    global _SIM_RS, _SIM_RS_TRIED, _SIM_RS_LOAD_PATH
    if _SIM_RS_TRIED:
        return _SIM_RS
    _SIM_RS_TRIED = True
    _SIM_RS_LOAD_PATH = "python or stdio"
    try:
        import sim_rs
    except ImportError:
        sim_rs = None
    if callable(getattr(sim_rs, "simulate_action_phase_py", None)):
        _SIM_RS = sim_rs
        _SIM_RS_LOAD_PATH = "installed"
        return _SIM_RS

    # Standalone competition uploads sometimes package a wheel beside this module.
    bundled = Path(__file__).resolve().parents[1] / "bundled_sim_rs"
    if (bundled / "sim_rs" / "sim_rs.abi3.so").is_file():
        sys.modules.pop("sim_rs", None)
        sys.path.insert(0, str(bundled))
        try:
            import sim_rs as packaged

            if callable(getattr(packaged, "simulate_action_phase_py", None)):
                _SIM_RS = packaged
                _SIM_RS_LOAD_PATH = "bundled"
        except ImportError as exc:
            print(f"Cannot load bundled simulator: {exc}", file=sys.stderr)
        finally:
            sys.path.remove(str(bundled))
    return _SIM_RS


def sim_rs_available() -> bool:
    return _get_sim_rs() is not None


def _default_config_path() -> str:
    return str(Path(__file__).resolve().parents[1] / "data" / "citadel_config_snapshot.json")


def evaluate_action_phase(
    state,
    my_deploys: Sequence[Tuple[Union[int, str], Sequence[int]]],
    opp_deploys: Sequence[Tuple[Union[int, str], Sequence[int]]],
    *,
    my_player: int = 1,
    config_path: Optional[str] = None,
    use_rust: bool = True,
) -> Dict[str, Any]:
    """Return player health lost, SP gained and MP spent relative to the input.

    Deployments are (mobile type, tile) pairs. The caller retains its input.
    Set use_rust=False to force the portable implementation.
    """
    t0 = time.perf_counter()
    config_path = config_path or _default_config_path()
    opp_player = 2 if my_player == 1 else 1

    state_dict_in = deepcopy(state) if isinstance(state, dict) else py_state_to_dict(state)

    before = (dict(state_dict_in["p1"]), dict(state_dict_in["p2"]))
    # Apply pre-action deploys (spawn-only — no upgrades from offense engine).
    _apply_deploys_inplace(
        state_dict_in,
        my_player=my_player,
        opp_player=opp_player,
        my_deploys=my_deploys,
        opp_deploys=opp_deploys,
    )

    # Include deployment spending in the reported resource deltas.
    p1_pre, p2_pre = before
    n_structs_self_pre = sum(1 for s in state_dict_in["structures"] if s["player"] == my_player)
    n_structs_opp_pre = sum(1 for s in state_dict_in["structures"] if s["player"] == opp_player)

    sim_rs = _get_sim_rs() if use_rust else None
    if sim_rs is not None:
        post = sim_rs.simulate_action_phase_py(state_dict_in, config_path)
    elif use_rust:
        post = _bridge_or_pysim(state_dict_in, config_path)
    else:
        post = _python_fallback_sim(state_dict_in, config_path)

    p1_post = post["p1"]
    p2_post = post["p2"]
    n_structs_self_post = sum(1 for s in post["structures"] if s["player"] == my_player)
    n_structs_opp_post = sum(1 for s in post["structures"] if s["player"] == opp_player)
    self_pre = p1_pre if my_player == 1 else p2_pre
    self_post = p1_post if my_player == 1 else p2_post
    opp_pre = p2_pre if my_player == 1 else p1_pre
    opp_post = p2_post if my_player == 1 else p1_post

    # Breachers are removed during the frame. Every mobile in the
    # competition config deals one point of player damage on breach.
    breaches_self = max(0, round(opp_pre["hp"] - opp_post["hp"]))
    breaches_opp = max(0, round(self_pre["hp"] - self_post["hp"]))
    return {
        "p1": {
            "hp_before": float(p1_pre["hp"]),
            "hp_after": float(p1_post["hp"]),
            "sp_before": float(p1_pre["sp"]),
            "sp_after": float(p1_post["sp"]),
            "mp_before": float(p1_pre["mp"]),
            "mp_after": float(p1_post["mp"]),
        },
        "p2": {
            "hp_before": float(p2_pre["hp"]),
            "hp_after": float(p2_post["hp"]),
            "sp_before": float(p2_pre["sp"]),
            "sp_after": float(p2_post["sp"]),
            "mp_before": float(p2_pre["mp"]),
            "mp_after": float(p2_post["mp"]),
        },
        "delta_hp_self": float(self_pre["hp"]) - float(self_post["hp"]),
        "delta_hp_opp": float(opp_pre["hp"]) - float(opp_post["hp"]),
        "delta_sp_self": float(self_post["sp"]) - float(self_pre["sp"]),
        "delta_sp_opp": float(opp_post["sp"]) - float(opp_pre["sp"]),
        "delta_mp_self": float(self_pre["mp"]) - float(self_post["mp"]),
        "delta_mp_opp": float(opp_pre["mp"]) - float(opp_post["mp"]),
        "structures_destroyed_self": max(0, n_structs_self_pre - n_structs_self_post),
        "structures_destroyed_opp": max(0, n_structs_opp_pre - n_structs_opp_post),
        "breaches_self": int(breaches_self),
        "breaches_opp": int(breaches_opp),
        "wall_clock_ms": (time.perf_counter() - t0) * 1000.0,
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _apply_deploys_inplace(
    state_dict: Dict[str, Any],
    *,
    my_player: int,
    opp_player: int,
    my_deploys: Sequence[Tuple[Union[int, str], Sequence[int]]],
    opp_deploys: Sequence[Tuple[Union[int, str], Sequence[int]]],
) -> None:
    """Use the search deployment rules for the public rollout helper too."""
    from .plan import ActionPlan, apply_to_state_dict

    for deploys, player in ((my_deploys, my_player), (opp_deploys, opp_player)):
        plan = ActionPlan(name="deploy")
        for unit, (x, y) in deploys:
            plan.add_mobile(_normalize_unit(unit), int(x), int(y))
        apply_to_state_dict(plan, state_dict, player, config={})


# Default mobile starting HP. Pulled from the Citadel config snapshot
# (PI=15, EI=5, SI=40). Hardcoded as a fallback only — a future variant
# could read from runtime config and pass through.
_DEFAULT_MOBILE_HP = {3: 15.0, 4: 5.0, 5: 40.0}


_PYSIM_CONFIG_CACHE: Dict[str, Any] = {}


def _bridge_or_pysim(
    state_dict: Dict[str, Any],
    config_path: str,
) -> Dict[str, Any]:
    """Prefer an available native worker to the slower portable backend."""
    try:
        try:
            from ..sim_bridge import (  # type: ignore
                BridgeError,
                sim_bridge_available,
                simulate_action_phase_via_bridge,
            )
        except ImportError:
            from sim_bridge import (  # type: ignore
                BridgeError,
                sim_bridge_available,
                simulate_action_phase_via_bridge,
            )
        if sim_bridge_available(config_path):
            try:
                return simulate_action_phase_via_bridge(state_dict, config_path)
            except BridgeError:
                # Bridge probe-and-degrade: fall through to pysim. The
                # bridge has marked itself dead if the failure was
                # process-level; per-request errors leave it alive for
                # next call.
                pass
    except Exception as exc:  # noqa: BLE001
        # Bridge module itself unavailable — log once and move on.
        print(f"[sim_eval] sim_bridge unavailable ({exc!r}); using pysim.", file=sys.stderr)

    # 2. Pure-Python pysim
    return _python_fallback_sim(state_dict, config_path)


def _python_fallback_sim(state_dict: Dict[str, Any], config_path: str) -> Dict[str, Any]:
    """A failed rollout must propagate to the caller rather than score as a hold."""
    try:
        # Late-import the vendored sim so unit tests that don't need
        # full sim still import sim_eval cheaply.
        try:
            from ..vendored_sim import pysim as vsim_pysim  # type: ignore
            from ..vendored_sim.config import SimConfig as VSimConfig  # type: ignore
        except ImportError:
            # Algo runtime: top-level package layout (vendored_sim is on path)
            from vendored_sim import pysim as vsim_pysim  # type: ignore
            from vendored_sim.config import SimConfig as VSimConfig  # type: ignore

        # Cache config (loading SimConfig parses ~3KB JSON each call)
        cfg = _PYSIM_CONFIG_CACHE.get(config_path)
        if cfg is None:
            from pathlib import Path as _Path

            cfg = VSimConfig.load(_Path(config_path))
            _PYSIM_CONFIG_CACHE[config_path] = cfg

        # Build SimState from dict
        state = _dict_to_sim_state(state_dict, cfg)

        # Run the action phase. simulate_action_phase mutates state in
        # place and returns an ActionResult with state.final_state.
        vsim_pysim.simulate_action_phase(state, cfg)

        # Convert post-state SimState back to dict (same schema as input
        # so caller treats it identically to sim_rs output).
        return py_state_to_dict(state)
    except Exception as e:
        raise RuntimeError(f"portable action-phase simulation failed: {e}") from e


def _dict_to_sim_state(state_dict: Dict[str, Any], cfg: Any) -> Any:
    """Build a vendored-sim SimState from our schema dict.

    The dict schema (matching ``py_state_to_dict`` and what sim_rs
    accepts) maps directly onto SimState's dataclass fields. After
    populating structures + mobiles + stats, we initialize the 4
    per-edge PathFinders so simulate_action_phase can run.
    """
    try:
        from ..vendored_sim.map import edge_tiles  # type: ignore
        from ..vendored_sim.pathfinder import make_pathfinders  # type: ignore
        from ..vendored_sim.state import (  # type: ignore
            Mobile,
            PlayerStats,
            SimState,
            Structure,
        )
    except ImportError:
        from vendored_sim.map import edge_tiles  # type: ignore
        from vendored_sim.pathfinder import make_pathfinders  # type: ignore
        from vendored_sim.state import (  # type: ignore
            Mobile,
            PlayerStats,
            SimState,
            Structure,
        )

    import numpy as _np

    p1_in = state_dict.get("p1") or {}
    p2_in = state_dict.get("p2") or {}
    p1 = PlayerStats(
        hp=_np.float32(p1_in.get("hp", 40.0)),
        sp=_np.float32(p1_in.get("sp", 8.0)),
        mp=_np.float32(p1_in.get("mp", 1.0)),
    )
    p2 = PlayerStats(
        hp=_np.float32(p2_in.get("hp", 40.0)),
        sp=_np.float32(p2_in.get("sp", 8.0)),
        mp=_np.float32(p2_in.get("mp", 1.0)),
    )

    # Preserve insertion order across backends.
    raw_structs = state_dict.get("structures") or []
    struct_by_xy: Dict[Tuple[int, int], Any] = {}
    walls_for_pathfinder: List[Tuple[int, int]] = []
    for s in raw_structs:
        try:
            x, y = int(s["xy"][0]), int(s["xy"][1])
        except (KeyError, IndexError, TypeError):
            continue
        ty = s.get("type_idx")
        if ty is None:
            ty_str = str(s.get("type", "")).upper()
            ty = {"WALL": 0, "SUPPORT": 1, "TURRET": 2, "FF": 0, "EF": 1, "DF": 2}.get(ty_str, 0)
        struct = Structure(
            xy=(x, y),
            type_idx=int(ty),
            upgraded=bool(s.get("upgraded", False)),
            hp=_np.float32(s.get("hp", 60.0)),
            uid=str(s.get("uid", f"v{x}_{y}")),
            player=int(s.get("player", 1)),
            turn_start_removal=s.get("turn_start_removal"),
        )
        struct_by_xy[(x, y)] = struct
        # All structures block paths.
        walls_for_pathfinder.append((x, y))

    # Mobiles
    raw_mobiles = state_dict.get("mobiles") or []
    mobiles: List[Any] = []
    for m in raw_mobiles:
        try:
            x, y = int(m["xy"][0]), int(m["xy"][1])
        except (KeyError, IndexError, TypeError):
            continue
        ty = m.get("type_idx")
        if ty is None:
            ty_str = str(m.get("type", "")).upper()
            ty = {"SCOUT": 3, "DEMOLISHER": 4, "INTERCEPTOR": 5, "PI": 3, "EI": 4, "SI": 5}.get(
                ty_str, 3
            )
        sx_sy = m.get("spawn_xy") or (x, y)
        try:
            sx, sy = int(sx_sy[0]), int(sx_sy[1])
        except (TypeError, IndexError):
            sx, sy = x, y
        mobile = Mobile(
            xy=(x, y),
            type_idx=int(ty),
            hp=_np.float32(m.get("hp", _DEFAULT_MOBILE_HP.get(int(ty), 15.0))),
            shield=_np.float32(m.get("shield", 0.0)),
            uid=str(m.get("uid", f"vm{len(mobiles)}")),
            player=int(m.get("player", 1)),
            spawn_xy=(sx, sy),
            target_edge=int(m.get("target_edge", 0)),
            steps_taken=int(m.get("steps_taken", 0)),
            move_buildup=_np.float32(m.get("move_buildup", 0)),
            last_move=int(m.get("last_move", 0)),
            finished_navigating=bool(m.get("finished_navigating", False)),
            reached_target=bool(m.get("reached_target", False)),
            breached=bool(m.get("breached", False)),
        )
        mobiles.append(mobile)

    state = SimState(
        turn=int(state_dict.get("turn", 0)),
        structures=struct_by_xy,
        mobiles=mobiles,
        p1=p1,
        p2=p2,
        pending_removal_xys={
            xy for xy, s in struct_by_xy.items() if s.turn_start_removal is not None
        },
    )

    # Init pathfinders. dim=28; walls = all structure xys; edge tiles per
    # edge from the map module.
    edge_to_perfects = {e: edge_tiles(e) for e in (0, 1, 2, 3)}
    state.pathfinders = make_pathfinders(
        dimension=28,
        walls=walls_for_pathfinder,
        edge_to_perfects=edge_to_perfects,
    )
    return state


__all__ = [
    "evaluate_action_phase",
    "py_state_to_dict",
    "UNIT_NAME_TO_IDX",
]

//! Action-phase simulation for the Terminal agent.
//!
//! The frame loop lives in `sim`, combat and movement in `systems`.
//! The Python agent holds a single configured simulator for the whole game.

pub mod config;
pub mod events;
pub mod map;
pub mod pathfinder;
pub mod proximity;
pub mod sim;
pub mod state;
pub mod systems;

#[cfg(feature = "pyo3")]
mod py_api {
    //! PyO3 boundary for state dictionaries. IDs cross the boundary as strings.
    //! Convert Python floats to f32 on input and widen them again on output.

    use pyo3::prelude::*;
    use pyo3::types::{PyDict, PyList};

    use crate::config::SimConfig;
    use crate::sim::simulate_action_phase_lite;
    use crate::state::{Mobile, PlayerStats, SimState, Structure};

    fn required<'py>(d: &Bound<'py, PyDict>, key: &str) -> PyResult<Bound<'py, PyAny>> {
        d.get_item(key)?
            .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(key.to_owned()))
    }

    fn coordinates(d: &Bound<'_, PyDict>, key: &str) -> PyResult<(i32, i32)> {
        let [x, y] = required(d, key)?.extract::<[i32; 2]>()?;
        Ok((x, y))
    }

    fn uid(unit: &Bound<'_, PyDict>) -> PyResult<u32> {
        let id: String = required(unit, "uid")?.extract()?;
        id.parse()
            .map_err(|_| pyo3::exceptions::PyValueError::new_err(format!("invalid unit ID {id:?}")))
    }

    fn player_stats(board: &Bound<'_, PyDict>, key: &str) -> PyResult<PlayerStats> {
        let player = required(board, key)?;
        let stats = player.downcast::<PyDict>()?;
        Ok(PlayerStats {
            hp: required(stats, "hp")?.extract()?,
            sp: required(stats, "sp")?.extract()?,
            mp: required(stats, "mp")?.extract()?,
        })
    }

    // Movement bookkeeping is optional on freshly deployed units.
    fn optional<'py, T: FromPyObject<'py> + Default>(
        unit: &Bound<'py, PyDict>,
        key: &str,
    ) -> PyResult<T> {
        Ok(unit
            .get_item(key)?
            .map(|v| v.extract())
            .transpose()?
            .unwrap_or_default())
    }

    fn build_state_from_dict(d: &Bound<'_, PyDict>) -> PyResult<SimState> {
        let turn: i32 = required(d, "turn")?.extract()?;
        let mut state = SimState::new(turn);
        state.p1 = player_stats(d, "p1")?;
        state.p2 = player_stats(d, "p2")?;
        let structs = required(d, "structures")?;
        let structs = structs.downcast::<PyList>()?;
        for item in structs.iter() {
            let s = item.downcast::<PyDict>()?;
            let xy = coordinates(s, "xy")?;
            state.structures.insert(
                xy,
                Structure {
                    xy,
                    type_idx: required(s, "type_idx")?.extract()?,
                    upgraded: required(s, "upgraded")?.extract()?,
                    hp: required(s, "hp")?.extract()?,
                    uid: uid(s)?,
                    player: required(s, "player")?.extract()?,
                    turn_start_removal: optional(s, "turn_start_removal")?,
                    shielded_already: Vec::new(),
                },
            );
        }
        let mobs = required(d, "mobiles")?;
        let mobs = mobs.downcast::<PyList>()?;
        for item in mobs.iter() {
            let m = item.downcast::<PyDict>()?;
            state.mobiles.push(Mobile {
                xy: coordinates(m, "xy")?,
                type_idx: required(m, "type_idx")?.extract()?,
                hp: required(m, "hp")?.extract()?,
                shield: required(m, "shield")?.extract()?,
                uid: uid(m)?,
                player: required(m, "player")?.extract()?,
                spawn_xy: coordinates(m, "spawn_xy")?,
                target_edge: required(m, "target_edge")?.extract()?,
                steps_taken: optional(m, "steps_taken")?,
                move_buildup: optional(m, "move_buildup")?,
                last_move: optional(m, "last_move")?,
                finished_navigating: optional(m, "finished_navigating")?,
                reached_target: optional(m, "reached_target")?,
                breached: optional(m, "breached")?,
            });
        }
        state
            .finish_loading()
            .map_err(pyo3::exceptions::PyValueError::new_err)?;
        Ok(state)
    }

    fn sim_state_to_dict<'py>(py: Python<'py>, s: &SimState) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new_bound(py);
        d.set_item("turn", s.turn)?;
        for (key, stats) in [("p1", &s.p1), ("p2", &s.p2)] {
            let player = PyDict::new_bound(py);
            player.set_item("hp", stats.hp)?;
            player.set_item("sp", stats.sp)?;
            player.set_item("mp", stats.mp)?;
            d.set_item(key, player)?;
        }
        let structs = PyList::empty_bound(py);
        for st in s.structures.values() {
            let sd = PyDict::new_bound(py);
            sd.set_item("xy", st.xy)?;
            sd.set_item("type_idx", st.type_idx)?;
            sd.set_item("upgraded", st.upgraded)?;
            sd.set_item("hp", st.hp)?;
            sd.set_item("uid", st.uid.to_string())?;
            sd.set_item("player", st.player)?;
            sd.set_item("turn_start_removal", st.turn_start_removal)?;
            structs.append(sd)?;
        }
        d.set_item("structures", structs)?;
        let mobs = PyList::empty_bound(py);
        for m in s.mobiles.iter() {
            let md = PyDict::new_bound(py);
            md.set_item("xy", m.xy)?;
            md.set_item("type_idx", m.type_idx)?;
            md.set_item("hp", m.hp)?;
            md.set_item("shield", m.shield)?;
            md.set_item("uid", m.uid.to_string())?;
            md.set_item("player", m.player)?;
            md.set_item("spawn_xy", m.spawn_xy)?;
            md.set_item("target_edge", m.target_edge)?;
            md.set_item("steps_taken", m.steps_taken)?;
            md.set_item("move_buildup", m.move_buildup)?;
            md.set_item("last_move", m.last_move)?;
            md.set_item("finished_navigating", m.finished_navigating)?;
            md.set_item("reached_target", m.reached_target)?;
            md.set_item("breached", m.breached)?;
            mobs.append(md)?;
        }
        d.set_item("mobiles", mobs)?;
        Ok(d)
    }

    /// A match shares its immutable rules. A candidate only owns its board.
    #[pyclass(frozen)]
    struct Simulator {
        config: SimConfig,
    }

    #[pymethods]
    impl Simulator {
        #[new]
        fn new(path: &str) -> PyResult<Self> {
            let config = SimConfig::load(std::path::Path::new(path)).map_err(|e| {
                pyo3::exceptions::PyRuntimeError::new_err(format!(
                    "cannot load rules from {path}: {e}"
                ))
            })?;
            Ok(Self { config })
        }

        fn simulate<'py>(
            &self,
            py: Python<'py>,
            state: Bound<'py, PyDict>,
        ) -> PyResult<Bound<'py, PyDict>> {
            let mut board = build_state_from_dict(&state)?;
            simulate_action_phase_lite(&mut board, &self.config, 200);
            sim_state_to_dict(py, &board)
        }
    }

    /// Convenience entry point for scripts that run a single position.
    #[pyfunction]
    fn simulate_action_phase_py<'py>(
        py: Python<'py>,
        state_dict: Bound<'py, PyDict>,
        config_path: &str,
    ) -> PyResult<Bound<'py, PyDict>> {
        Simulator::new(config_path)?.simulate(py, state_dict)
    }

    #[pymodule]
    fn sim_rs(_py: Python<'_>, m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add("__version__", env!("CARGO_PKG_VERSION"))?;
        m.add_class::<Simulator>()?;
        m.add_function(wrap_pyfunction!(simulate_action_phase_py, m)?)
    }
}

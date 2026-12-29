//! **perunit** is a power-system steady-state engine that reads pandapower
//! networks.
//!
//! Pre-alpha. Power flow (AC, DC, reactive limits) and short-circuit currents
//! by IEC 60909-0 (three-phase and unbalanced) work and are checked against
//! pandapower on every commit; the batch layer is a placeholder.
//! `docs/ROADMAP.md` in the repository says what exists today.
//!
//! This crate is a facade over one crate per architectural layer:
//!
//! | Module      | Layer      | Role                                                       |
//! |-------------|------------|------------------------------------------------------------|
//! | [`io`]      | API        | file formats: pandapower JSON, MATPOWER                    |
//! | [`model`]   | model      | component tables in engineering units                      |
//! | [`compile`] | compile    | topology, islands, per-unit models, matrices, result tables |
//! | [`numeric`] | (contract) | the flat numeric problem that compile hands to solve       |
//! | [`solve`]   | solve      | Newton-Raphson and friends; pluggable sparse LU            |
//! | [`batch`]   | batch      | time series, N-1, scenarios (placeholder)                  |
//! | [`control`] | controller | reactive limits; tap changers later                        |
//!
//! Dependencies only point downwards in this table, and [`solve`] depends on
//! [`numeric`] alone: a solver cannot name a component type.
//!
//! # Examples
//!
//! From tables to the short-circuit currents at every bus:
//!
//! ```
//! # #[cfg(any(feature = "faer", feature = "klu"))]
//! # fn main() -> Result<(), Box<dyn std::error::Error>> {
//! use perunit::compile::short_circuit::{ShortCircuitOptions, compile_short_circuit};
//! use perunit::solve::fault::solve_faults;
//! use perunit::solve::linear::DefaultLu;
//!
//! // a 10 kV feeder of 100 MVA and 2 km of cable, as `pandapower.to_json` writes them
//! let file = r#"{"_module": "pandapower.auxiliary", "_class": "pandapowerNet", "_object": {
//!     "format_version": "3.3.0", "f_hz": 50, "sn_mva": 1,
//!     "bus": {"_module": "pandas.core.frame", "_class": "DataFrame", "orient": "split",
//!             "_object": "{\"columns\":[\"vn_kv\"],\"index\":[0,1],\"data\":[[10.0],[10.0]]}"},
//!     "ext_grid": {"_module": "pandas.core.frame", "_class": "DataFrame", "orient": "split",
//!             "_object": "{\"columns\":[\"bus\",\"vm_pu\",\"s_sc_max_mva\",\"rx_max\"],\"index\":[0],\"data\":[[0,1.0,100.0,0.1]]}"},
//!     "line": {"_module": "pandas.core.frame", "_class": "DataFrame", "orient": "split",
//!             "_object": "{\"columns\":[\"from_bus\",\"to_bus\",\"length_km\",\"r_ohm_per_km\",\"x_ohm_per_km\",\"c_nf_per_km\"],\"index\":[0],\"data\":[[0,1,2.0,0.125,0.11,300.0]]}"}}}"#;
//! let (net, _) = perunit::io::pandapower::read_str(file)?;
//! let compiled = compile_short_circuit(&net, &ShortCircuitOptions::default())?;
//! let study = solve_faults::<DefaultLu>(&compiled.problem, &[0, 1], false)?;
//!
//! // By hand: I"k = c Un / (sqrt(3) |Zk|), with Zq = c Un^2 / S"k = 1.1 ohm at
//! // R/X = 0.1 for the feeder and 0.25 + 0.22j ohm for the cable.
//! let zq = 1.1 / 1.01_f64.sqrt();
//! let zk = [1.1, f64::hypot(0.1 * zq + 0.25, zq + 0.22)];
//! for (fault, zk) in study.faults.iter().zip(zk) {
//!     let ka = fault.from_voltage_source.norm() * net.sn_mva / (3.0_f64.sqrt() * 10.0);
//!     assert!((ka - 1.1 * 10.0 / (3.0_f64.sqrt() * zk)).abs() < 1e-9); // 5.774 and 4.660 kA
//! }
//! # Ok(())
//! # }
//! # #[cfg(not(any(feature = "faer", feature = "klu")))]
//! # fn main() {}
//! ```
//!
//! A Newton-Raphson power flow on a compiled problem:
//!
//! ```
//! # #[cfg(any(feature = "faer", feature = "klu"))]
//! # fn main() -> Result<(), perunit::solve::newton::NewtonError> {
//! use perunit::numeric::{BusType, Complex64, CscMatrix, PfProblem};
//! use perunit::solve::newton::{NewtonOptions, NewtonSolver};
//!
//! // A grid bus feeding 50 MW + 20 Mvar over z = 0.01 + 0.05j p.u. (100 MVA base).
//! let y = Complex64::new(0.01, 0.05).inv();
//! let problem = PfProblem {
//!     base_mva: 100.0,
//!     ybus: CscMatrix::from_triplets(2, 2, &[(0, 0, y), (1, 0, -y), (0, 1, -y), (1, 1, y)]),
//!     bus_types: vec![BusType::Ref, BusType::Pq],
//!     s_sched: vec![Complex64::ZERO, Complex64::new(-0.5, -0.2)],
//!     v_start: vec![Complex64::ONE; 2],
//!     i_sched: Vec::new(),
//! };
//!
//! let mut solver: NewtonSolver = NewtonSolver::new(&problem)?;
//! let report = solver.solve(&problem, &NewtonOptions::default())?;
//! assert!(report.converged);
//! println!("|V| at the load: {:.4} p.u.", solver.voltages()[1].norm());
//! # Ok(())
//! # }
//! # #[cfg(not(any(feature = "faer", feature = "klu")))]
//! # fn main() {}
//! ```

pub use perunit_batch as batch;
pub use perunit_compile as compile;
pub use perunit_control as control;
pub use perunit_io as io;
pub use perunit_model as model;
pub use perunit_numeric as numeric;
pub use perunit_solve as solve;

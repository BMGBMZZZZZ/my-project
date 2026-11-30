//! **perunit** is a power-system steady-state engine that reads pandapower
//! networks.
//!
//! It is early: the solver kernel works and is checked against pandapower on
//! every commit, the layers above it are being built. `docs/ROADMAP.md` in the
//! repository says what exists today.
//!
//! This crate is a facade over one crate per architectural layer:
//!
//! | Module      | Layer      | Role                                                       |
//! |-------------|------------|------------------------------------------------------------|
//! | [`io`]      | API        | file formats: pandapower JSON, MATPOWER                    |
//! | [`model`]   | model      | component tables in engineering units                      |
//! | [`compile`] | compile    | topology, islands, per-unit models, admittance matrix      |
//! | [`numeric`] | (contract) | the flat numeric problem that compile hands to solve       |
//! | [`solve`]   | solve      | Newton-Raphson and friends; pluggable sparse LU            |
//! | [`batch`]   | batch      | time series, N-1, scenarios                                |
//! | [`control`] | controller | tap changers, reactive limits                              |
//!
//! Dependencies only point downwards in this table, and [`solve`] depends on
//! [`numeric`] alone: a solver cannot name a component type.
//!
//! # What works today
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

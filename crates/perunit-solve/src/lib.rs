//! The solve layer of perunit.
//!
//! Solvers here work on a [`perunit_numeric::PfProblem`] and nothing else. They
//! do not know about lines, transformers or switches; turning those into
//! numbers is the compile layer's job.
//!
//! * [`newton`] is a Newton-Raphson power flow in polar coordinates. It builds
//!   the Jacobian's sparsity pattern once, refills its values in place on every
//!   iteration and reuses the symbolic factorization.
//! * [`decoupled`] is the fast-decoupled method, [`continuation`] reaches a
//!   solution by raising the load, [`dc`] is the DC power flow.
//! * [`round_off`] says what double precision leaves of a mismatch,
//!   [`diagnosis`] where to look when a power flow is not solved, and
//!   [`beyond`] whether a solution is one that its network can come to.
//!   [`parts`] takes a network apart that is several ones behind its reference
//!   buses, and solves each.
//! * [`fault`] solves short circuits, three-phase and unbalanced;
//!   [`limited`] faults from an operating point, with sources whose current
//!   is limited.
//! * [`linear`] is the sparse LU abstraction the solvers are written against,
//!   with a pure-Rust backend (`linear::FaerLu`, feature `faer`, on by
//!   default) and an optional KLU backend (`linear::KluLu`, feature `klu`).
//!   Without either feature the crate still offers the trait and the solver,
//!   for use with a backend of your own.
//!
//! ```
//! # #[cfg(any(feature = "faer", feature = "klu"))]
//! # fn main() -> Result<(), perunit_solve::newton::NewtonError> {
//! use perunit_numeric::{BusType, Complex64, CscMatrix, PfProblem};
//! use perunit_solve::newton::{NewtonOptions, NewtonSolver};
//!
//! // A 110 kV grid bus feeding a load of 50 MW + 20 Mvar over one line
//! // (z = 0.01 + 0.05j p.u. on a 100 MVA base).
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
//! assert!((solver.voltages()[1].norm() - 0.98449).abs() < 1e-5);
//! # Ok(())
//! # }
//! # #[cfg(not(any(feature = "faer", feature = "klu")))]
//! # fn main() {}
//! ```

// klu_sys 0.2.0 declares C's `size_t` as `unsigned long`, which is 32 bits on
// 64-bit Windows. Its settings struct is then shorter than the one KLU writes
// to, so the feature would corrupt memory there instead of merely failing.
#[cfg(all(feature = "klu", windows))]
compile_error!(
    "the `klu` feature of perunit-solve is not supported on Windows \
     (klu_sys 0.2.0 has the wrong layout for KLU's settings there); \
     use the default `faer` backend"
);

pub mod beyond;
pub mod continuation;
pub mod dc;
pub mod decoupled;
pub mod diagnosis;
pub mod fault;
pub mod limited;
pub mod linear;
pub mod newton;
pub mod parts;
mod passive;
pub mod round_off;
mod slope;

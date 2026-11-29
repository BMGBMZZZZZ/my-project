//! The solve layer of perunit.
//!
//! Solvers here work on a [`perunit_numeric::PfProblem`] and nothing else. They
//! do not know about lines, transformers or switches; turning those into
//! numbers is the compile layer's job.
//!
//! * [`newton`] is a Newton-Raphson power flow in polar coordinates. It builds
//!   the Jacobian's sparsity pattern once, refills its values in place on every
//!   iteration and reuses the symbolic factorization.
//! * [`linear`] is the sparse LU abstraction the solvers are written against,
//!   with a pure-Rust backend ([`linear::FaerLu`], default) and an optional KLU
//!   backend (`klu` feature).
//!
//! ```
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
//! };
//!
//! let mut solver: NewtonSolver = NewtonSolver::new(&problem)?;
//! let report = solver.solve(&problem, &NewtonOptions::default())?;
//! assert!(report.converged);
//! assert!((solver.voltages()[1].norm() - 0.98449).abs() < 1e-5);
//! # Ok::<(), perunit_solve::newton::NewtonError>(())
//! ```

pub mod linear;
pub mod newton;

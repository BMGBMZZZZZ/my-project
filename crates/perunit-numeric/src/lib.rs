//! The numeric contract between perunit's compile layer and its solve layer.
//!
//! The compile layer turns a network of typed components (lines, transformers,
//! switches, ...) into the flat structures defined here. The solve layer
//! consumes them and never learns what a "transformer" is: it cannot even name
//! a component type, because this crate is the only thing the two layers share.
//!
//! Everything is in per-unit on the system base ([`PfProblem::base_mva`]).
//! Indices are positions in the compiled problem, not pandapower bus indices;
//! the compile layer owns that mapping.
//!
//! **Stability:** this contract is version 0 and will grow during M1
//! (voltage-dependent loads, reactive limits, distributed slack).

mod csc;
mod dc;
mod problem;

pub use csc::{CscError, CscMatrix};
pub use dc::DcProblem;
pub use num_complex::Complex64;
pub use problem::{BusType, PfProblem, ProblemError};

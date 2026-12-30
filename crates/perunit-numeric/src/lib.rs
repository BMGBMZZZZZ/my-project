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
//! **Stability:** this is version 1 of the contract (ADR-0005) with its
//! amendments: constant-current injections, the matrices of a fast-decoupled
//! power flow, a fault, the three sequence networks, and a fault with
//! sources of limited current. What it does not carry (reactive limits, a
//! distributed slack) enters by amending that record, never through a side
//! channel.

mod csc;
mod dc;
mod decoupled;
mod fault;
mod limited;
mod problem;

pub use csc::{CscError, CscMatrix};
pub use dc::DcProblem;
pub use decoupled::DecoupledMatrices;
pub use fault::{
    AtOtherFrequency, CurrentSource, FaultCurrent, FaultKind, FaultProblem, FaultStudy,
    LARGEST_ROUNDING, OtherFrequency, SequenceFaultProblem, SourceVoltages, UnbalancedFault,
    UnbalancedStudy, at_frequency, phases, r_over_x,
};
pub use limited::{
    AngleReference, LimitedFault, LimitedFaultProblem, LimitedSource, SequenceMatrix, SourceLaw,
    SourceState,
};
pub use num_complex::Complex64;
pub use problem::{BusType, PfProblem, ProblemError};

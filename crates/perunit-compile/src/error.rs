use std::fmt;

use perunit_model::{ElementRef, TableError};
use perunit_numeric::ProblemError;

/// Why a network could not be compiled. Every variant that concerns an
/// element names it the way a pandapower user would: `trafo[3]`.
#[derive(Debug, Clone, PartialEq)]
pub enum CompileError {
    /// A table is not well formed.
    Invalid(TableError),
    /// The reference power or the frequency of the network is not a positive number.
    BadBase {
        /// The reference power in MVA.
        sn_mva: f64,
        /// The frequency in Hz.
        f_hz: f64,
    },
    /// An element refers to a bus that does not exist.
    MissingBus {
        /// The element.
        element: ElementRef,
        /// The column that holds the reference.
        column: &'static str,
        /// The label it refers to.
        bus: i64,
    },
    /// A value the power flow needs is missing or not finite.
    MissingValue {
        /// The element.
        element: ElementRef,
        /// The column.
        column: &'static str,
    },
    /// A value cannot be what it is.
    BadValue {
        /// The element.
        element: ElementRef,
        /// The column.
        column: &'static str,
        /// What is wrong with it.
        problem: &'static str,
    },
    /// A branch has no series impedance at all.
    ZeroImpedance {
        /// The line or transformer.
        element: ElementRef,
    },
    /// A branch has no series reactance, which the DC start divides by.
    ZeroReactance {
        /// The line or transformer.
        element: ElementRef,
    },
    /// The element uses something perunit does not model yet.
    Unsupported {
        /// The element.
        element: ElementRef,
        /// What it uses.
        what: &'static str,
    },
    /// For an unbalanced fault: a branch without a phase shift of its own
    /// closes a loop around which the phase shifts of the transformers do
    /// not add up to zero.
    PhaseLoop {
        /// The line, the impedance element or the switch.
        element: ElementRef,
        /// What the phase shifts around the loop add up to in degrees,
        /// above 0 and up to 180.
        degrees: f64,
    },
    /// Two elements at one bus ask for different voltages.
    ConflictingSetpoints {
        /// The label of the bus.
        bus: i64,
        /// One element and its setpoint in per unit.
        first: (ElementRef, f64),
        /// The other element and its setpoint in per unit.
        second: (ElementRef, f64),
    },
    /// Two external grids at one bus ask for different voltage angles.
    ConflictingAngles {
        /// The label of the bus.
        bus: i64,
        /// One external grid and its angle in degrees.
        first: (ElementRef, f64),
        /// The other external grid and its angle in degrees.
        second: (ElementRef, f64),
    },
    /// No external grid and no slack generator is in service.
    NoReference,
    /// For a fault: nothing in service feeds one.
    NoSource,
    /// The compiled problem is not well formed. This is a defect of the
    /// compile layer, not of the network.
    Problem(ProblemError),
}

impl fmt::Display for CompileError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            CompileError::Invalid(source) => write!(f, "{source}"),
            CompileError::BadBase { sn_mva, f_hz } => {
                write!(
                    f,
                    "the network's sn_mva = {sn_mva} and f_hz = {f_hz} have to be positive numbers"
                )
            }
            CompileError::MissingBus {
                element,
                column,
                bus,
            } => {
                write!(
                    f,
                    "{element}.{column} refers to bus {bus}, which does not exist"
                )
            }
            CompileError::MissingValue { element, column } => {
                write!(f, "{element}.{column} has no usable value")
            }
            CompileError::BadValue {
                element,
                column,
                problem,
            } => write!(f, "{element}.{column} {problem}"),
            CompileError::ZeroImpedance { element } => {
                write!(f, "{element} has no series impedance")
            }
            CompileError::ZeroReactance { element } => {
                write!(
                    f,
                    "{element} has no series reactance, which a DC start divides by; give it one or use a flat start"
                )
            }
            CompileError::Unsupported { element, what } => {
                write!(f, "{element} uses {what}, which perunit does not model yet")
            }
            CompileError::PhaseLoop { element, degrees } => write!(
                f,
                "{element} closes a loop around which the phase shifts of the transformers add up to {degrees} degrees and not to zero: no unbalanced fault can be calculated in such a network"
            ),
            CompileError::ConflictingSetpoints { bus, first, second } => write!(
                f,
                "bus {bus} has two voltage setpoints: {} asks for {} p.u., {} for {} p.u.",
                first.0, first.1, second.0, second.1
            ),
            CompileError::ConflictingAngles { bus, first, second } => write!(
                f,
                "bus {bus} has two voltage angles: {} asks for {} degrees, {} for {} degrees",
                first.0, first.1, second.0, second.1
            ),
            CompileError::NoSource => write!(
                f,
                "nothing feeds a fault: no external grid and no generator is in service"
            ),
            CompileError::NoReference => {
                write!(
                    f,
                    "the network has no reference: no external grid and no slack generator is in service"
                )
            }
            CompileError::Problem(source) => write!(
                f,
                "internal error, the compiled problem is not well formed: {source}"
            ),
        }
    }
}

impl std::error::Error for CompileError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            CompileError::Invalid(source) => Some(source),
            CompileError::Problem(source) => Some(source),
            _ => None,
        }
    }
}

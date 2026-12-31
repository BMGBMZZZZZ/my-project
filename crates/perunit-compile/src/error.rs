use std::fmt;

use perunit_model::{ElementRef, TableError};
use perunit_numeric::ProblemError;

use crate::caveat::{Listed, OF_MACHINES_ALONE, without_a_model};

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
    /// What there is between an element and earth, or between its ends, is
    /// nothing at all in the zero sequence.
    NoZeroSequenceImpedance {
        /// The element.
        element: ElementRef,
        /// The columns that come to nothing, in words.
        columns: &'static str,
    },
    /// The admittance of a branch is not a finite number: its impedance is
    /// as good as zero, or a value is too large to calculate with.
    NotFinite {
        /// The branch.
        element: ElementRef,
    },
    /// A branch has no series reactance, which the calculation divides by.
    ZeroReactance {
        /// The line or transformer.
        element: ElementRef,
        /// The calculation: a DC power flow, the fast-decoupled method.
        method: &'static str,
    },
    /// A branch has so little reactance that what a DC power flow finds
    /// beside it is rounding.
    NextToNoReactance {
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
    /// Transformers in a loop whose phase shifts do not add up: for an
    /// unbalanced fault there are no angles then that the sequence networks
    /// could be put together with.
    UnequalPhaseShifts {
        /// The transformers in the loop.
        elements: Vec<ElementRef>,
    },
    /// A converter in service about which `net.converter` says nothing.
    NoConverterRow {
        /// The element that is a converter.
        element: ElementRef,
    },
    /// A converter that carries more before a fault than the limit of its
    /// current allows.
    AboveCurrentLimit {
        /// The row of `net.converter`.
        converter: ElementRef,
        /// The element it is about.
        element: ElementRef,
        /// Its current before the fault as a multiple of the rated one.
        before: f64,
        /// The limit of that, `k`.
        limit: f64,
    },
    /// No external grid and no slack generator is in service.
    NoReference,
    /// For the equivalent voltage source: no external grid and no generator
    /// is in service.
    NoSource {
        /// What else in service could feed a fault.
        others: Vec<ElementRef>,
        /// Whether these are asynchronous machines, all of them.
        machines: bool,
    },
    /// For the equivalent voltage source: a converter, by `net.converter`,
    /// that is entered as an external grid or as a generator and lacks the
    /// data of one.
    ConverterAsVoltageSource {
        /// The external grid or generator.
        element: ElementRef,
    },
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
            CompileError::NotFinite { element } => write!(
                f,
                "{element} has an admittance that is not finite: its impedance is as good as \
                 zero, or one of its values is too large to calculate with"
            ),
            CompileError::ZeroImpedance { element } => {
                write!(f, "{element} has no series impedance")
            }
            CompileError::NoZeroSequenceImpedance { element, columns } => {
                write!(
                    f,
                    "{element} has no impedance in the zero sequence: check {columns}"
                )
            }
            CompileError::ZeroReactance { element, method } => {
                write!(
                    f,
                    "{element} has no series reactance, which {method} divides by"
                )
            }
            CompileError::NextToNoReactance { element } => {
                write!(
                    f,
                    "the reactance of {element} is as good as zero: beside it the flows of a DC \
                     power flow are the rounding of double precision. Join what it connects (a \
                     switch with z_ohm = 0) or enter a larger one"
                )
            }
            CompileError::Unsupported { element, what } => {
                write!(f, "{element} uses {what}, which perunit does not model yet")
            }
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
            CompileError::UnequalPhaseShifts { elements } => write!(
                f,
                "{}: the phase shifts around the loop these are in do not add up, so that an \
                 unbalanced fault cannot be calculated. Transformers in parallel need the same \
                 vector group",
                Listed(elements)
            ),
            CompileError::NoConverterRow { element } => write!(
                f,
                "{element} is a converter, and nothing says what it does in a fault: give it a \
                 row in net.converter (perunit.create_converter)"
            ),
            CompileError::AboveCurrentLimit {
                converter,
                element,
                before,
                limit,
            } => write!(
                f,
                "{element} carries {before:.3} times its rated current before the fault, more \
                 than the k = {limit} of {converter}: the power flow is no operating point of \
                 this converter"
            ),
            CompileError::NoSource { others, machines } => {
                const NONE: &str = "no external grid and no generator is in service";
                if others.is_empty() {
                    return write!(f, "nothing feeds a fault: {NONE}");
                }
                write!(f, "{NONE}, only {}", Listed(others))?;
                if *machines {
                    return f.write_str(OF_MACHINES_ALONE);
                }
                write!(
                    f,
                    ", and the equivalent voltage source has nothing to calculate with there. \
                     calc_fault has, with a grid-forming converter (net.converter)"
                )?;
                match without_a_model(others)[..] {
                    [] => Ok(()),
                    ref some => write!(f, " in place of {}, which it does not model", Listed(some)),
                }
            }
            CompileError::ConverterAsVoltageSource { element } => write!(
                f,
                "{element} is a converter (net.converter) and has no short-circuit data of a \
                 voltage source. In calc_sc converters are sources of current: enter it as a \
                 static generator with k there, or use calc_fault"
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

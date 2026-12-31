//! What a calculation does that whoever reads its results has to know.

use std::collections::{HashMap, HashSet};
use std::fmt;

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{BusType, Complex64, FaultStudy, UnbalancedStudy};

use crate::breaking::Opening;
use crate::elements::{Branch, Note, line_or_transformer};
use crate::loops::Loops;
use crate::sequence::{SequenceNetworks, angles_of_vector_groups};
use crate::shares::{Seen, Shares};
use crate::short_circuit::{Currents, Factors, Feed, PeakMethod, ShortCircuit};
use crate::topology::UnionFind;
use crate::{CompileError, ResultTable};

/// The voltages, per unit, that no bus of a network in operation is below or
/// above.
pub(crate) const LOWEST_PU: f64 = 0.5;
const HIGHEST_PU: f64 = 1.5;

/// Something that does not stop a calculation and that its results do not
/// show. [`fmt::Display`] says it in a sentence that names the elements the
/// way a pandapower user would.
#[derive(Debug, Clone, PartialEq)]
#[non_exhaustive]
pub enum Caveat {
    /// Elements in service that feed a fault and that the highest currents
    /// leave out: the currents are too low by what they add.
    SourcesLeftOut(Vec<ElementRef>),
    /// Buses that no network feeder and no generator supplies, but something
    /// else that can feed a fault. The method has no voltage to drive a
    /// current there; the results are NaN, not zero.
    WithoutVoltageSource {
        /// The buses.
        buses: Vec<i64>,
        /// What is connected to their parts of the network.
        sources: Vec<ElementRef>,
        /// Whether these are asynchronous machines, all of them.
        machines: bool,
    },
    /// Generators, each with the transformer that is its only way to the
    /// network: a power station unit in all but name, corrected as a
    /// generator and a network transformer.
    PowerStationUnits(Vec<(ElementRef, ElementRef)>),
    /// Generators, each with the transformer it names as that of its power
    /// station unit, where an external grid or another transformer to a higher
    /// voltage is at the busbar of the two. The generator need not be in
    /// operation: its transformer has no `K_T` either way.
    UnitsWithAnotherWay(Vec<(ElementRef, ElementRef)>),
    /// Transformers that are taken for those of power station units, being
    /// marked as such or named by a generator that is not in operation, and
    /// that a generator in service at their low-voltage side does not name.
    UnitsNotNamed(Vec<ElementRef>),
    /// Rows that stand for several transformers in parallel, with one
    /// impedance between neutral and earth.
    SharedNeutralImpedance(Vec<ElementRef>),
    /// Three-winding transformers with an earthed neutral and without a
    /// delta winding, in the zero sequence of a fault with earth: what their
    /// core lets through is left out.
    CoreLeftOut(Vec<ElementRef>),
    /// Rows of `net.earthing` that give the zero-sequence reactance of a
    /// generator as zero, in a fault with earth that it feeds.
    MachineWithoutZeroSequence(Vec<ElementRef>),
    /// Lines and switches whose two buses differ in their nominal voltage, by
    /// less than what is refused.
    StepOfNominalVoltage(Vec<ElementRef>),
    /// Transformers whose rated voltages fit the nominal voltages of their
    /// buses better with two of these exchanged.
    BusesExchanged(Vec<ElementRef>),
    /// Buses whose machines are held at a reactive limit although the
    /// voltage is on the side of the setpoint where the limit would not keep
    /// them from holding it: no solution was found in which they do.
    HeldAgainstSetpoint(Vec<i64>),
    /// Transformers whose phase shifts do not add up around a loop, or
    /// between two references.
    UnequalPhaseShifts {
        /// The transformers in the loop.
        elements: Vec<ElementRef>,
        /// The angle that is left, in degrees.
        degrees: f64,
    },
    /// For a three-phase fault: transformers in a loop whose vector groups do
    /// not add up, which it leaves out.
    VectorGroupsDiffer(Vec<ElementRef>),
    /// Transformers whose tap changer is away from its neutral position and
    /// changes nothing, because a value is missing.
    TapWithoutEffect {
        /// The transformers.
        elements: Vec<ElementRef>,
        /// The column without a value.
        missing: &'static str,
    },
    /// Transformers whose characteristic table gives a ratio or an angle that
    /// has no effect, because the tap changer is at no side; its short-circuit
    /// voltages count.
    TableWithoutSide(Vec<ElementRef>),
    /// For a DC power flow: impedances that differ in their two directions, of
    /// which it takes one.
    OneReactance(Vec<ElementRef>),
    /// Impedances that could be lines as well as transformers off their
    /// nominal ratio, where the difference counts: for a fault and in a DC
    /// power flow.
    LineOrTransformer(Vec<ElementRef>),
    /// Transformers whose tap changer is outside of the range their table
    /// gives for it.
    TapOutOfRange {
        /// The transformers.
        elements: Vec<ElementRef>,
        /// The column of the position.
        column: &'static str,
    },
    /// Buses whose voltage in the solution is below half the nominal one,
    /// and the lowest of these voltages, per unit.
    LowVoltage {
        /// The buses, and what is no bus.
        at: Places,
        /// The lowest voltage.
        lowest_pu: f64,
    },
    /// Buses above one and a half times their nominal voltage, and the highest
    /// voltage per unit.
    HighVoltage {
        /// The buses, and what is no bus.
        at: Places,
        /// The highest voltage.
        highest_pu: f64,
    },
    /// Parts of the network at a solution that it is not operated at: beyond a
    /// limit that lies between them and the network without injections.
    NotOperatedAt {
        /// The bus of each part at which this solution is furthest from what
        /// it is compared with, beginning with the furthest of all.
        buses: Vec<i64>,
        /// What there is in its place.
        instead: Instead,
    },
    /// What sets a voltage below half the nominal one or above one and a half
    /// times of it, for a DC power flow, which does not have the voltages to
    /// say it of.
    SetpointOutOfRange {
        /// External grids, generators, DC lines and extended wards.
        elements: Vec<ElementRef>,
        /// The setpoint that is the farthest out, per unit.
        vm_pu: f64,
    },
    /// Branches over which a DC power flow sends more than their reactance
    /// lets through.
    MoreThanTheirReactance {
        /// The lines, transformers, impedances and switches.
        elements: Vec<ElementRef>,
        /// The largest power as a multiple of `U^2 / X`.
        times: f64,
    },
    /// Branches whose ends are more than a quarter of a turn apart in the
    /// solution, besides what a transformer turns, and the largest such angle.
    PastTheirLimit {
        /// The lines, transformers, impedances and switches.
        elements: Vec<ElementRef>,
        /// The largest angle, in degrees.
        degrees: f64,
    },
    /// Buses where the factor of the peak current from `R/X` at the fault is
    /// lower than by method C, and by what share at most.
    PeakBelowMethodC {
        /// The buses.
        buses: Vec<i64>,
        /// The largest difference, as a share of the factor of method C.
        by: f64,
    },
    /// Buses at which a fault has a d.c. component that can grow, because of a
    /// negative resistance or reactance in the network.
    GrowingDcComponent {
        /// The buses.
        buses: Vec<i64>,
        /// The elements that have it.
        elements: Vec<ElementRef>,
        /// The columns that go by the decay of that component.
        columns: &'static [&'static str],
        /// Who is without a value in them.
        without: WithoutValue,
    },
    /// Buses where the d.c. component is above the peak of the symmetrical
    /// current when a breaker opens, this many seconds after the fault.
    NoCurrentZero {
        /// The buses.
        buses: Vec<i64>,
        /// The delay in seconds.
        delay_s: f64,
    },
    /// Sources for whose own current that is so, each with the bus of the
    /// fault.
    NoCurrentZeroOfSource {
        /// The sources and the buses.
        sources: Vec<(ElementRef, i64)>,
        /// The delay in seconds.
        delay_s: f64,
    },
    /// Buses that no external grid and no slack generator supplies, but
    /// something else that could feed a fault: they have no operating point.
    WithoutReference {
        /// The buses.
        buses: Vec<i64>,
        /// What could feed a fault in their part of the network.
        sources: Vec<ElementRef>,
    },
    /// Buses where the faults have no solution that was found, with the
    /// limits of the converters.
    NoStateFound(Vec<i64>),
    /// Faults during which the network can be in more than one state, as far
    /// as they were found.
    SeveralStates(Vec<StatesOfFault>),
    /// Faults in which several converters stop at the same instant because
    /// their voltage is too low, though one that stopped later than the rest
    /// would run on.
    StoppedTogether(Vec<StatesOfFault>),
    /// Converters that have stopped because no state was found in which they
    /// follow the angle of their voltage, each with the bus of the fault.
    OutOfStep(Vec<(ElementRef, i64)>),
    /// Buses where, during the fault, converters feed in that follow the
    /// voltage while nothing is left that holds one.
    NothingHoldsTheVoltage(Vec<i64>),
    /// Converters in operation at more than one and a half times their
    /// nominal voltage during a fault, each with the bus of the fault, and
    /// the highest such voltage.
    OvervoltageAtConverters {
        /// The converters and the buses.
        converters: Vec<(ElementRef, i64)>,
        /// The highest voltage of the positive or the negative sequence, per
        /// unit.
        highest_pu: f64,
    },
    /// Converters in operation that follow the angle of the voltage at their
    /// terminals, of which a fault leaves nothing, each with the bus of the
    /// fault.
    NoVoltageToFollow(Vec<(ElementRef, i64)>),
    /// Buses where only loads, capacitances and the cores of transformers
    /// return the negative-sequence current of an unbalanced fault.
    NegativeSequenceThroughLoads(Vec<i64>),
    /// Buses where these return it and it circulates in transformers whose
    /// ratios are not the same.
    NegativeSequenceThroughLoadsAndWindings(Vec<i64>),
    /// Buses where the negative-sequence current of an unbalanced fault has no
    /// way back but around transformers whose ratios are not the same.
    NegativeSequenceThroughWindings(Vec<i64>),
    /// Buses where nothing returns the negative-sequence current of an
    /// unbalanced fault.
    NoNegativeSequence(Vec<i64>),
    /// Buses where nothing returns either the negative- or the zero-sequence
    /// current of a line-to-earth fault, so that the voltages of the two other
    /// lines are not determined.
    NothingButTheFault(Vec<i64>),
    /// Loads that feed in and count as an impedance in a fault.
    LoadsThatFeedIn(Vec<ElementRef>),
    /// Buses where converters count with their full short-circuit current
    /// in a fault during which the positive-sequence voltage, with what they
    /// feed in, is where it was before or above, and by what share at most
    /// they raise its current.
    ConvertersAtFullVoltage {
        /// The buses.
        buses: Vec<i64>,
        /// What they add, as a share of the current without them.
        by: f64,
    },
}

/// The current of a fault in the states that the network can be in.
#[derive(Debug, Clone, PartialEq)]
pub struct StatesOfFault {
    /// The bus of the fault.
    pub bus: i64,
    /// `ikss_ka` in the state that the results are those of.
    pub ikss_ka: f64,
    /// The same in the others, ascending.
    pub others_ka: Vec<f64>,
}

impl fmt::Display for StatesOfFault {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        // four digits, however small the current is
        let digits = |ka: f64| {
            let ka = if ka < 1e-9 { 0.0 } else { ka };
            let before = if ka > 0.0 { ka.log10().floor() } else { 3.0 };
            format!("{ka:.*}", (3.0 - before).max(0.0) as usize)
        };
        write!(f, "bus {} ({} kA", self.bus, digits(self.ikss_ka))?;
        for &other in &self.others_ka {
            write!(f, " or {}", digits(other))?;
        }
        f.write_str(")")
    }
}

/// Who is without a value that goes by the decay of the d.c. component of a
/// fault where that can grow.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WithoutValue {
    /// The fault: its columns hold NaN.
    Fault,
    /// Every source that has no way of its own to the fault: its columns hold
    /// NaN.
    Sources,
    /// Nobody. The fault has the values of the standard's factors, which go by
    /// `R/X` at its place alone.
    Nobody,
}

/// Why a network without a feeder and a generator is not calculated where
/// asynchronous machines are in it, and what to do.
pub(crate) const OF_MACHINES_ALONE: &str = ". Machines that nothing supplies run on for a moment \
     only, which is not calculated: what they add to a fault beside a supply is in the tables of \
     the sources (branch_results = True)";

/// Those of `elements` that a fault from an operating point is not calculated
/// with where they are in service.
pub(crate) fn without_a_model(elements: &[ElementRef]) -> Vec<ElementRef> {
    let is_one = |element: &&ElementRef| matches!(element.kind, Kind::Xward | Kind::Dcline);
    elements.iter().filter(is_one).copied().collect()
}

/// Places in a network, as a message names them: buses, and points inside of
/// elements, such as the star point of a three-winding transformer.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Places {
    /// The labels of the buses.
    pub buses: Vec<i64>,
    /// The names of the points that are no bus.
    pub inside: Vec<String>,
}

impl fmt::Display for Places {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let word = if self.buses.len() == 1 {
            "bus"
        } else {
            "buses"
        };
        if !self.buses.is_empty() {
            write!(f, "{word} {}", Listed(&self.buses))?;
            if self.inside.is_empty() {
                return Ok(());
            }
            f.write_str(" and at ")?;
        }
        write!(f, "{}", Listed(&self.inside))
    }
}

/// What there is in place of a solution that a network is not operated at.
#[derive(Debug, Clone, PartialEq)]
pub enum Instead {
    /// Another one.
    Another {
        /// The voltage at the first of the buses, per unit.
        here: Complex64,
        /// What it is in the other solution.
        there: Complex64,
    },
    /// None that was found.
    None {
        /// The least share to which the injections of one of the parts can
        /// rise together, if there is a solution for any.
        level: Option<f64>,
    },
    /// The power flow keeps machines within reactive limits, and what can take
    /// its place has to do so too.
    WithinLimits(LimitsKept),
}

/// How a power flow keeps machines within their reactive limits.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LimitsKept {
    /// It searches for a state that no voltage controller would leave.
    BySearch,
    /// A machine that has reached a limit stays there, as in pandapower.
    ForGood,
}

/// A part of the network that is at a solution which it is not operated at.
#[derive(Debug, Clone, PartialEq)]
pub struct Beyond {
    /// The rows of the part.
    pub rows: Vec<usize>,
    /// The share of its injections that there is another solution for: 1 for
    /// all of them, NaN if none is known.
    pub level: f64,
    /// The voltages of the rows in that one, or without injections, per unit.
    pub voltages: Vec<Complex64>,
}

/// Some of a list, and how many more there are.
pub(crate) struct Listed<'a, T>(pub(crate) &'a [T]);

impl<T: fmt::Display> fmt::Display for Listed<'_, T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        const SHOWN: usize = 5;
        let shown = if self.0.len() > SHOWN + 1 {
            SHOWN
        } else {
            self.0.len()
        };
        for (k, item) in self.0[..shown].iter().enumerate() {
            match k {
                0 => {}
                k if k + 1 == self.0.len() => f.write_str(" and ")?,
                _ => f.write_str(", ")?,
            }
            write!(f, "{item}")?;
        }
        match self.0.len() - shown {
            0 => Ok(()),
            more => write!(f, " and {more} more"),
        }
    }
}

struct Pair<'a>(&'a (ElementRef, ElementRef));

impl fmt::Display for Pair<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let (generator, transformer) = self.0;
        write!(f, "{generator} with {transformer}")
    }
}

struct AtBus<'a>(&'a (ElementRef, i64));

impl fmt::Display for AtBus<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let (source, bus) = self.0;
        write!(f, "{source} in a fault at bus {bus}")
    }
}

impl fmt::Display for Caveat {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let buses = |buses: &[i64]| {
            let word = if buses.len() == 1 { "bus" } else { "buses" };
            format!("{word} {}", Listed(buses))
        };
        match self {
            Caveat::SourcesLeftOut(elements) => write!(
                f,
                "left out, though able to feed a fault: {}. The highest currents are too low by \
                 what they add. A storage or another converter counts if it is entered as a static \
                 generator with sn_mva, k and current_source = True",
                Listed(elements)
            ),
            Caveat::WithoutVoltageSource {
                buses: at,
                sources: there,
                machines,
            } => write!(
                f,
                "at {} the results are NaN, which does not mean that no current flows: no network \
                 feeder and no generator supplies this part of the network, only {}{}",
                buses(at),
                Listed(there),
                if *machines {
                    OF_MACHINES_ALONE
                } else {
                    ", and the equivalent voltage source has nothing to calculate with there"
                }
            ),
            Caveat::PowerStationUnits(pairs) => {
                let pairs: Vec<Pair<'_>> = pairs.iter().map(Pair).collect();
                write!(
                    f,
                    "{}: nothing but the transformer joins the generator to the network, as in a \
                     power station unit. Generator and transformer are corrected on their own (K_G, \
                     K_T) and not as a unit (K_S, K_SO), which can make the currents some percent \
                     too low or too high. Name the transformer in power_station_trafo of the \
                     generator if they are one, and say in oltc of the transformer whether it has \
                     an on-load tap changer",
                    Listed(&pairs)
                )
            }
            Caveat::UnitsWithAnotherWay(pairs) => {
                let pairs: Vec<Pair<'_>> = pairs.iter().map(Pair).collect();
                write!(
                    f,
                    "{}: taken for a power station unit, which has no way to the network but its \
                     transformer. The two are corrected together (K_S, K_SO), and the transformer \
                     has no factor while the generator is not in operation. Here an external grid or \
                     another transformer to a higher voltage is at the same busbar. If that is a \
                     busbar of the network, leave power_station_trafo of its generators empty; equal \
                     transformers in parallel are one row with parallel above 1",
                    Listed(&pairs)
                )
            }
            Caveat::UnitsNotNamed(elements) => write!(
                f,
                "{}: taken for the transformer of a power station unit, without K_T, since \
                 power_station_unit is set or a generator names it that is not in operation with it. \
                 The generator in service at the low-voltage side does not name it in \
                 power_station_trafo and is corrected as one on its own, with K_G instead of K_S or \
                 K_SO",
                Listed(elements)
            ),
            Caveat::SharedNeutralImpedance(elements) => write!(
                f,
                "{}: the row stands for several transformers in parallel, and rn_ohm, xn_ohm are \
                 taken as one impedance for all of their neutrals. If each has its own, give each \
                 a row of its own",
                Listed(elements)
            ),
            Caveat::CoreLeftOut(elements) => write!(
                f,
                "{}: a three-winding transformer with an earthed neutral and without a delta \
                 winding. Zero-sequence current also returns through its core and tank; its table \
                 has no columns for that impedance, which is left out. The currents to earth are \
                 too low where the network is earthed otherwise as well; where they return through \
                 capacitances only, the core is a coil beside these, and they can be off either \
                 way. A stabilising winding that is not brought out is a delta: name it in \
                 vector_group",
                Listed(elements)
            ),
            Caveat::MachineWithoutZeroSequence(elements) => write!(
                f,
                "{}: the zero-sequence reactance of the generator itself is given as zero (x0_ohm), \
                 so that it does not limit the current. No machine has none; enter it. Tables that \
                 an earlier version of perunit made hold 0 where no value was given",
                Listed(elements)
            ),
            Caveat::StepOfNominalVoltage(elements) => write!(
                f,
                "{}: the two buses differ in their nominal voltage. Voltages in per unit pass \
                 unchanged, as through a transformer of that ratio; give both buses the same vn_kv",
                Listed(elements)
            ),
            Caveat::BusesExchanged(elements) => write!(
                f,
                "{}: the rated voltages of the windings fit vn_kv of the buses better with two of \
                 the buses exchanged. It is calculated as it stands, connected the wrong way round",
                Listed(elements)
            ),
            Caveat::HeldAgainstSetpoint(at) => write!(
                f,
                "at {} the machines are held at a reactive limit although the voltage is on the \
                 side of the setpoint where they could hold it: no solution was found in which \
                 they do",
                buses(at)
            ),
            Caveat::UnequalPhaseShifts { elements, degrees } => write!(
                f,
                "{}: the phase shifts (shift_degree, tap changers) around a loop, or between two \
                 references, do not add up, and an angle of {degrees:.0} degrees is left that \
                 drives a current whatever the load. Transformers in parallel need the same \
                 vector group",
                Listed(elements)
            ),
            Caveat::VectorGroupsDiffer(elements) => write!(
                f,
                "{}: the phase shifts around the loop these are in do not add up. A three-phase \
                 fault leaves them out and is calculated as if they did; in operation they drive a \
                 current around the loop whatever the load. Transformers in parallel need the same \
                 vector group",
                Listed(elements)
            ),
            Caveat::TapWithoutEffect { elements, missing } => write!(
                f,
                "{}: the tap changer is away from its neutral position and has no effect without \
                 {missing}, as in pandapower. The voltages are those of the neutral position",
                Listed(elements)
            ),
            Caveat::TableWithoutSide(elements) => write!(
                f,
                "{}: the characteristic table gives a ratio or an angle, which has no effect \
                 without tap_side, as in pandapower. Its short-circuit voltages count",
                Listed(elements)
            ),
            Caveat::OneReactance(elements) => write!(
                f,
                "{}: xft_pu and xtf_pu differ, and a DC power flow takes xft_pu for both \
                 directions, as pandapower does",
                Listed(elements)
            ),
            Caveat::LineOrTransformer(elements) => write!(
                f,
                "{}: can be a line whose legs (bf_pu, bt_pu) differ or a transformer off its nominal \
                 ratio, whose legs have conductances as well (gf_pu, gt_pu). Without resistance \
                 there are none, and it is taken for a line; what has half of them or more is \
                 taken for a transformer. Enter a transformer as one",
                Listed(elements)
            ),
            Caveat::TapOutOfRange { elements, column } => {
                let range = column.trim_end_matches("pos");
                write!(
                    f,
                    "{}: {column} is outside of the range from {range}min to {range}max, and is \
                     calculated as it stands",
                    Listed(elements)
                )
            }
            Caveat::LowVoltage { at, lowest_pu } => write!(
                f,
                "at {at} the voltage is below half the nominal one, down to {lowest_pu:.3} p.u. The \
                 equations of a power flow have solutions at which no network is operated; \
                 another start (init) may lead to another. Or vn_kv does not fit the transformers"
            ),
            Caveat::HighVoltage { at, highest_pu } => write!(
                f,
                "at {at} the voltage is above one and a half times the nominal one, up to \
                 {highest_pu:.3} p.u. Look for a transformer connected the wrong way round, for \
                 vn_kv of a bus that does not fit the transformers, for a setpoint that is not \
                 per unit, or for more power fed in at the end of a line than it is made for"
            ),
            Caveat::NotOperatedAt { buses: at, instead } => write!(
                f,
                "at {} the solution is not one that the network is operated at: a machine is past \
                 the angle at which it falls out of step, or a voltage below the one at which it \
                 collapses. {}",
                buses(at),
                match instead {
                    Instead::Another { here, there } => {
                        let of = |v: &Complex64| {
                            let degrees = v.arg().to_degrees();
                            format!("{:.4} p.u. at {degrees:.1} degrees", v.norm())
                        };
                        format!(
                            "There is another one, which init=\"continuation\" finds, with {} at \
                             bus {} instead of {}",
                            of(there),
                            at[0],
                            of(here)
                        )
                    }
                    Instead::None { level: Some(level) } => format!(
                        "No other one was found: the injections there can rise together to {:.0} % \
                         of what they are",
                        (100.0 * level).floor()
                    ),
                    Instead::None { level: None } => "No other one was found".to_owned(),
                    Instead::WithinLimits(LimitsKept::BySearch) => {
                        "No other one was found within the reactive limits".to_owned()
                    }
                    Instead::WithinLimits(LimitsKept::ForGood) => {
                        "enforce_q_lims=True looks for another one".to_owned()
                    }
                }
            ),
            Caveat::SetpointOutOfRange { elements, vm_pu } => write!(
                f,
                "{}: the voltage is set to less than half the nominal one or to more than one and \
                 a half times of it ({vm_pu} p.u.). A setpoint is per unit of vn_kv, not in kV. A \
                 DC power flow takes it for what it is, and the currents and loadings with it",
                Listed(elements)
            ),
            Caveat::MoreThanTheirReactance { elements, times } => write!(
                f,
                "{}: the power is up to {times:.1} times U^2/X, the most that a reactance X lets \
                 through at nominal voltage. A DC power flow is linear and has angles for any \
                 power; whether the network can be operated so is for runpp to say",
                Listed(elements)
            ),
            Caveat::PastTheirLimit { elements, degrees } => write!(
                f,
                "{}: the voltages at the two ends are more than 90 degrees apart, up to {degrees:.0} \
                 degrees, which no line and no transformer runs at. The equations of a power flow \
                 have solutions at which no network is operated; another start (init) or another \
                 algorithm may lead to another",
                Listed(elements)
            ),
            Caveat::PeakBelowMethodC { buses: at, by } => write!(
                f,
                "at {} the factor of the peak current from R/X at the fault is up to {:.0} % below \
                 that of method C. It holds where one path leads from one source to the fault; \
                 use method C",
                buses(at),
                100.0 * by
            ),
            Caveat::GrowingDcComponent {
                buses: at,
                elements,
                columns,
                without,
            } => {
                write!(f, "a d.c. component of a fault at {} can grow: ", buses(at))?;
                match elements.len() {
                    // an impedance element that is not the same either way
                    0 => f.write_str("the network has")?,
                    1 => write!(f, "{} has", Listed(elements))?,
                    _ => write!(f, "{} have", Listed(elements))?,
                }
                let it = if elements.len() > 1 { "them" } else { "it" };
                let are = if columns.len() == 1 { "is" } else { "are" };
                write!(
                    f,
                    " a negative resistance or reactance, and what lies in a loop with {it} does \
                     not make up for that. {} ",
                    Listed(columns),
                )?;
                match without {
                    WithoutValue::Fault => write!(f, "{are} NaN"),
                    WithoutValue::Sources => write!(
                        f,
                        "of the sources in whose currents it has a part {are} NaN"
                    ),
                    WithoutValue::Nobody => write!(
                        f,
                        "of the fault {are} by the factors of the standard, which do not know of that"
                    ),
                }
            }
            Caveat::NoCurrentZero { buses: at, delay_s } => write!(
                f,
                "at {} the d.c. component is above the peak of the symmetrical current {delay_s} s \
                 after the fault: the current has no zero for a circuit breaker to interrupt it at \
                 until that component has decayed further",
                buses(at)
            ),
            Caveat::NoCurrentZeroOfSource { sources, delay_s } => {
                let sources: Vec<AtBus<'_>> = sources.iter().map(AtBus).collect();
                write!(
                    f,
                    "{}: {delay_s} s after the beginning the d.c. component of what the source \
                     feeds in is above the peak of its symmetrical current. A circuit breaker of \
                     its own (a generator circuit breaker) finds no zero to interrupt it at until \
                     that component has decayed further, whatever the whole current of the fault \
                     does",
                    Listed(&sources)
                )
            }
            Caveat::WithoutReference {
                buses: at,
                sources: there,
            } => {
                write!(
                    f,
                    "at {} the results are NaN, which does not mean that no current flows: no \
                     external grid and no slack generator supplies this part of the network, only \
                     {}, so that it has no operating point. In an island enter one grid-forming \
                     converter as an external grid or as a generator with slack = True",
                    buses(at),
                    Listed(there)
                )?;
                match without_a_model(there)[..] {
                    [] => Ok(()),
                    ref some => write!(
                        f,
                        ", in place of {}, which calc_fault does not model",
                        Listed(some)
                    ),
                }
            }
            Caveat::NoStateFound(at) => write!(
                f,
                "at {} the results are NaN: no currents were found at which every converter does \
                 what net.converter says of it within its limit. There may be none: a converter \
                 whose angle refers to the voltage at its terminals during the fault \
                 (angle_reference = \"terminal\") loses synchronism if the network cannot take \
                 its current at that angle",
                buses(at)
            ),
            Caveat::SeveralStates(faults) => write!(
                f,
                "during a fault at {} more than one state of the network agrees with what \
                 net.converter says of the converters. The results are those of the one whose \
                 voltages at the converters are nearest in magnitude to those before the fault, \
                 with the first of these currents. Which one the network ends in, if in any, \
                 depends on the dynamics of the controls, which are not calculated: for the \
                 sensitivity of a protection the smallest current counts. The states are searched \
                 for, so that one that is not named here can exist all the same",
                Listed(faults)
            ),
            Caveat::StoppedTogether(faults) => write!(
                f,
                "during a fault at {} several converters are below their vm_block_pu in the same \
                 state and stop at the same instant. If one of them stops later than the others, \
                 its voltage recovers without them and it feeds on: the results have the first of \
                 these currents, and the others are those with one of them left. Which stops first \
                 is a matter of delays that net.converter does not have",
                Listed(faults)
            ),
            Caveat::OutOfStep(converters) => {
                let converters: Vec<AtBus<'_>> = converters.iter().map(AtBus).collect();
                write!(
                    f,
                    "{}: no angle was found at which the network takes the current that the \
                     converter wants to feed in (angle_reference = \"terminal\"). It counts as out \
                     of step, and since its voltage without it is below vm_block_pu as stopped. \
                     Until it has stopped its current turns against that of the network",
                    Listed(&converters)
                )
            }
            Caveat::NothingHoldsTheVoltage(at) => write!(
                f,
                "during a fault at {} every source that holds a voltage has stopped (vm_block_pu), \
                 and converters that follow the voltage feed in alone. No such converter can keep \
                 an island: their currents are those that net.converter asks for until their \
                 protection finds out. Take them out of service, or give them a vm_block_pu as \
                 well, for the current that is left",
                buses(at)
            ),
            Caveat::OvervoltageAtConverters {
                converters,
                highest_pu,
            } => {
                let converters: Vec<AtBus<'_>> = converters.iter().map(AtBus).collect();
                write!(
                    f,
                    "{}: more than one and a half times its nominal voltage during the fault, up \
                     to {highest_pu:.3} p.u. Its protection would stop a converter there, which is \
                     not modelled. Look at the capacitances of the network, at a reactive current \
                     that the network cannot take, and at the results with the converter out of \
                     service",
                    Listed(&converters)
                )
            }
            Caveat::NoVoltageToFollow(converters) => {
                let converters: Vec<AtBus<'_>> = converters.iter().map(AtBus).collect();
                write!(
                    f,
                    "{}: the fault leaves nothing of the voltage whose angle the converter follows \
                     (angle_reference = \"terminal\"). Its current is taken at the angle of the \
                     voltage before the fault where that voltage is zero, and at that of the \
                     remainder where it is not, with currents of the fault that can be far apart. \
                     No control has an angle there: say with vm_block_pu below which voltage the \
                     converter stops, or with angle_reference = \"prefault\" that it keeps its \
                     angle",
                    Listed(&converters)
                )
            }
            Caveat::NegativeSequenceThroughLoads(at) => write!(
                f,
                "at {} no machine, no external grid and no converter that runs and has x2_pu \
                 carries the negative-sequence current of the fault, only loads, capacitances and \
                 the cores of transformers: the currents and voltages of the lines depend on what \
                 these are at that moment",
                buses(at)
            ),
            Caveat::NegativeSequenceThroughLoadsAndWindings(at) => write!(
                f,
                "at {} no machine, no external grid and no converter that runs and has x2_pu \
                 carries the negative-sequence current of the fault: it goes through loads, \
                 capacitances and the cores of transformers, and circulates in transformers whose \
                 ratios are not the same. The currents and voltages of the lines depend on what \
                 those are at that moment, and on by how much the ratios differ",
                buses(at)
            ),
            Caveat::NegativeSequenceThroughWindings(at) => write!(
                f,
                "at {} no machine, no external grid and no converter that runs and has x2_pu \
                 carries the negative-sequence current of the fault, and no load either: it only \
                 circulates in transformers whose ratios are not the same, so that the currents \
                 and voltages of the lines depend on by how much these differ",
                buses(at)
            ),
            Caveat::NoNegativeSequence(at) => write!(
                f,
                "at {} nothing carries the negative-sequence current of the fault: no machine, no \
                 external grid, no converter that runs and has x2_pu, no load, no capacitance and \
                 no core of a transformer. It draws none, and between two lines, or from one line \
                 to earth, no current at all",
                buses(at)
            ),
            Caveat::NothingButTheFault(at) => write!(
                f,
                "at {} neither the negative- nor the zero-sequence current of the fault has a way \
                 back: no machine, no external grid, no converter that runs and has x2_pu, no load, \
                 no capacitance and no neutral that is earthed. It draws none, and nothing \
                 determines the voltages of the two other lines, which are NaN",
                buses(at)
            ),
            Caveat::LoadsThatFeedIn(elements) => write!(
                f,
                "{}: feeds in active power and counts as an impedance during the fault, as every \
                 load does. A source is better entered as what it is",
                Listed(elements)
            ),
            Caveat::ConvertersAtFullVoltage { buses: at, by } => write!(
                f,
                "at {} converters raise the voltage that drives the fault by up to {:.0} %, and \
                 with it the current and the voltages during the fault, though with what they feed \
                 in the positive-sequence voltage there is no lower than before the fault. The \
                 method counts them with k times their rated current, as in a three-phase fault; \
                 at such a voltage they would not feed that much. What is found is an upper limit, \
                 and a lower one with the converters out of service",
                buses(at),
                100.0 * by
            ),
        }
    }
}

/// One caveat for all elements that have the same thing about them.
fn in_groups(notes: impl Iterator<Item = (ElementRef, Note)>) -> Vec<Caveat> {
    let mut groups: Vec<(Note, Vec<ElementRef>)> = Vec::new();
    for (element, note) in notes {
        match groups.iter_mut().find(|(group, _)| *group == note) {
            Some((_, elements)) => elements.push(element),
            None => groups.push((note, vec![element])),
        }
    }
    groups
        .into_iter()
        .map(|(note, elements)| match note {
            Note::StepOfNominalVoltage => Caveat::StepOfNominalVoltage(elements),
            Note::BusesExchanged => Caveat::BusesExchanged(elements),
            Note::LineOrTransformer => Caveat::LineOrTransformer(elements),
            Note::UnitNotNamed => Caveat::UnitsNotNamed(elements),
            Note::TapWithoutEffect { missing } => Caveat::TapWithoutEffect { elements, missing },
            Note::TableWithoutSide => Caveat::TableWithoutSide(elements),
            Note::TapOutOfRange { column } => Caveat::TapOutOfRange { elements, column },
        })
        .collect()
}

impl Caveat {
    /// One of each kind from those about the faults that two networks were
    /// solved for ([`ShortCircuit::inside_units`]): what is said of single
    /// buses is said once for all of them.
    pub fn joined(caveats: Vec<Caveat>) -> Vec<Caveat> {
        let mut out: Vec<Caveat> = Vec::new();
        for caveat in caveats {
            let same_kind = out.iter_mut().any(|other| match (other, &caveat) {
                (
                    Caveat::PeakBelowMethodC { buses, by },
                    Caveat::PeakBelowMethodC {
                        buses: more,
                        by: here,
                    },
                )
                | (
                    Caveat::ConvertersAtFullVoltage { buses, by },
                    Caveat::ConvertersAtFullVoltage {
                        buses: more,
                        by: here,
                    },
                ) => {
                    buses.extend(more);
                    buses.sort_unstable();
                    *by = by.max(*here);
                    true
                }
                (
                    Caveat::GrowingDcComponent {
                        buses,
                        elements,
                        columns,
                        without,
                    },
                    Caveat::GrowingDcComponent {
                        buses: more,
                        elements: of_these,
                        columns: here,
                        without: too,
                    },
                ) if (&*elements, &*columns, &*without) == (of_these, here, too) => {
                    buses.extend(more);
                    buses.sort_unstable();
                    true
                }
                (
                    Caveat::NoCurrentZero { buses, .. },
                    Caveat::NoCurrentZero { buses: more, .. },
                ) => {
                    buses.extend(more);
                    buses.sort_unstable();
                    true
                }
                (
                    Caveat::NoCurrentZeroOfSource { sources, .. },
                    Caveat::NoCurrentZeroOfSource { sources: more, .. },
                ) => {
                    sources.extend(more);
                    sources.sort_unstable_by_key(|(source, bus)| (*bus, *source));
                    true
                }
                _ => false,
            });
            if !same_kind {
                out.push(caveat);
            }
        }
        out
    }
}

impl crate::Compiled {
    /// What whoever reads the results of a power flow has to know.
    pub fn caveats(&self) -> Vec<Caveat> {
        let unequal = self.unequal_shifts.clone();
        in_groups(self.notes.iter().copied())
            .into_iter()
            .chain(unequal.map(|unequal| Caveat::UnequalPhaseShifts {
                elements: unequal.elements,
                degrees: unequal.degrees,
            }))
            .collect()
    }

    /// What whoever reads the results of a DC power flow has to know.
    pub fn dc_caveats(&self) -> Vec<Caveat> {
        let mut out = self.caveats();
        // one that turns the phases stands for a transformer and has the same
        // reactance both ways
        let impedances = (self.branches.iter())
            .filter(|branch| branch.element.kind == Kind::Impedance && branch.shift == 0.0);
        let differ: Vec<ElementRef> = impedances
            .filter(|branch| {
                let [there, back] = [branch.y[1], branch.y[2]].map(|y| y.inv().im);
                (there - back).abs() > 1e-9 * there.abs().max(back.abs())
            })
            .map(|branch| branch.element)
            .collect();
        if !differ.is_empty() {
            out.push(Caveat::OneReactance(differ));
        }
        let unclear: Vec<ElementRef> = (self.branches.iter())
            .filter(|branch| branch.element.kind == Kind::Impedance)
            .filter(|branch| line_or_transformer(branch.y))
            .map(|branch| branch.element)
            .collect();
        if !unclear.is_empty() {
            out.push(Caveat::LineOrTransformer(unclear));
        }
        out
    }

    /// What whoever reads the voltages of this solution has to know, which is
    /// that no network is operated at it: buses below half their nominal
    /// voltage or above one and a half times of it, or branches with more
    /// than a quarter of a turn between their ends. A line that feeds a load
    /// of constant power has two solutions, and the one it can be operated at
    /// has more than half the voltage of the source; one between two voltages
    /// that are held has two as well, one on either side of 90 degrees. A
    /// voltage that is far too high is mostly an error in the data.
    pub fn caveats_of(&self, voltages: &[Complex64]) -> Vec<Caveat> {
        let mut degrees = 0.0f64;
        let mut past: Vec<ElementRef> = (self.branches.iter())
            .filter(|branch| {
                let across = branch.turned_across(voltages);
                if across.re < 0.0 {
                    degrees = degrees.max(across.arg().abs().to_degrees());
                }
                across.re < 0.0
            })
            .map(|branch| branch.element)
            .collect();
        // the branches of a three-winding transformer lie side by side
        past.dedup();
        let past = (!past.is_empty()).then_some(Caveat::PastTheirLimit {
            elements: past,
            degrees,
        });
        let low = self.where_it_is(voltages, |vm| vm < LOWEST_PU);
        let low = low.map(|(at, vm)| Caveat::LowVoltage {
            at,
            lowest_pu: vm.into_iter().fold(f64::INFINITY, f64::min),
        });
        let high = self.where_it_is(voltages, |vm| vm > HIGHEST_PU);
        let high = high.map(|(at, vm)| Caveat::HighVoltage {
            at,
            highest_pu: vm.into_iter().fold(0.0, f64::max),
        });
        past.into_iter().chain(low).chain(high).collect()
    }

    /// What there is to say of parts of the network that are at a solution which
    /// it is not operated at, or may be: nothing of one whose other solution is
    /// the same. `limits` if the power flow keeps any.
    pub fn caveats_not_operated_at(
        &self,
        voltages: &[Complex64],
        parts: &[Beyond],
        limits: Option<LimitsKept>,
    ) -> Vec<Caveat> {
        // Two solutions that are closer than this are one: two ways to it end so
        // far apart if the tolerance is much on the base of a small network, and
        // what is written of the voltages would hardly show a difference.
        const APART_PU: f64 = 3e-3;
        let is_bus = |row: usize| row < self.problem.n_bus() - self.provenance.internal_rows;
        // those with another solution, those with one for a share of the
        // injections, and those with none that is known
        let (mut others, mut shares, mut none) = (Vec::new(), Vec::new(), Vec::new());
        let mut least = f64::INFINITY;
        for part in parts {
            let there = part.rows.iter().copied().zip(part.voltages.iter().copied());
            let furthest = there
                .filter(|&(row, _)| is_bus(row) && self.problem.bus_types[row] != BusType::Ref)
                .map(|(row, there)| ((voltages[row] - there).norm(), row, there))
                .max_by(|a, b| a.0.total_cmp(&b.0));
            let Some(furthest) = furthest else {
                continue;
            };
            if part.level >= 1.0 && furthest.0 <= APART_PU {
                continue;
            }
            if part.level.is_nan() || limits.is_some() {
                none.push(furthest);
            } else if part.level >= 1.0 {
                others.push(furthest);
            } else {
                least = least.min(part.level);
                shares.push(furthest);
            }
        }
        let instead_of_none = limits.map_or(Instead::None { level: None }, Instead::WithinLimits);
        let instead_of_shares = Instead::None { level: Some(least) };
        let mut caveats = Vec::new();
        for (mut found, instead) in [
            (others, None),
            (shares, Some(instead_of_shares)),
            (none, Some(instead_of_none)),
        ] {
            found.sort_by(|a, b| b.0.total_cmp(&a.0).then(a.1.cmp(&b.1)));
            let Some(&(_, row, there)) = found.first() else {
                continue;
            };
            let here = voltages[row];
            caveats.push(Caveat::NotOperatedAt {
                buses: (found.iter())
                    .map(|&(_, row, _)| self.provenance.bus_of_row[row])
                    .collect(),
                instead: instead.unwrap_or(Instead::Another { here, there }),
            });
        }
        caveats
    }

    /// What there is to say of the angles, in radians, that solve the
    /// [`dc_problem`](Self::dc_problem). It is linear and has a solution for
    /// any power, also for more than a reactance lets through; and it takes
    /// the magnitudes of the voltages from the setpoints, whatever these are.
    pub fn dc_caveats_of(&self, angles: &[f64]) -> Vec<Caveat> {
        let mut times = 1.0f64;
        let mut elements: Vec<ElementRef> = Vec::new();
        for branch in &self.branches {
            // at nominal voltage the angle over a reactance is its power as a
            // multiple of U^2/X, and an alternating current carries the sine
            let across = (angles[branch.from] - angles[branch.to] - branch.shift).abs();
            if across > 1.0 {
                times = times.max(across);
                elements.push(branch.element);
            }
        }
        elements.dedup();
        let more =
            (!elements.is_empty()).then_some(Caveat::MoreThanTheirReactance { elements, times });
        more.into_iter()
            .chain(self.setpoint_out_of_range())
            .collect()
    }

    fn setpoint_out_of_range(&self) -> Option<Caveat> {
        let mut far = 1.0f64;
        let mut elements: Vec<ElementRef> = Vec::new();
        for (row, v) in self.problem.v_start.iter().enumerate() {
            let vm = v.norm();
            if (LOWEST_PU..=HIGHEST_PU).contains(&vm) {
                continue;
            }
            if vm.ln().abs() > far.ln().abs() {
                far = vm;
            }
            let sets = |element: &&ElementRef| {
                matches!(element.kind, Kind::ExtGrid | Kind::Gen | Kind::Dcline)
            };
            elements.extend(self.provenance.at_row[row].iter().filter(sets));
            // an extended ward sets that of a point behind its impedance
            let behind = (self.branches.iter())
                .filter(|branch| branch.element.kind == Kind::Xward)
                .filter(|branch| branch.from == row || branch.to == row)
                .map(|branch| branch.element);
            if row >= self.problem.n_bus() - self.provenance.internal_rows {
                elements.extend(behind);
            }
        }
        elements.sort_unstable();
        elements.dedup();
        // as it was entered: turned by an angle it has a rounding of its own
        let vm_pu = format!("{far:.9e}").parse().unwrap_or(far);
        (!elements.is_empty()).then_some(Caveat::SetpointOutOfRange { elements, vm_pu })
    }

    /// The buses at which the magnitude of the voltage is `wrong`, with what it
    /// is. A point inside of an element is there only if no bus beside it is.
    fn where_it_is(
        &self,
        voltages: &[Complex64],
        wrong: fn(f64) -> bool,
    ) -> Option<(Places, Vec<f64>)> {
        let vm: Vec<f64> = voltages.iter().map(|v| v.norm()).collect();
        let buses = vm.len() - self.provenance.internal_rows;
        let mut named: Vec<bool> = vm.iter().map(|&vm| wrong(vm)).collect();
        if !named.contains(&true) {
            return None;
        }
        for branch in &self.branches {
            for (row, other) in [(branch.from, branch.to), (branch.to, branch.from)] {
                if row >= buses && other < buses && named[other] {
                    named[row] = false;
                }
            }
        }
        let rows = || (0..vm.len()).filter(|&row| named[row]);
        let places = Places {
            buses: (rows().take_while(|&row| row < buses))
                .map(|row| self.provenance.bus_of_row[row])
                .collect(),
            inside: (rows().filter(|&row| row >= buses))
                .map(|row| self.name_of_row(row))
                .collect(),
        };
        Some((places, rows().map(|row| vm[row]).collect()))
    }
}

/// An element in service that is not a feeder or a generator and can feed a
/// fault.
struct OtherSource {
    element: ElementRef,
    bus: i64,
    /// Whether the highest currents count it.
    counted: bool,
    /// Whether it is an asynchronous machine.
    machine: bool,
}

/// Motors, static generators, storages and extended wards in service.
fn other_sources(net: &Network) -> Vec<OtherSource> {
    let mut out = Vec::new();
    let mut add = |kind,
                   index: &[i64],
                   buses: &[i64],
                   in_service: &[bool],
                   counted: &dyn Fn(usize) -> bool,
                   machine: &dyn Fn(usize) -> bool| {
        for i in (0..index.len()).filter(|&i| in_service[i]) {
            out.push(OtherSource {
                element: ElementRef::new(kind, index[i]),
                bus: buses[i],
                counted: counted(i),
                machine: machine(i),
            });
        }
    };
    let (yes, no) = (&|_| true, &|_| false);
    let t = &net.storages;
    add(Kind::Storage, &t.index, &t.bus, &t.in_service, no, no);
    let t = &net.xwards;
    add(Kind::Xward, &t.index, &t.bus, &t.in_service, no, no);
    let t = &net.sgens;
    let asynchronous = |i: usize| {
        matches!(
            t.generator_type[i].as_deref(),
            Some("async" | "async_doubly_fed")
        )
    };
    let counted = |i: usize| t.current_source[i] || asynchronous(i);
    let (index, buses) = (&t.index, &t.bus);
    add(
        Kind::Sgen,
        index,
        buses,
        &t.in_service,
        &counted,
        &asynchronous,
    );
    let t = &net.motors;
    add(Kind::Motor, &t.index, &t.bus, &t.in_service, yes, yes);
    out
}

/// Whether all of `elements` are asynchronous machines, by the list of what
/// can feed a fault.
fn are_machines(elements: &[ElementRef], sources: &[OtherSource]) -> bool {
    let is_one = |element: &ElementRef| {
        let mut there = sources.iter().filter(|source| source.element == *element);
        there.any(|source| source.machine)
    };
    elements.iter().all(is_one)
}

/// The error for a network that no feeder and no generator supplies.
pub(crate) fn no_source(net: &Network) -> CompileError {
    let sources = other_sources(net);
    let others: Vec<ElementRef> = sources.iter().map(|source| source.element).collect();
    CompileError::NoSource {
        machines: are_machines(&others, &sources),
        others,
    }
}

/// What could feed a fault in a network without a voltage source, had it an
/// operating point: generators that are not the slack, static generators,
/// storages, extended wards, DC lines, and loads and wards that feed in, each
/// with its bus, and a DC line with both. Motors do not turn there.
pub(crate) fn sources_without_a_reference(net: &Network) -> Vec<(ElementRef, i64)> {
    let mut out = Vec::new();
    let mut add = |kind, index: &[i64], buses: &[i64], counts: &dyn Fn(usize) -> bool| {
        let rows = (0..index.len()).filter(|&i| counts(i));
        out.extend(rows.map(|i| (ElementRef::new(kind, index[i]), buses[i])));
    };
    let t = &net.gens;
    add(Kind::Gen, &t.index, &t.bus, &|i| t.in_service[i]);
    let t = &net.sgens;
    add(Kind::Sgen, &t.index, &t.bus, &|i| t.in_service[i]);
    let t = &net.storages;
    add(Kind::Storage, &t.index, &t.bus, &|i| t.in_service[i]);
    let t = &net.loads;
    let feeds_in = |i: usize| t.in_service[i] && t.p_mw[i] * t.scaling[i] < 0.0;
    add(Kind::Load, &t.index, &t.bus, &feeds_in);
    let t = &net.wards;
    let feeds_in = |i: usize| t.in_service[i] && t.ps_mw[i] + t.pz_mw[i] < 0.0;
    add(Kind::Ward, &t.index, &t.bus, &feeds_in);
    let t = &net.xwards;
    add(Kind::Xward, &t.index, &t.bus, &|i| t.in_service[i]);
    let t = &net.dclines;
    for i in (0..t.index.len()).filter(|&i| t.in_service[i]) {
        let element = ElementRef::new(Kind::Dcline, t.index[i]);
        out.extend([(element, t.from_bus[i]), (element, t.to_bus[i])]);
    }
    out
}

/// The parts of the network that nothing supplies but `sources` are in: the
/// buses of each, of those asked for and in that order, and the sources.
pub(crate) fn parts_with_a_source(
    unsupplied: &HashMap<i64, usize>,
    buses: &[i64],
    sources: impl IntoIterator<Item = (ElementRef, i64)>,
) -> Vec<(Vec<i64>, Vec<ElementRef>)> {
    let mut position: HashMap<usize, usize> = HashMap::new();
    let mut parts: Vec<(Vec<i64>, Vec<ElementRef>)> = Vec::new();
    for &bus in buses {
        let Some(&part) = unsupplied.get(&bus) else {
            continue;
        };
        let k = *position.entry(part).or_insert_with(|| {
            parts.push((Vec::new(), Vec::new()));
            parts.len() - 1
        });
        parts[k].0.push(bus);
    }
    for (element, bus) in sources {
        let part = unsupplied.get(&bus);
        if let Some(&k) = part.and_then(|part| position.get(part)) {
            // one with two buses can have both of them there
            if parts[k].1.last() != Some(&element) {
                parts[k].1.push(element);
            }
        }
    }
    parts.retain(|(_, sources)| !sources.is_empty());
    parts
}

impl ShortCircuit {
    /// What whoever reads the currents of faults at `buses` has to know, as
    /// far as it concerns the parts of the network these buses are in.
    pub fn caveats(&self, net: &Network, buses: &[i64]) -> Vec<Caveat> {
        let mut parts = UnionFind::new(self.problem.n_bus());
        for branch in &self.branches {
            parts.union(branch.from, branch.to);
        }
        let asked: HashSet<usize> = self
            .provenance
            .rows_of(buses)
            .into_iter()
            .map(|row| parts.find(row))
            .collect();
        let mut concerned = |row: usize| asked.contains(&parts.find(row));
        let maximum = self.options.fault.maximum;
        let others = other_sources(net);
        let mut out = Vec::new();

        if maximum {
            let left_out: Vec<ElementRef> = others
                .iter()
                .filter(|source| !source.counted)
                .filter(|source| {
                    self.provenance
                        .row_of_bus(source.bus)
                        .is_some_and(&mut concerned)
                })
                .map(|source| source.element)
                .collect();
            if !left_out.is_empty() {
                out.push(Caveat::SourcesLeftOut(left_out));
            }
        }

        let sources = others.iter().map(|source| (source.element, source.bus));
        let parts_of_it = parts_with_a_source(&self.unsupplied, buses, sources);
        out.extend(
            parts_of_it
                .into_iter()
                .map(|(buses, sources)| Caveat::WithoutVoltageSource {
                    buses,
                    machines: are_machines(&sources, &others),
                    sources,
                }),
        );

        if maximum {
            type Pairs = Vec<(ElementRef, ElementRef)>;
            for (units, caveat) in [
                (
                    self.power_station_units(net),
                    Caveat::PowerStationUnits as fn(Pairs) -> Caveat,
                ),
                (
                    self.units_with_another_way(net),
                    Caveat::UnitsWithAnotherWay,
                ),
            ] {
                let units = units.into_iter().filter(|&(row, _)| concerned(row));
                let units: Pairs = units.map(|(_, unit)| unit).collect();
                if !units.is_empty() {
                    out.push(caveat(units));
                }
            }
        }

        let mut here = |element: ElementRef| {
            let mut branches = self.branches.iter();
            branches.any(|branch| branch.element == element && concerned(branch.from))
        };
        let notes = self.notes.iter().copied();
        out.extend(in_groups(notes.filter(|&(element, _)| here(element))));
        let contradictions = angles_of_vector_groups(self).contradictions.into_iter();
        let here = contradictions.filter(|&(row, _)| concerned(row));
        out.extend(here.map(|(_, elements)| Caveat::VectorGroupsDiffer(elements)));
        out
    }

    /// The power station units at whose busbar an external grid is, or
    /// another transformer to a higher voltage, those whose generator is not in
    /// operation too: generator, transformer and a row at their voltage.
    fn units_with_another_way(&self, net: &Network) -> Vec<(usize, (ElementRef, ElementRef))> {
        let open_ends = self.vn_kv.len() - self.provenance.internal_rows;
        let units = self.units.iter();
        let units = units.map(|unit| (unit.trafo, unit.generators[0].0, &unit.rows));
        let at_rest = self.at_rest.iter();
        let at_rest = at_rest.map(|unit| (unit.trafo, unit.generator, &unit.rows));
        let mut out = Vec::new();
        for (trafo, generator, rows) in units.chain(at_rest) {
            let transformer = ElementRef::new(Kind::Trafo, net.trafos.index[trafo]);
            let feeders = self.feeders.iter().flatten();
            let fed = feeders.into_iter().any(|(row, _)| rows.contains(row));
            let leads_up = |branch: &Branch| {
                let joined = match branch.element.kind {
                    Kind::Trafo => branch.from.max(branch.to) < open_ends,
                    // from its star point
                    Kind::Trafo3w => true,
                    _ => false,
                };
                let up = |here: usize, there: usize| {
                    rows.contains(&here) && self.vn_kv[there] > self.vn_kv[here]
                };
                let (from, to) = (branch.from, branch.to);
                joined && branch.element != transformer && (up(from, to) || up(to, from))
            };
            if fed || self.branches.iter().any(leads_up) {
                let generator = ElementRef::new(Kind::Gen, net.gens.index[generator]);
                out.push((rows[0], (generator, transformer)));
            }
        }
        out
    }

    /// The generators that one transformer joins to the network, at its
    /// low-voltage side, and nothing else but transformers for their own
    /// needs, and that are not named as power station units; each with that
    /// transformer and the row it is at. Not those whose transformer is
    /// marked, of which there is a note. A busbar with
    /// another source or another way to one, or that feeds more than a
    /// unit's own needs, also through transformers, is that of a station
    /// and its transformer one of the network.
    fn power_station_units(&self, net: &Network) -> Vec<(usize, (ElementRef, ElementRef))> {
        // the auxiliaries of a unit take a few percent of its rating, at most about this share
        const OWN_NEEDS: f64 = 0.1;
        let n = self.problem.n_bus();
        let mut sources = vec![0_usize; n];
        let generators = self.generators.iter().flatten().map(|&(row, _)| row);
        let feeders = self.feeders.iter().flatten().map(|&(row, _)| row);
        for row in generators.chain(feeders) {
            sources[row] += 1;
        }
        for source in other_sources(net) {
            if let Some(row) = self.provenance.row_of_bus(source.bus) {
                sources[row] += usize::from(source.element.kind != Kind::Motor);
            }
        }
        let mut consumed = vec![0.0; n];
        let mut consume = |bus: i64, in_service: bool, s_mva: f64| {
            // a fault does not ask for the powers: one that is missing counts as none
            if let (Some(row), true) = (
                self.provenance.row_of_bus(bus),
                in_service && s_mva.is_finite(),
            ) {
                consumed[row] += s_mva;
            }
        };
        let t = &net.loads;
        for i in 0..t.len() {
            let s_mva = t.p_mw[i].hypot(t.q_mvar[i]) * t.scaling[i];
            consume(t.bus[i], t.in_service[i], s_mva);
        }
        let t = &net.wards;
        for i in 0..t.len() {
            let (p_mw, q_mvar) = (t.ps_mw[i] + t.pz_mw[i], t.qs_mvar[i] + t.qz_mvar[i]);
            consume(t.bus[i], t.in_service[i], p_mw.hypot(q_mvar));
        }
        let t = &net.motors;
        for i in 0..t.len() {
            let electrical = t.efficiency_n_percent[i] / 100.0 * t.cos_phi_n[i];
            consume(t.bus[i], t.in_service[i], t.pn_mech_mw[i] / electrical);
        }
        let mut at: Vec<Vec<usize>> = vec![Vec::new(); n];
        for (k, branch) in self.branches.iter().enumerate() {
            at[branch.from].push(k);
            at[branch.to].push(k);
        }
        // Goes from `start` through every branch but `without` until `enough`
        // says so of a row; whether it did.
        let search = |start: usize, without: usize, enough: &mut dyn FnMut(usize) -> bool| {
            let (mut seen, mut next) = (HashSet::from([start]), vec![start]);
            while let Some(row) = next.pop() {
                if enough(row) {
                    return true;
                }
                for &k in at[row].iter().filter(|&&k| k != without) {
                    let branch = &self.branches[k];
                    let other = branch.from + branch.to - row;
                    if seen.insert(other) {
                        next.push(other);
                    }
                }
            }
            false
        };
        let named = |i: usize| {
            let mut units = self.units.iter().flat_map(|unit| &unit.generators);
            units.any(|&(other, _)| other == i)
        };
        let unit = |(i, generator): (usize, &Option<(usize, f64)>)| {
            let (row, _) = (*generator).filter(|_| !named(i))?;
            // all that is at the busbar are two-winding transformers, and
            // one of them has its low-voltage side there
            let mut step_up = None;
            for &k in &at[row] {
                let branch = &self.branches[k];
                match (branch.element.kind, branch.to == row) {
                    (Kind::Trafo, false) => {}
                    (Kind::Trafo, true) if step_up.is_none() => step_up = Some(k),
                    _ => return None,
                }
            }
            let k = step_up?;
            let network = self.branches[k].from;
            let mut own_needs = 0.0;
            let station = search(row, k, &mut |there| {
                own_needs += consumed[there];
                there == network
                    || sources[there] > usize::from(there == row)
                    || own_needs > OWN_NEEDS * net.gens.sn_mva[i]
            });
            let joined = !station && search(network, k, &mut |there| sources[there] > 0);
            let generator = ElementRef::new(Kind::Gen, net.gens.index[i]);
            let transformer = self.branches[k].element;
            let said = self.notes.contains(&(transformer, Note::UnitNotNamed));
            (joined && !said).then_some((row, (generator, transformer)))
        };
        self.generators
            .iter()
            .enumerate()
            .filter_map(unit)
            .collect()
    }

    /// What whoever reads the peak and the thermal equivalent currents at
    /// `buses` has to know: where the factor of the peak current is not
    /// defined, and where that for radial networks is lower than it should
    /// be. The two currents can go by different factors, and what is said
    /// concerns those asked for.
    pub fn peak_caveats(&self, buses: &[i64], study: &FaultStudy, f_hz: f64) -> Vec<Caveat> {
        let faults = study.faults.iter().map(Seen::from);
        self.caveats_of_factors(buses, faults, f_hz)
    }

    /// What whoever reads the breaking currents of the faults at `buses` has
    /// to know: where the d.c. component is not defined, and where it is so
    /// large that a current has no zero, that of the fault as `table` has it
    /// ([`bus_results`](Self::bus_results)) or that of a source. Nothing if
    /// they are not asked for.
    pub fn breaking_caveats(
        &self,
        buses: &[i64],
        table: &ResultTable,
        study: &FaultStudy,
        f_hz: f64,
    ) -> Vec<Caveat> {
        let faults = study.faults.iter().map(Seen::from);
        self.caveats_of_breaking(buses, table, faults, true, f_hz)
    }

    /// The same for three-phase faults, or for unbalanced ones (not
    /// `balanced`), in which the symmetrical currents do not decay.
    fn caveats_of_breaking<'a>(
        &self,
        buses: &[i64],
        table: &ResultTable,
        faults: impl Iterator<Item = Seen<'a>>,
        balanced: bool,
        f_hz: f64,
    ) -> Vec<Caveat> {
        // a hundredth of the first peak is no matter for a breaker, however
        // little is left of the symmetrical current beside it
        const MATTERS: f64 = 0.01;
        let (Some(opening), Some(ib), Some(idc)) = (
            Opening::of(self, f_hz),
            table.column("ib_ka"),
            table.column("idc_ka"),
        ) else {
            return Vec::new();
        };
        let delay_s = opening.delay_s();
        let (mut undefined, mut without_zero) = (Vec::new(), Vec::new());
        for ((&bus, ib), idc) in table.index.iter().zip(ib).zip(idc) {
            if idc.is_nan() && !ib.is_nan() {
                let growth = self.growth.opening.as_ref();
                undefined.push(self.growing(growth, bus, &["idc_ka"], WithoutValue::Fault));
            } else if *idc > 2.0_f64.sqrt() * ib {
                without_zero.push(bus);
            }
        }
        // what feeds a fault at its own bus, which a breaker of its own has
        // to interrupt; and all of them where their currents are written
        let bus_of_row: HashMap<usize, i64> = buses
            .iter()
            .rev()
            .filter_map(|&bus| Some((self.provenance.row_of_bus(bus)?, bus)))
            .collect();
        let mut sources = Vec::new();
        for seen in faults {
            let Some(&bus) = bus_of_row.get(&seen.row) else {
                continue;
            };
            let shown = |feed: &&Feed| self.options.flows || feed.row == seen.row;
            let mut lack = false;
            for feed in self.feeds.iter().filter(shown) {
                let left = opening.left_of(feed, seen);
                let symmetrical = if balanced { left.symmetrical } else { 1.0 };
                lack |= left.dc.is_nan();
                if left.dc > symmetrical && left.dc > MATTERS {
                    sources.push((feed.element, bus));
                }
            }
            let growth = self.growth.opening.as_ref();
            if lack && growth.is_some_and(|loops| loops.decay(seen.row)) {
                undefined.push(self.growing(growth, bus, &["idc_ka"], WithoutValue::Sources));
            }
        }
        let mut out = Caveat::joined(undefined);
        if !without_zero.is_empty() {
            out.push(Caveat::NoCurrentZero {
                buses: without_zero,
                delay_s,
            });
        }
        if !sources.is_empty() {
            out.push(Caveat::NoCurrentZeroOfSource { sources, delay_s });
        }
        out
    }

    /// The same as [`peak_caveats`](Self::peak_caveats) from what the faults
    /// see.
    fn caveats_of_factors<'a>(
        &self,
        buses: &[i64],
        faults: impl Iterator<Item = Seen<'a>>,
        f_hz: f64,
    ) -> Vec<Caveat> {
        // what differs by less than this is not worth a word
        const NOTICEABLE: f64 = 0.01;
        let currents = &self.options.currents;
        if !currents.need_peak_factor() {
            return Vec::new();
        }
        let method_c = Currents {
            method: PeakMethod::EquivalentFrequency,
            ..*currents
        };
        let method_c_applies = matches!(f_hz, 50.0 | 60.0);
        let at_row: HashMap<usize, Seen<'_>> = faults.map(|seen| (seen.row, seen)).collect();
        let columns = |peak: bool, heat: bool| -> Option<&'static [&'static str]> {
            match (peak, heat) {
                (true, true) => Some(&["ip_ka", "ith_ka"]),
                (true, false) => Some(&["ip_ka"]),
                (false, true) => Some(&["ith_ka"]),
                (false, false) => None,
            }
        };
        let mut undefined = Vec::new();
        let (mut low, mut by) = (Vec::new(), 0.0);
        for &bus in buses {
            let Some(row) = self.provenance.row_of_bus(bus) else {
                continue;
            };
            let Some(&seen) = at_row.get(&row) else {
                continue;
            };
            let Factors { peak, m } = self.factors_at(seen, currents, f_hz);
            let by_method_c = self.factors_at(seen, &method_c, f_hz).peak;
            let below = 1.0 - peak / by_method_c;
            let growth = self.growth.for_peak.as_ref();
            let grows = growth.is_some_and(|loops| !loops.decay(row));
            let nan = (peak.is_nan(), m.is_some_and(f64::is_nan));
            let lack = self.options.flows && Shares::of(self, seen, f_hz).lack_factors();
            for (peak, heat, without) in [
                (nan.0, nan.1, WithoutValue::Fault),
                (grows && !nan.0, grows && !nan.1, WithoutValue::Nobody),
                (lack, lack, WithoutValue::Sources),
            ] {
                let columns = columns(currents.peak && peak, m.is_some() && heat);
                undefined
                    .extend(columns.map(|columns| self.growing(growth, bus, columns, without)));
            }
            if currents.method == PeakMethod::Radial && method_c_applies && below > NOTICEABLE {
                low.push(bus);
                by = f64::max(by, below);
            }
        }
        let mut out = Vec::new();
        if !low.is_empty() {
            out.push(Caveat::PeakBelowMethodC { buses: low, by });
        }
        out.extend(Caveat::joined(undefined));
        out
    }

    /// That the d.c. component of a fault at `bus` can grow, for the columns
    /// that go by it.
    fn growing(
        &self,
        loops: Option<&Loops>,
        bus: i64,
        columns: &'static [&'static str],
        without: WithoutValue,
    ) -> Caveat {
        let row = self.provenance.row_of_bus(bus);
        let elements = loops
            .zip(row)
            .map(|(loops, row)| loops.negative_around(row));
        Caveat::GrowingDcComponent {
            buses: vec![bus],
            elements: elements.unwrap_or_default(),
            columns,
            without,
        }
    }
}

/// What is assumed of the zero sequence: see
/// [`SequenceNetworks::shared_neutral`],
/// [`SequenceNetworks::without_core`] and
/// [`SequenceNetworks::neutral_only`].
pub(crate) fn of_the_zero_sequence(
    shared_neutral: &[ElementRef],
    without_core: &[ElementRef],
    neutral_only: &[ElementRef],
) -> Vec<Caveat> {
    [
        (
            shared_neutral,
            Caveat::SharedNeutralImpedance as fn(Vec<ElementRef>) -> Caveat,
        ),
        (without_core, Caveat::CoreLeftOut),
        (neutral_only, Caveat::MachineWithoutZeroSequence),
    ]
    .into_iter()
    .filter(|(elements, _)| !elements.is_empty())
    .map(|(elements, caveat)| caveat(elements.to_vec()))
    .collect()
}

impl SequenceNetworks {
    /// What whoever reads the currents of unbalanced faults at `buses` has
    /// to know: what holds for three-phase faults
    /// ([`ShortCircuit::caveats`]), and transformers in parallel whose
    /// neutrals share an impedance.
    pub fn caveats(&self, net: &Network, buses: &[i64]) -> Vec<Caveat> {
        let mut out = self.positive.caveats(net, buses);
        out.extend(of_the_zero_sequence(
            &self.shared_neutral,
            &self.without_core,
            &self.neutral_only,
        ));
        out
    }

    /// What whoever reads the currents of faults at `buses` has to know
    /// about the converters in them: where the positive-sequence voltage
    /// during the fault, with what they feed in, is not below what it was,
    /// `c Un / sqrt(3)`, and they are counted with their full current all the
    /// same. That is so where a large impedance limits the current of a
    /// fault to earth, or where converters are strong against the network.
    ///
    /// A fault to earth that draws no current is one of them only if the
    /// `voltages` are read as well.
    pub fn converter_caveats(
        &self,
        buses: &[i64],
        study: &UnbalancedStudy,
        voltages: bool,
    ) -> Vec<Caveat> {
        // a few percent are within what the method is good for
        const NOTICEABLE: f64 = 0.05;
        let problem = &self.positive.problem;
        let at_row: HashMap<_, _> = study
            .faults
            .iter()
            .map(|fault| (fault.row, fault))
            .collect();
        let (mut at, mut by) = (Vec::new(), 0.0);
        for &bus in buses {
            let Some(row) = self.positive.provenance.row_of_bus(bus) else {
                continue;
            };
            let Some(fault) = at_row.get(&row) else {
                continue;
            };
            let before = problem.voltage_factor[row];
            let share = study.sources.magnitudes[row] / before;
            let network = fault.z[0] - problem.fault_impedance[row];
            let during = (Complex64::new(before, 0.0) - network * fault.i[1]) * (1.0 + share);
            let read = voltages || fault.i[1] != Complex64::ZERO;
            if read && share > NOTICEABLE && during.norm() >= before {
                at.push(bus);
                by = f64::max(by, share);
            }
        }
        if at.is_empty() {
            return Vec::new();
        }
        vec![Caveat::ConvertersAtFullVoltage { buses: at, by }]
    }

    /// As [`ShortCircuit::peak_caveats`]: the factors of unbalanced faults
    /// are those of the three-phase fault at the same row.
    pub fn peak_caveats(&self, buses: &[i64], study: &UnbalancedStudy, f_hz: f64) -> Vec<Caveat> {
        let faults = study.faults.iter().map(Seen::from);
        self.positive.caveats_of_factors(buses, faults, f_hz)
    }

    /// As [`ShortCircuit::breaking_caveats`]: the d.c. component decays as
    /// that of the three-phase fault at the same row.
    pub fn breaking_caveats(
        &self,
        buses: &[i64],
        table: &ResultTable,
        study: &UnbalancedStudy,
        f_hz: f64,
    ) -> Vec<Caveat> {
        let faults = study.faults.iter().map(Seen::from);
        self.positive
            .caveats_of_breaking(buses, table, faults, false, f_hz)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use perunit_model::Kind;

    #[test]
    fn a_long_list_is_cut_and_the_rest_is_counted() {
        let rows = |n: i64| Caveat::NoStateFound((0..n).collect()).to_string();
        assert!(rows(1).starts_with("at bus 0 the"));
        assert!(rows(2).starts_with("at buses 0 and 1 the"));
        assert!(rows(3).starts_with("at buses 0, 1 and 2 the"));
        // one more than is shown is named rather than counted
        assert!(rows(6).starts_with("at buses 0, 1, 2, 3, 4 and 5 the"));
        assert!(rows(7).starts_with("at buses 0, 1, 2, 3, 4 and 2 more the"));
    }

    #[test]
    fn currents_have_four_digits_however_small_they_are() {
        let states = StatesOfFault {
            bus: 7,
            ikss_ka: 12.3456,
            others_ka: vec![0.0, 3e-17, 0.000_031_234, 0.9876, 12_345.6],
        };
        assert_eq!(
            states.to_string(),
            "bus 7 (12.35 kA or 0 or 0 or 0.00003123 or 0.9876 or 12346)"
        );
    }

    #[test]
    fn what_is_said_of_buses_in_two_networks_is_said_once() {
        let low = |buses: &[i64], by: f64| Caveat::PeakBelowMethodC {
            buses: buses.to_vec(),
            by,
        };
        let full = |buses: &[i64], by: f64| Caveat::ConvertersAtFullVoltage {
            buses: buses.to_vec(),
            by,
        };
        let impedance = ElementRef::new(Kind::Impedance, 0);
        let undefined = |buses: &[i64], columns| Caveat::GrowingDcComponent {
            buses: buses.to_vec(),
            elements: vec![impedance],
            columns,
            without: WithoutValue::Fault,
        };
        let left_out = || Caveat::SourcesLeftOut(vec![ElementRef::new(Kind::Storage, 0)]);
        let joined = Caveat::joined(vec![
            left_out(),
            low(&[4, 7], 0.02),
            undefined(&[3], &["ip_ka"]),
            full(&[0], 0.3),
            low(&[5], 0.04),
            undefined(&[1], &["ip_ka"]),
            undefined(&[2], &["ith_ka"]),
            full(&[6], 0.1),
        ]);
        assert_eq!(
            joined,
            [
                left_out(),
                low(&[4, 5, 7], 0.04),
                undefined(&[1, 3], &["ip_ka"]),
                full(&[0, 6], 0.3),
                undefined(&[2], &["ith_ka"]),
            ]
        );
    }

    #[test]
    fn a_solution_that_a_network_is_not_operated_at_comes_with_what_there_is_instead() {
        let told = |instead| {
            let buses = vec![4, 7];
            let text = Caveat::NotOperatedAt { buses, instead }.to_string();
            let (what, instead) = text.split_once(" collapses. ").unwrap();
            assert!(what.starts_with("at buses 4 and 7 the solution is not one that"));
            instead.to_owned()
        };
        let at = |degrees: f64| Complex64::from_polar(1.0, degrees.to_radians());
        let (here, there) = (at(-63.24), at(58.8));
        assert_eq!(
            told(Instead::Another { here, there }),
            "There is another one, which init=\"continuation\" finds, with 1.0000 p.u. at 58.8 \
             degrees at bus 4 instead of 1.0000 p.u. at -63.2 degrees"
        );
        // no more than what was reached
        let level = Some(0.857);
        assert_eq!(
            told(Instead::None { level }),
            "No other one was found: the injections there can rise together to 85 % of what they are"
        );
        let level = None;
        assert_eq!(told(Instead::None { level }), "No other one was found");
        assert_eq!(
            told(Instead::WithinLimits(LimitsKept::BySearch)),
            "No other one was found within the reactive limits"
        );
        assert_eq!(
            told(Instead::WithinLimits(LimitsKept::ForGood)),
            "enforce_q_lims=True looks for another one"
        );
    }

    #[test]
    fn elements_are_named_like_rows_of_pandapower() {
        let gen_0 = ElementRef::new(Kind::Gen, 0);
        let trafo = ElementRef::new(Kind::Trafo, 3);
        let text = Caveat::PowerStationUnits(vec![(gen_0, trafo)]).to_string();
        assert!(text.starts_with("gen[0] with trafo[3]: "), "{text}");
        let storage = ElementRef::new(Kind::Storage, 2);
        let text = Caveat::SourcesLeftOut(vec![storage]).to_string();
        assert!(text.contains("a fault: storage[2]. "), "{text}");
    }
}

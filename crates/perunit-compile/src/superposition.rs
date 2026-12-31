//! Faults from an operating point: the superposition method, with
//! converters whose current is limited (ADR-0011).
//!
//! IEC 60909-0 puts one equivalent voltage source at the fault, neglects
//! the load and takes a converter for a source of a current that does not
//! depend on the voltage. That is a method for rating equipment, and it has
//! nothing to calculate with in a network that converters alone supply.
//! Here the network is taken as a power flow found it. The fault changes
//! its voltages; what is linear answers with currents in proportion, and a
//! converter with what `net.converter` says of it.
//!
//! | Element | During the fault |
//! |---|---|
//! | lines, transformers, impedances, shunts | as in the power flow, tap changers at their position |
//! | loads, wards | the impedance that takes their power at the voltage before the fault |
//! | motors | highest currents: a voltage behind the locked-rotor impedance; lowest: like loads |
//! | external grids | a voltage behind `Z_Q = c Un^2 / S"k` |
//! | synchronous generators | a voltage behind `R_G + j X"d` |
//! | asynchronous generators | highest currents: a voltage behind their impedance; lowest: they stop feeding in |
//! | converters | what `net.converter` says, within the limit of their current |
//!
//! Every voltage behind an impedance is the one that gives the current
//! before the fault. No voltage factor drives the fault and no correction
//! factor changes an impedance: both stand in IEC 60909-0 for an operating
//! point that is not known. The factor `c` is still in the impedance of an
//! external grid, which is how the standard defines its short-circuit
//! power.
//!
//! In the negative sequence machines, external grids, loads and motors show
//! the impedance they have in the positive one, and a converter the
//! reactance `x2_pu` or none at all. For loads that is an assumption, and
//! at the lowest currents for motors too: a motor that runs shows the
//! negative sequence about its locked-rotor impedance, which is smaller
//! than the one of the power it takes. In the zero sequence nothing but the
//! network, earthed neutrals and `net.earthing` conducts: loads and
//! converters are connected between the lines.
//!
//! The matrices hold the vector groups. Angles are those of the power flow,
//! in the first phase of every bus.

use std::collections::{HashMap, HashSet};

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{
    AngleReference, Complex64, CscMatrix, FaultKind, LimitedFault, LimitedFaultProblem,
    LimitedSource, SourceLaw, SourceState, phases,
};

use crate::caveat::{
    StatesOfFault, of_the_zero_sequence, parts_with_a_source, sources_without_a_reference,
};
use crate::earthing::{EarthPath, Earthings, Place};
use crate::elements::Branch;
use crate::lookup::positions;
use crate::sequence::{
    Base, EarthShunt, UnbalancedFaults, WaysBack, ZeroPath, affected, check_vector_groups,
    sequence_matrix, zero_network,
};
use crate::sequence_results::{
    EARTHING_COLUMNS, SOURCE_COLUMNS, Sides, VOLTAGE_COLUMNS, at_the_fault, earthed_stars,
    end_columns, end_values, neutral_currents, one_end, three_ends, without_current, without_zero,
};
use crate::short_circuit::{
    Fault, StaticGenerator, asynchronous, feeder, larger, motor, not_negative, positive,
    static_generator, synchronous,
};
use crate::{Caveat, CompileError, Compiled, ResultTable, Results, earthing};

/// What faults from an operating point are asked for.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SuperpositionOptions {
    /// What the faults join.
    pub kind: FaultKind,
    /// Whether the highest currents are asked for, or the lowest: which
    /// data of the external grids are read, and whether motors and
    /// asynchronous generators feed the fault.
    pub maximum: bool,
    /// Tolerance of the voltage in low-voltage networks in percent, 6 or
    /// 10: it sets the factor `c` in the impedance of an external grid.
    pub lv_tolerance_percent: u8,
    /// Resistance of the fault itself in each faulted line in ohm.
    pub r_fault_ohm: f64,
    /// Reactance of the fault itself in each faulted line in ohm.
    pub x_fault_ohm: f64,
}

/// A source that is linear: a voltage behind an impedance.
#[derive(Debug, Clone, Copy)]
struct Machine {
    element: ElementRef,
    row: usize,
    /// Its admittance in the positive and in the negative sequence.
    y: [Complex64; 2],
    /// The current it feeds in before the fault.
    before: Complex64,
}

/// What a source of limited current stands for.
#[derive(Debug, Clone, Copy)]
struct Limited {
    element: ElementRef,
    /// The position in `net.converters`; `None` for an asynchronous
    /// generator that stops feeding in.
    converter: Option<usize>,
}

/// A network at an operating point, compiled for faults of one kind.
#[derive(Debug, Clone)]
pub struct Superposition<'a> {
    net: &'a Network,
    compiled: &'a Compiled,
    options: SuperpositionOptions,
    /// The numeric problem.
    pub problem: LimitedFaultProblem,
    /// The nominal voltage of the bus behind every row.
    vn_kv: Vec<f64>,
    machines: Vec<Machine>,
    /// For every source of the problem what it stands for.
    limited: Vec<Limited>,
    /// For every row the row that stands for the part of the network it is
    /// in. A fault changes nothing in the others.
    part: Vec<usize>,
    /// What returns the negative-sequence current at every row besides the
    /// machines and the converters.
    passive: Vec<NegativeWay>,
    /// The negative-sequence voltage of every row as a multiple of the one
    /// that stands for its part, if no current flows.
    negative_ratio: Vec<Complex64>,
    /// For every branch whether one flows in it nevertheless, around a loop
    /// that does not return any: [`WaysBack::only_around`].
    only_around: Vec<bool>,
    /// For every row whether there is such a loop in its part.
    with_loops: Vec<bool>,
    zero_path: Vec<ZeroPath>,
    zero_part: Vec<usize>,
    zero_ratio: Vec<Complex64>,
    /// The same as `only_around` for each of `zero_branches`, and as
    /// `with_loops` for the rows that nothing joins to earth.
    zero_only_around: Vec<bool>,
    zero_loops: Vec<bool>,
    zero_branches: Vec<Branch>,
    /// For every branch its position in `zero_branches`, if it is there.
    zero_of: Vec<Option<usize>>,
    earth: Vec<EarthShunt>,
    /// Three-winding transformers whose core is left out.
    without_core: Vec<ElementRef>,
    /// Transformers whose neutrals share an impedance.
    shared_neutral: Vec<ElementRef>,
    /// Earthings of generators without a zero-sequence reactance.
    neutral_only: Vec<ElementRef>,
    /// Loads that feed in.
    feeding_loads: Vec<ElementRef>,
}

/// What nothing determines.
const UNKNOWN: Complex64 = Complex64::new(f64::NAN, f64::NAN);

/// Whether a current circulates in the negative or in the zero sequence around
/// a loop that does not return any: [`WaysBack::only_around`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Circulates {
    /// There is no such loop, or something does return it.
    No,
    /// As much as goes with the voltage that the fault sets.
    Known,
    /// Nobody knows how much: a fault to earth without a way there does not
    /// set that voltage.
    Unknown,
}

/// What returns the negative-sequence current of a fault.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum NegativeWay {
    /// Nothing: the fault draws none.
    Nowhere,
    /// Transformers of unlike ratio, in which it circulates.
    Windings,
    /// Loads, capacitances and the cores of transformers.
    Loads,
    /// These, and transformers in which it circulates.
    LoadsAndWindings,
    /// A machine, an external grid or a converter with an impedance to it.
    Source,
}

/// The rows of `net.converters` that are in service, by the element they
/// are about.
fn converters_by_element(net: &Network) -> Result<HashMap<ElementRef, usize>, CompileError> {
    let t = &net.converters;
    let mut out = HashMap::new();
    for i in (0..t.len()).filter(|&i| t.in_service[i]) {
        let element = ElementRef::new(Kind::Converter, t.index[i]);
        let (kind, index) = match t.element_type[i].as_deref() {
            Some("sgen") => (Kind::Sgen, &net.sgens.index),
            Some("storage") => (Kind::Storage, &net.storages.index),
            Some("gen") => (Kind::Gen, &net.gens.index),
            Some("ext_grid") => (Kind::ExtGrid, &net.ext_grids.index),
            _ => {
                return Err(CompileError::BadValue {
                    element,
                    column: "element_type",
                    problem: "has to be \"sgen\", \"storage\", \"gen\" or \"ext_grid\"",
                });
            }
        };
        if !index.contains(&t.element[i]) {
            return Err(CompileError::BadValue {
                element,
                column: "element",
                problem: "names an element that does not exist",
            });
        }
        if out.insert(ElementRef::new(kind, t.element[i]), i).is_some() {
            return Err(CompileError::BadValue {
                element,
                column: "element",
                problem: "names an element that another row in service is about already",
            });
        }
    }
    Ok(out)
}

/// What a converter feeds in before the fault, and where.
struct Operating {
    /// The element that is the converter.
    element: ElementRef,
    /// Its rated power in MVA by its own table, NaN where that has none.
    sn_mva: f64,
    /// Whether the power flow has it hold voltage and angle.
    reference: bool,
    row: usize,
    /// The voltage before the fault.
    v: Complex64,
    /// The current it feeds in before the fault.
    i: Complex64,
}

/// The source of limited current that row `c` of `net.converters`
/// describes. The negative sequence is left out where `unbalanced` is
/// `false`.
fn converter(
    net: &Network,
    c: usize,
    at: &Operating,
    unbalanced: bool,
) -> Result<LimitedSource, CompileError> {
    let t = &net.converters;
    let element = ElementRef::new(Kind::Converter, t.index[c]);
    let bad = |column, problem| {
        Err(CompileError::BadValue {
            element,
            column,
            problem,
        })
    };
    let rated = if t.sn_mva[c].is_nan() {
        at.sn_mva
    } else {
        t.sn_mva[c]
    };
    // per unit of the network where the converter has 1 per unit
    let own = positive(rated, element, "sn_mva")? / net.sn_mva;
    let k = positive(t.k[c], element, "k")?;
    let limit = k * own;
    // rounding, or the tolerance of the power flow
    if at.i.norm() > limit * (1.0 + 1e-6) {
        return Err(CompileError::AboveCurrentLimit {
            converter: element,
            element: at.element,
            before: at.i.norm() / own,
            limit: k,
        });
    }
    let blocks_below = not_negative(t.vm_block_pu[c], element, "vm_block_pu")?;
    if blocks_below > at.v.norm() {
        return bad(
            "vm_block_pu",
            "is above the voltage before the fault, at which the converter feeds in",
        );
    }
    let y2 = if t.x2_pu[c].is_nan() || !unbalanced {
        Complex64::ZERO
    } else {
        Complex64::new(0.0, positive(t.x2_pu[c], element, "x2_pu")?).inv() * own
    };
    let law = match t.control[c].as_deref() {
        Some("grid_forming") => {
            let z = Complex64::new(
                not_negative(t.r1_pu[c], element, "r1_pu")?,
                positive(t.x1_pu[c], element, "x1_pu")?,
            );
            SourceLaw::VoltageBehindImpedance {
                y1: z.inv() * own,
                y2,
            }
        }
        Some("grid_following") => {
            if at.reference {
                return bad(
                    "control",
                    "is \"grid_following\", but the power flow has the element hold voltage and angle of the network, which only a grid-forming converter does",
                );
            }
            let gain = not_negative(t.k_factor[c], element, "k_factor")?;
            let below = if t.vm_support_pu[c].is_nan() {
                f64::INFINITY
            } else {
                not_negative(t.vm_support_pu[c], element, "vm_support_pu")?
            };
            let direction = at.v / at.v.norm();
            let current = at.i * direction.conj();
            SourceLaw::VoltageSupport {
                reactive_current: -current.im,
                gain: gain * own,
                // it changes nothing as long as nothing changes
                support_below: below.min(at.v.norm()),
                active_power: current.re * at.v.norm(),
                angle: match t.angle_reference[c].as_deref() {
                    None | Some("" | "prefault") => AngleReference::Before,
                    Some("terminal") => AngleReference::During,
                    Some(_) => {
                        return bad("angle_reference", "has to be \"prefault\" or \"terminal\"");
                    }
                },
                y2,
            }
        }
        _ => {
            return bad(
                "control",
                "has to be \"grid_forming\" or \"grid_following\"",
            );
        }
    };
    Ok(LimitedSource {
        row: at.row,
        before: at.i,
        limit,
        blocks_below,
        law,
    })
}

/// Compiles `net` at the operating point `voltages`, the solution of the
/// power flow `compiled` with the result tables `flows`, for faults at
/// `buses`.
///
/// # Errors
///
/// Data that are missing for a source in service, named: the
/// short-circuit data of an external grid or a machine, a row of
/// `net.converter` for a converter; a converter that carries more before
/// the fault than its limit allows; an extended ward or a DC line, which
/// are not modelled in a fault; for unbalanced faults what
/// [`compile_sequence_for`](crate::sequence::compile_sequence_for) reports
/// about vector groups and the zero sequence.
///
/// # Panics
///
/// Panics if `voltages` does not have one entry per row of the problem.
pub fn compile_superposition<'a>(
    net: &'a Network,
    compiled: &'a Compiled,
    voltages: &[Complex64],
    flows: &Results,
    buses: &[i64],
    options: &SuperpositionOptions,
) -> Result<Superposition<'a>, CompileError> {
    let n = compiled.problem.n_bus();
    assert_eq!(voltages.len(), n, "one voltage per row of the problem");
    let sn = net.sn_mva;
    let fault = Fault {
        maximum: options.maximum,
        lv_tolerance_percent: options.lv_tolerance_percent,
        correct_transformers_at_minimum: false,
    };
    let unbalanced = options.kind != FaultKind::ThreePhase;
    let provenance = &compiled.provenance;
    let nominal: HashMap<i64, f64> = net
        .buses
        .index
        .iter()
        .copied()
        .zip(net.buses.vn_kv.iter().copied())
        .collect();
    let vn_kv: Vec<f64> = provenance
        .bus_of_row
        .iter()
        .map(|bus| nominal[bus])
        .collect();
    let row_of = |bus: i64, in_service: bool| provenance.row_of_bus(bus).filter(|_| in_service);
    let refuse = |element, what| Err(CompileError::Unsupported { element, what });
    for i in 0..net.xwards.len() {
        if row_of(net.xwards.bus[i], net.xwards.in_service[i]).is_some() {
            return refuse(
                ElementRef::new(Kind::Xward, net.xwards.index[i]),
                "an extended ward in a fault from an operating point",
            );
        }
    }
    for i in 0..net.dclines.len() {
        let t = &net.dclines;
        if row_of(t.from_bus[i], t.in_service[i])
            .or(row_of(t.to_bus[i], t.in_service[i]))
            .is_some()
        {
            return refuse(
                ElementRef::new(Kind::Dcline, t.index[i]),
                "a DC line in a fault from an operating point",
            );
        }
    }

    let rows_of_converters = converters_by_element(net)?;
    let mut machines: Vec<Machine> = Vec::new();
    let mut sources: Vec<LimitedSource> = Vec::new();
    let mut limited: Vec<Limited> = Vec::new();
    let mut loads: Vec<(usize, Complex64)> = Vec::new();
    let mut feeding_loads = Vec::new();
    // the current that belongs to a power in MVA
    let current = |s: Complex64, row: usize| (s / (voltages[row] * sn)).conj();
    let mut place = |c: usize, at: Operating| {
        sources.push(converter(net, c, &at, unbalanced)?);
        limited.push(Limited {
            element: at.element,
            converter: Some(c),
        });
        Ok::<_, CompileError>(())
    };

    let mut feeders = vec![None; net.ext_grids.len()];
    let fed_in = powers(&flows.ext_grids);
    for i in 0..net.ext_grids.len() {
        let t = &net.ext_grids;
        let element = ElementRef::new(Kind::ExtGrid, t.index[i]);
        let Some(row) = row_of(t.bus[i], t.in_service[i]) else {
            continue;
        };
        let before = current(fed_in(i), row);
        if let Some(&c) = rows_of_converters.get(&element) {
            place(
                c,
                Operating {
                    element,
                    sn_mva: f64::NAN,
                    reference: true,
                    row,
                    v: voltages[row],
                    i: before,
                },
            )?;
            continue;
        }
        let z = feeder(net, i, vn_kv[row], &fault)?;
        feeders[i] = Some((row, z));
        machines.push(Machine {
            element,
            row,
            y: [z.inv(); 2],
            before,
        });
    }

    let mut generators = vec![None; net.gens.len()];
    let fed_in = powers(&flows.gens);
    for i in 0..net.gens.len() {
        let t = &net.gens;
        let element = ElementRef::new(Kind::Gen, t.index[i]);
        let Some(row) = row_of(t.bus[i], t.in_service[i]) else {
            continue;
        };
        // its neutral may be earthed whatever it is
        generators[i] = Some((row, 1.0));
        let before = current(fed_in(i), row);
        if let Some(&c) = rows_of_converters.get(&element) {
            place(
                c,
                Operating {
                    element,
                    sn_mva: t.sn_mva[i],
                    reference: t.slack[i],
                    row,
                    v: voltages[row],
                    i: before,
                },
            )?;
            continue;
        }
        let z = synchronous(net, i)?.z_ohm * (sn / (vn_kv[row] * vn_kv[row]));
        machines.push(Machine {
            element,
            row,
            y: [z.inv(); 2],
            before,
        });
    }

    let fed_in = powers(&flows.storages);
    for i in 0..net.storages.len() {
        let t = &net.storages;
        let element = ElementRef::new(Kind::Storage, t.index[i]);
        let Some(row) = row_of(t.bus[i], t.in_service[i]) else {
            continue;
        };
        let Some(&c) = rows_of_converters.get(&element) else {
            return Err(CompileError::NoConverterRow { element });
        };
        // a storage counts what it takes
        place(
            c,
            Operating {
                element,
                sn_mva: t.sn_mva[i],
                reference: false,
                row,
                v: voltages[row],
                i: current(-fed_in(i), row),
            },
        )?;
    }

    let fed_in = powers(&flows.sgens);
    let mut stopped: Vec<(LimitedSource, Limited)> = Vec::new();
    for i in 0..net.sgens.len() {
        let t = &net.sgens;
        let element = ElementRef::new(Kind::Sgen, t.index[i]);
        let Some(row) = row_of(t.bus[i], t.in_service[i]) else {
            continue;
        };
        let what = static_generator(net, i)?;
        let before = current(fed_in(i), row);
        let of_converter = rows_of_converters.get(&element);
        match (what, of_converter) {
            (StaticGenerator::Converter, Some(&c)) => place(
                c,
                Operating {
                    element,
                    sn_mva: t.sn_mva[i],
                    reference: false,
                    row,
                    v: voltages[row],
                    i: before,
                },
            )?,
            (StaticGenerator::Converter, None) => {
                return Err(CompileError::NoConverterRow { element });
            }
            (_, Some(&c)) => {
                return Err(CompileError::BadValue {
                    element: ElementRef::new(Kind::Converter, net.converters.index[c]),
                    column: "element",
                    problem: "names an asynchronous machine by its generator_type",
                });
            }
            (_, None) if options.maximum => {
                let z = asynchronous(net, i, vn_kv[row])?;
                machines.push(Machine {
                    element,
                    row,
                    y: [z.inv(); 2],
                    before,
                });
            }
            // it runs down: like motors, it does not count for the lowest
            // currents
            (_, None) => stopped.push((
                LimitedSource {
                    row,
                    before,
                    limit: 0.0,
                    blocks_below: 0.0,
                    law: SourceLaw::VoltageSupport {
                        reactive_current: 0.0,
                        gain: 0.0,
                        support_below: 0.0,
                        active_power: 0.0,
                        angle: AngleReference::Before,
                        y2: Complex64::ZERO,
                    },
                },
                Limited {
                    element,
                    converter: None,
                },
            )),
        }
    }
    for (source, stands_for) in stopped {
        sources.push(source);
        limited.push(stands_for);
    }

    // What takes power becomes an impedance.
    let mut take = |element: ElementRef, row: usize, s: Complex64| {
        let y = s.conj() / (sn * voltages[row].norm_sqr());
        if y != Complex64::ZERO {
            loads.push((row, y));
        }
        if y.re < 0.0 {
            feeding_loads.push(element);
        }
    };
    let taken = powers(&flows.motors);
    for i in 0..net.motors.len() {
        let t = &net.motors;
        let element = ElementRef::new(Kind::Motor, t.index[i]);
        let Some(row) = row_of(t.bus[i], t.in_service[i]) else {
            continue;
        };
        if options.maximum {
            let z = motor(net, i, vn_kv[row])?;
            machines.push(Machine {
                element,
                row,
                y: [z.inv(); 2],
                before: current(-taken(i), row),
            });
        } else {
            take(element, row, taken(i));
        }
    }
    for (kind, index, buses, in_service, table) in [
        (
            Kind::Load,
            &net.loads.index,
            &net.loads.bus,
            &net.loads.in_service,
            &flows.loads,
        ),
        (
            Kind::Ward,
            &net.wards.index,
            &net.wards.bus,
            &net.wards.in_service,
            &flows.wards,
        ),
        (
            Kind::Shunt,
            &net.shunts.index,
            &net.shunts.bus,
            &net.shunts.in_service,
            &flows.shunts,
        ),
    ] {
        let taken = powers(table);
        for i in 0..index.len() {
            if let Some(row) = row_of(buses[i], in_service[i]) {
                take(ElementRef::new(kind, index[i]), row, taken(i));
            }
        }
    }

    for machine in &machines {
        if !machine
            .y
            .iter()
            .all(|y| y.is_finite() && *y != Complex64::ZERO)
        {
            return Err(CompileError::BadValue {
                element: machine.element,
                column: "bus",
                problem: "has a source whose short-circuit data give no usable impedance: check its rated values",
            });
        }
    }

    // The matrices.
    let mut triplets: Vec<_> = (0..n).map(|row| (row, row, Complex64::ZERO)).collect();
    for branch in &compiled.branches {
        let (f, t) = (branch.from, branch.to);
        let [ff, ft, tf, tt] = branch.y;
        triplets.extend([(f, f, ff), (f, t, ft), (t, f, tf), (t, t, tt)]);
    }
    triplets.extend(loads.iter().map(|&(row, y)| (row, row, y)));
    triplets.extend(machines.iter().map(|m| (m.row, m.row, m.y[0])));
    let y1 = CscMatrix::from_triplets(n, n, &triplets);

    let negative_branches: Vec<Branch> = compiled
        .branches
        .iter()
        .map(Branch::negative_sequence)
        .collect();
    let ways = WaysBack::through(n, &negative_branches);
    let with_loads = with_one(&ways.part, loads.iter().copied());
    let passive: Vec<NegativeWay> = (0..n)
        .map(|row| {
            let through = ways.path[row] != ZeroPath::Open || with_loads.contains(&ways.part[row]);
            match (through, ways.around_a_loop[row]) {
                (true, true) => NegativeWay::LoadsAndWindings,
                (true, false) => NegativeWay::Loads,
                (false, true) => NegativeWay::Windings,
                (false, false) => NegativeWay::Nowhere,
            }
        })
        .collect();
    let negative_sequence = if unbalanced {
        let of_machines = || machines.iter().map(|m| (m.row, m.y[1]));
        let of_sources = sources.iter().map(|s| (s.row, in_the_negative_sequence(s)));
        let with_sources = with_one(&ways.part, of_machines().chain(of_sources));
        sequence_matrix(
            (0..n).map(|row| {
                passive[row] != NegativeWay::Nowhere || with_sources.contains(&ways.part[row])
            }),
            &ways.with_loops,
            &negative_branches,
            of_machines().chain(loads.iter().copied()),
        )
    } else {
        sequence_matrix(vec![false; n], &vec![false; n], &[], [])
    };

    let trafo3w_parts: Vec<_> = compiled
        .trafo3w_parts
        .iter()
        .map(|parts| parts.map(|(positions, _)| positions))
        .collect();
    let base = Base {
        provenance,
        branches: &compiled.branches,
        trafo3w_parts: &trafo3w_parts,
        vn_kv: &vn_kv,
        feeders: &feeders,
        generators: &generators,
        trafo_factors: &vec![1.0; net.trafos.len()],
        hanging: &compiled.hanging,
        maximum: options.maximum,
        by_the_standard: None,
    };
    if unbalanced {
        check_vector_groups(net, &base, &affected(&ways.part, provenance, buses))?;
    }
    let faults = UnbalancedFaults {
        buses,
        with_earth: !without_zero(options.kind),
    };
    let zero = zero_network(net, &base, faults)?;

    let fault_z = Complex64::new(options.r_fault_ohm, options.x_fault_ohm);
    let with_a_machine = with_one(&ways.part, machines.iter().map(|m| (m.row, m.y[0])));
    let held = |row: usize| with_a_machine.contains(&ways.part[row]);
    let problem = LimitedFaultProblem {
        base_mva: sn,
        y1,
        negative: negative_sequence,
        zero: zero.matrix,
        before: voltages.to_vec(),
        shift: vec![0.0; n],
        fault_impedance: vn_kv.iter().map(|&vn| fault_z * sn / (vn * vn)).collect(),
        sources,
        held: (0..n).map(held).collect(),
    };
    Ok(Superposition {
        net,
        compiled,
        options: *options,
        problem,
        vn_kv,
        machines,
        limited,
        part: ways.part,
        passive,
        negative_ratio: ways.ratio,
        only_around: ways.only_around,
        with_loops: ways.with_loops,
        zero_path: zero.path,
        zero_part: zero.part,
        zero_ratio: zero.ratio,
        zero_only_around: zero.only_around,
        zero_loops: zero.loops,
        zero_branches: zero.branches,
        zero_of: zero.of,
        earth: zero.earth,
        without_core: zero.without_core,
        shared_neutral: zero.shared_neutral,
        neutral_only: zero.neutral_only,
        feeding_loads,
    })
}

/// The parts of the network in which one of the admittances is that are not
/// zero.
fn with_one(
    part: &[usize],
    admittances: impl Iterator<Item = (usize, Complex64)>,
) -> HashSet<usize> {
    let there = admittances.filter(|&(_, y)| y != Complex64::ZERO);
    there.map(|(row, _)| part[row]).collect()
}

/// The admittance that a source shows to the negative sequence, zero for
/// none.
fn in_the_negative_sequence(source: &LimitedSource) -> Complex64 {
    match source.law {
        SourceLaw::VoltageBehindImpedance { y2, .. } | SourceLaw::VoltageSupport { y2, .. } => y2,
    }
}

/// The powers in a table of the power flow by position, in MVA.
fn powers(table: &ResultTable) -> impl Fn(usize) -> Complex64 + '_ {
    let column = |name| table.column(name).expect("a table of powers");
    let (p, q) = (column("p_mw"), column("q_mvar"));
    move |i| Complex64::new(p[i], q[i])
}

/// What a converter does besides feeding in a current.
const CONVERTER_COLUMNS: [&str; 10] = [
    "i_pu",
    "k",
    "limited",
    "blocked",
    "vm_1_pu",
    "va_1_degree",
    "vm_2_pu",
    "va_2_degree",
    "p_mw",
    "q_mvar",
];

impl Superposition<'_> {
    /// The rows to fault for results at `buses`, each once, ascending.
    /// Buses without a row (out of service, not supplied) have none.
    pub fn rows_of(&self, buses: &[i64]) -> Vec<usize> {
        self.compiled.provenance.rows_of(buses)
    }

    /// The name of a row in a message.
    pub fn name_of_row(&self, row: usize) -> String {
        self.compiled.name_of_row(row)
    }

    fn base_ka(&self, row: usize) -> f64 {
        self.net.sn_mva / (3.0_f64.sqrt() * self.vn_kv[row])
    }

    /// `res_bus_fault` for faults at `buses`: `ikss_ka`, the current of the
    /// faulted line, of two faulted lines the larger; the currents of the
    /// three lines `ikss_a_ka`, `ikss_b_ka`, `ikss_c_ka` and the one into
    /// earth `ikss_e_ka`; for faults with earth `zero_path`, how
    /// zero-sequence current returns (0 not at all, 1 through capacitances
    /// only, 2 through an earthed neutral); how many converters
    /// are held by their limit and how many have stopped, `limited` and
    /// `blocked`; and whether a solution was found, `converged`. Where none
    /// was, the currents are NaN.
    ///
    /// A bus whose row `at_row` does not know, or that has none, holds NaN.
    pub fn bus_results<'f>(
        &self,
        buses: &[i64],
        at_row: &dyn Fn(usize) -> Option<&'f LimitedFault>,
    ) -> ResultTable {
        let kind = self.options.kind;
        let mut columns = vec![
            "ikss_ka",
            "ikss_a_ka",
            "ikss_b_ka",
            "ikss_c_ka",
            "ikss_e_ka",
        ];
        if !without_zero(kind) {
            columns.push("zero_path");
        }
        columns.extend(["limited", "blocked", "converged"]);
        let mut table = ResultTable::with_columns("res_bus_fault", buses, &columns);
        for (k, &bus) in buses.iter().enumerate() {
            let Some(fault) = self.compiled.provenance.row_of_bus(bus).and_then(at_row) else {
                continue;
            };
            let base = self.base_ka(fault.row);
            let mut values = if fault.converged {
                let mut i = if self.can_draw(fault) {
                    fault.i
                } else {
                    [Complex64::ZERO; 3]
                };
                if !self.returned(fault)[0] {
                    i[0] = Complex64::ZERO;
                }
                let lines = phases(i).map(|i| i.norm() * base);
                let earth = 3.0 * i[0].norm() * base;
                vec![kind.largest(lines), lines[0], lines[1], lines[2], earth]
            } else {
                vec![f64::NAN; 5]
            };
            if !without_zero(kind) {
                values.push(match self.zero_path[fault.row] {
                    ZeroPath::Open => 0.0,
                    ZeroPath::Capacitive => 1.0,
                    ZeroPath::Earthed => 2.0,
                });
            }
            let count = |which: fn(&SourceState) -> bool| {
                if !fault.converged {
                    return f64::NAN;
                }
                let converters = fault.sources.iter().zip(&self.limited);
                converters
                    .filter(|(state, of)| of.converter.is_some() && which(state))
                    .count() as f64
            };
            values.extend([
                count(|state| state.limited),
                count(|state| state.blocked),
                f64::from(u8::from(fault.converged)),
            ]);
            table.set(k, &values);
        }
        table
    }

    /// What flows everywhere during one fault, the currents that flowed
    /// before it included; `None` for a bus without a voltage: every table
    /// holds NaN.
    ///
    /// `res_line_fault`, `res_trafo_fault`, `res_trafo3w_fault`,
    /// `res_earthing_fault` and
    /// `res_bus_v_fault` have the columns of the tables of an unbalanced
    /// short circuit by IEC 60909
    /// ([`SequenceNetworks::branch_results`](crate::sequence::SequenceNetworks::branch_results)),
    /// without a peak and a thermal equivalent current. The angles are
    /// those of the power flow. Where the zero-sequence or negative-sequence
    /// current has no way back the fault sets the voltage of that sequence.
    /// A line-to-earth fault without a way for either sets the sum of the two
    /// only: they and the voltages of the lines are NaN.
    ///
    /// `res_ext_grid_fault`, `res_gen_fault`, `res_sgen_fault`,
    /// `res_storage_fault` and `res_motor_fault` hold what every source
    /// feeds into the network: the largest current of a line `ikss_ka`,
    /// then magnitudes and angles of the three lines, of three times the
    /// zero-sequence current and of the two other sequences.
    ///
    /// `res_converter_fault` holds for every row of `net.converter` that
    /// takes part its largest line current as a multiple of its rated
    /// current `i_pu` and the limit `k` of that, whether it is at the limit
    /// (`limited`) or has stopped (`blocked`), the positive- and
    /// negative-sequence voltage at its bus, and the power of the
    /// positive sequence it feeds in.
    pub fn flows(&self, fault: Option<&LimitedFault>) -> Vec<ResultTable> {
        let net = self.net;
        let mut lines = ResultTable::with_columns(
            "res_line_fault",
            &net.lines.index,
            &end_columns(Sides::Line),
        );
        let mut trafos = ResultTable::with_columns(
            "res_trafo_fault",
            &net.trafos.index,
            &end_columns(Sides::Trafo),
        );
        let mut trafo3ws = ResultTable::with_columns(
            "res_trafo3w_fault",
            &net.trafo3ws.index,
            &end_columns(Sides::Trafo3w),
        );
        let mut earthings = ResultTable::with_columns(
            "res_earthing_fault",
            &net.earthings.index,
            &EARTHING_COLUMNS,
        );
        let mut voltages =
            ResultTable::with_columns("res_bus_v_fault", &net.buses.index, &VOLTAGE_COLUMNS);
        let mut converters = ResultTable::with_columns(
            "res_converter_fault",
            &net.converters.index,
            &CONVERTER_COLUMNS,
        );
        let mut sources: Vec<(Kind, ResultTable)> = [
            (Kind::ExtGrid, "res_ext_grid_fault", &net.ext_grids.index),
            (Kind::Gen, "res_gen_fault", &net.gens.index),
            (Kind::Sgen, "res_sgen_fault", &net.sgens.index),
            (Kind::Storage, "res_storage_fault", &net.storages.index),
            (Kind::Motor, "res_motor_fault", &net.motors.index),
        ]
        .into_iter()
        .map(|(kind, name, index)| {
            (
                kind,
                ResultTable::with_columns(name, index, &SOURCE_COLUMNS),
            )
        })
        .collect();
        if let Some(fault) = fault.filter(|fault| fault.converged) {
            // the superposition could be made of it
            let table = earthing::read(net).unwrap_or_default();
            without_current(net, &table, &|place| self.live(place), &mut earthings);
            self.branches(
                fault,
                &table,
                &mut lines,
                &mut trafos,
                &mut trafo3ws,
                &mut earthings,
            );
            self.earthings(fault, &table, &mut earthings);
            let v = self.sequence_voltages(fault);
            self.voltages(&v, &mut voltages);
            let paths = table.paths;
            for (kind, table) in &mut sources {
                self.sources(fault, *kind, &paths, table);
            }
            self.converters(fault, &v, &mut converters);
        }
        let mut out = vec![lines, trafos, trafo3ws, earthings, voltages];
        out.extend(sources.into_iter().map(|(_, table)| table));
        out.push(converters);
        out
    }

    /// Whether what a row of `net.earthing` is connected to takes part.
    fn live(&self, place: Place) -> bool {
        match place {
            Place::Bus(bus) => self.compiled.provenance.row_of_bus(bus).is_some(),
            Place::Generator(label) => {
                let element = ElementRef::new(Kind::Gen, label);
                self.machines.iter().any(|m| m.element == element)
            }
            Place::Trafo3w(label, side) => {
                let mut labels = self.net.trafo3ws.index.iter();
                let position = labels.position(|&other| other == label);
                position
                    .and_then(|i| self.compiled.trafo3w_parts[i].as_ref())
                    .is_some_and(|(parts, _)| parts[side].is_some())
            }
        }
    }

    fn branches(
        &self,
        fault: &LimitedFault,
        table: &Earthings,
        lines: &mut ResultTable,
        trafos: &mut ResultTable,
        trafo3ws: &mut ResultTable,
        earthings: &mut ResultTable,
    ) {
        let [v0, v1, v2] = &fault.v;
        let stars = earthed_stars(&self.earth);
        let [zero_circulates, negative_circulates] = self.circulates(fault);
        let is_unknown = |k: usize, branch: &Branch| {
            negative_circulates == Circulates::Unknown
                && self.only_around[k]
                && self.part[branch.from] == self.part[fault.row]
        };
        let is_unknown_in_zero = |zero: usize, branch: &Branch| {
            zero_circulates == Circulates::Unknown
                && self.zero_only_around[zero]
                && self.zero_part[branch.from] == self.zero_part[fault.row]
        };
        // the columns of the branch at position `k`
        let two_ends = |k: usize| {
            let branch = &self.compiled.branches[k];
            let through = |y: &[Complex64; 4], v: &[Complex64]| {
                let (f, t) = (v[branch.from], v[branch.to]);
                [y[0] * f + y[1] * t, y[2] * f + y[3] * t]
            };
            let i1 = through(&branch.y, v1);
            let i2 = if is_unknown(k, branch) {
                [UNKNOWN; 2]
            } else {
                through(&branch.negative_sequence().y, v2)
            };
            let i0 = match self.zero_of[k] {
                Some(zero) if is_unknown_in_zero(zero, branch) => [UNKNOWN; 2],
                Some(zero) => through(&self.zero_branches[zero].y, v0),
                None if branch.element.kind == Kind::Trafo => {
                    let stars = stars.get(&branch.element.index).copied();
                    stars
                        .unwrap_or_default()
                        .map(|star| star.map_or(Complex64::ZERO, |shunt| shunt.y * v0[shunt.row]))
                }
                None => [Complex64::ZERO; 2],
            };
            let mut values = vec![0.0];
            for (side, row) in [branch.from, branch.to].into_iter().enumerate() {
                let (end, largest) = end_values([i0[side], i1[side], i2[side]], self.base_ka(row));
                values[0] = larger(values[0], largest);
                values.extend(end);
            }
            values
        };
        let line_of = positions(&self.net.lines.index);
        let trafo_of = positions(&self.net.trafos.index);
        for (k, branch) in self.compiled.branches.iter().enumerate() {
            match branch.element.kind {
                Kind::Line => lines.set(line_of[&branch.element.index], &two_ends(k)),
                Kind::Trafo => trafos.set(trafo_of[&branch.element.index], &two_ends(k)),
                _ => {}
            }
        }
        for hanging in &self.compiled.hanging {
            let i = hanging.position;
            if let Some(stars) = stars.get(&self.net.trafos.index[i]) {
                trafos.set(i, &one_end(stars, v0, &|row| self.base_ka(row)));
            }
        }
        for (i, parts) in self.compiled.trafo3w_parts.iter().enumerate() {
            if let Some((parts, _)) = parts {
                trafo3ws.set(i, &three_ends(parts, &two_ends));
            }
        }
        let parts: Vec<_> = self
            .compiled
            .trafo3w_parts
            .iter()
            .map(|parts| parts.as_ref().map(|(parts, _)| *parts))
            .collect();
        neutral_currents(self.net, &table.neutrals, &parts, &two_ends, earthings);
    }

    /// What flows into earth through each row of `net.earthing`.
    fn earthings(&self, fault: &LimitedFault, read: &Earthings, table: &mut ResultTable) {
        let position = positions(&self.net.earthings.index);
        for shunt in &self.earth {
            if shunt.element.kind != Kind::Earthing {
                continue;
            }
            let into_earth = small(shunt.y * fault.v[0][shunt.row]) * 3.0;
            let current = into_earth.norm() * self.base_ka(shunt.row);
            let zn = (read.paths.iter())
                .find(|path| path.element == shunt.element)
                .map_or(f64::NAN, |path| path.zn_ohm.norm());
            table.set(
                position[&shunt.element.index],
                &[current, into_earth.arg().to_degrees(), current * zn],
            );
        }
    }

    /// Whether the voltages of the zero and of the negative sequence make a
    /// current circulate that does not return any.
    fn circulates(&self, fault: &LimitedFault) -> [Circulates; 2] {
        if fault.kind == FaultKind::ThreePhase {
            return [Circulates::No; 2];
        }
        let returned = self.returned(fault);
        let with_loops = [&self.zero_loops, &self.with_loops].map(|with| with[fault.row]);
        // of two voltages that nothing holds it sets the sum only
        let only_the_sum = fault.kind == FaultKind::LineToEarth && returned == [false; 2];
        std::array::from_fn(|s| match with_loops[s] && !returned[s] {
            false => Circulates::No,
            true if only_the_sum => Circulates::Unknown,
            true => Circulates::Known,
        })
    }

    /// The voltages during a fault at every row, in the zero, the positive
    /// and the negative sequence. Where the current of a sequence has no way
    /// back the fault alone determines its voltage ([`at_the_fault`]), at its
    /// place and, by the ratios on the way, wherever it is joined to. NaN
    /// where not even the fault does.
    fn sequence_voltages(&self, fault: &LimitedFault) -> [Vec<Complex64>; 3] {
        let at = fault.row;
        let mut v = fault.v.clone();
        let without = [
            without_zero(fault.kind),
            fault.kind == FaultKind::ThreePhase,
        ];
        let (returned, circulates) = (self.returned(fault), self.circulates(fault));
        let [zero, negative] = std::array::from_fn(|s| {
            without[s] || returned[s] || circulates[s] == Circulates::Known
        });
        if zero && negative {
            return v;
        }
        let known = [(0, zero), (2, negative)].map(|(s, known)| known.then_some(v[s][at]));
        let raised = self.problem.fault_impedance[at] * fault.i[1];
        let [v0, v2] = at_the_fault(fault.kind, known, v[1][at], raised);
        if !zero {
            for (row, v) in v[0].iter_mut().enumerate() {
                if self.zero_part[row] == self.zero_part[at] {
                    *v = v0.unwrap_or(UNKNOWN) * (self.zero_ratio[row] / self.zero_ratio[at]);
                }
            }
        }
        if !negative {
            for (row, v) in v[2].iter_mut().enumerate() {
                if self.part[row] == self.part[at] {
                    *v = v2.unwrap_or(UNKNOWN)
                        * (self.negative_ratio[row] / self.negative_ratio[at]);
                }
            }
        }
        v
    }

    fn voltages(&self, v: &[Vec<Complex64>; 3], table: &mut ResultTable) {
        for (k, &bus) in self.net.buses.index.iter().enumerate() {
            let Some(row) = self.compiled.provenance.row_of_bus(bus) else {
                continue;
            };
            let [v0, v1, v2] = std::array::from_fn(|s| small(v[s][row]));
            let [a, b, c] = phases([v0, v1, v2]).map(small);
            let values = [a, b, c, v0, v1, v2].map(|z| [z.norm(), z.arg().to_degrees()]);
            table.set(k, values.as_flattened());
        }
    }

    /// What the elements of one kind feed in.
    fn sources(
        &self,
        fault: &LimitedFault,
        kind: Kind,
        paths: &[EarthPath],
        table: &mut ResultTable,
    ) {
        let position = positions(&table.index);
        // the zero-sequence current an element feeds in: through its own
        // neutral
        let zero = |element: ElementRef| -> Complex64 {
            let through = paths
                .iter()
                .find(|path| path.generator == Some(element))
                .map_or(element, |path| path.element);
            self.earth
                .iter()
                .filter(|shunt| shunt.element == through)
                .map(|shunt| -shunt.y * fault.v[0][shunt.row])
                .sum()
        };
        let mut set = |element: ElementRef, row: usize, i1: Complex64, i2: Complex64| {
            let (end, largest) = end_values([zero(element), i1, i2], self.base_ka(row));
            let mut values = vec![largest];
            values.extend(end);
            table.set(position[&element.index], &values);
        };
        for machine in self.machines.iter().filter(|m| m.element.kind == kind) {
            let row = machine.row;
            let change = self.problem.before[row] - fault.v[1][row];
            set(
                machine.element,
                row,
                machine.before + machine.y[0] * change,
                -machine.y[1] * fault.v[2][row],
            );
        }
        let limited = self.limited.iter().zip(&fault.sources);
        for ((of, state), source) in limited.zip(&self.problem.sources) {
            if of.element.kind == kind {
                set(of.element, source.row, state.i[0], state.i[1]);
            }
        }
    }

    fn converters(&self, fault: &LimitedFault, v: &[Vec<Complex64>; 3], table: &mut ResultTable) {
        let limited = self.limited.iter().zip(&fault.sources);
        for ((of, state), source) in limited.zip(&self.problem.sources) {
            let Some(c) = of.converter else { continue };
            let k = self.net.converters.k[c];
            let (v1, v2) = (small(state.v[0]), small(v[2][source.row]));
            let s = v1 * state.i[0].conj() * self.net.sn_mva;
            table.set(
                c,
                &[
                    state.largest * k / source.limit,
                    k,
                    f64::from(u8::from(state.limited)),
                    f64::from(u8::from(state.blocked)),
                    v1.norm(),
                    v1.arg().to_degrees(),
                    v2.norm(),
                    v2.arg().to_degrees(),
                    s.re,
                    s.im,
                ],
            );
        }
    }

    /// What whoever reads the results of the faults at `buses` has to know.
    pub fn caveats<'f>(
        &self,
        buses: &[i64],
        at_row: &dyn Fn(usize) -> Option<&'f LimitedFault>,
    ) -> Vec<Caveat> {
        let row_of = |bus: i64| self.compiled.provenance.row_of_bus(bus);
        let which = |wanted: &dyn Fn(i64) -> bool| -> Vec<i64> {
            buses.iter().copied().filter(|&bus| wanted(bus)).collect()
        };
        let without_a_reference = parts_with_a_source(
            &self.compiled.unsupplied,
            buses,
            sources_without_a_reference(self.net),
        );
        let mut out: Vec<Caveat> = without_a_reference
            .into_iter()
            .map(|(buses, sources)| Caveat::WithoutReference { buses, sources })
            .collect();
        let mut add = |buses: Vec<i64>, caveat: fn(Vec<i64>) -> Caveat| {
            if !buses.is_empty() {
                out.push(caveat(buses));
            }
        };
        add(
            which(&|bus| {
                row_of(bus)
                    .and_then(at_row)
                    .is_some_and(|fault| !fault.converged)
            }),
            Caveat::NoStateFound,
        );
        let left_with = |wrong: &dyn Fn(usize, Option<&LimitedFault>) -> bool| {
            which(&|bus| row_of(bus).is_some_and(|row| wrong(row, at_row(row))))
        };
        if self.options.kind != FaultKind::ThreePhase {
            // a line-to-earth fault without a way to earth draws no current
            let to_earth = self.options.kind == FaultKind::LineToEarth;
            let draws = |row: usize| !to_earth || self.zero_path[row] != ZeroPath::Open;
            let concerned = |draws_one: bool, way: NegativeWay| {
                left_with(&|row, fault| {
                    draws(row) == draws_one
                        && self.negative_way(row, fault) == way
                        && self.is_fed(row, fault)
                })
            };
            add(
                concerned(true, NegativeWay::Loads),
                Caveat::NegativeSequenceThroughLoads,
            );
            add(
                concerned(true, NegativeWay::LoadsAndWindings),
                Caveat::NegativeSequenceThroughLoadsAndWindings,
            );
            add(
                concerned(true, NegativeWay::Windings),
                Caveat::NegativeSequenceThroughWindings,
            );
            add(
                concerned(true, NegativeWay::Nowhere),
                Caveat::NoNegativeSequence,
            );
            add(
                concerned(false, NegativeWay::Nowhere),
                Caveat::NothingButTheFault,
            );
        }
        add(
            left_with(&|row, fault| fault.is_some_and(|fault| self.only_followers(row, fault))),
            Caveat::NothingHoldsTheVoltage,
        );
        let solved = buses.iter().filter_map(|&bus| {
            let fault = row_of(bus).and_then(at_row)?;
            fault.converged.then_some((bus, fault))
        });
        out.extend(self.of_the_converters(solved));
        if !self.feeding_loads.is_empty() {
            out.push(Caveat::LoadsThatFeedIn(self.feeding_loads.clone()));
        }
        out.extend(of_the_zero_sequence(
            &self.shared_neutral,
            &self.without_core,
            &self.neutral_only,
        ));
        out
    }
}

impl Superposition<'_> {
    /// The sources of limited current that run in the part of the network
    /// that a row is in, during a fault if there is one. A machine that counts
    /// for nothing in the lowest currents is none.
    fn running<'f>(
        &'f self,
        row: usize,
        fault: Option<&'f LimitedFault>,
    ) -> impl Iterator<Item = &'f LimitedSource> {
        let fault = fault.filter(|fault| fault.converged);
        let runs = move |k: usize| fault.is_none_or(|fault| !fault.sources[k].blocked);
        let sources = self.problem.sources.iter().enumerate();
        sources
            .filter(move |&(k, source)| {
                self.part[source.row] == self.part[row] && source.limit > 0.0 && runs(k)
            })
            .map(|(_, source)| source)
    }

    /// Whether anything still feeds the part of the network a row is in.
    fn is_fed(&self, row: usize, fault: Option<&LimitedFault>) -> bool {
        self.problem.held[row] || self.running(row, fault).next().is_some()
    }

    /// Whether something returns the zero-sequence and the negative-sequence
    /// current of a fault, if it has any.
    fn returned(&self, fault: &LimitedFault) -> [bool; 2] {
        let zero = self.zero_path[fault.row] != ZeroPath::Open;
        let negative = self.negative_way(fault.row, Some(fault)) != NegativeWay::Nowhere;
        [zero, negative]
    }

    /// Whether there is a way back for the current of a fault.
    fn can_draw(&self, fault: &LimitedFault) -> bool {
        let [zero, negative] = self.returned(fault);
        match fault.kind {
            FaultKind::ThreePhase => true,
            FaultKind::LineToLine => negative,
            FaultKind::LineToEarth => negative && zero,
            FaultKind::LineToLineToEarth => negative || zero,
        }
    }

    /// What returns the negative-sequence current of a fault at `row`.
    fn negative_way(&self, row: usize, fault: Option<&LimitedFault>) -> NegativeWay {
        let mut running = self.running(row, fault);
        if self.problem.held[row]
            || running.any(|source| in_the_negative_sequence(source) != Complex64::ZERO)
        {
            NegativeWay::Source
        } else {
            self.passive[row]
        }
    }

    /// Whether sources that follow the voltage feed in where nothing holds
    /// one any more.
    fn only_followers(&self, row: usize, fault: &LimitedFault) -> bool {
        let holds =
            |source: &LimitedSource| matches!(source.law, SourceLaw::VoltageBehindImpedance { .. });
        fault.converged
            && !self.problem.held[row]
            && !self.running(row, Some(fault)).any(holds)
            && self.running(row, Some(fault)).next().is_some()
    }

    /// What the converters make of some faults, each with its bus.
    fn of_the_converters<'f>(
        &self,
        faults: impl Iterator<Item = (i64, &'f LimitedFault)>,
    ) -> Vec<Caveat> {
        let (mut states, mut together) = (Vec::new(), Vec::new());
        let (mut above, mut highest_pu) = (Vec::new(), 0.0_f64);
        let (mut without, mut slipped) = (Vec::new(), Vec::new());
        for (bus, fault) in faults {
            let current = |i| {
                let lines = phases(i).map(|i| i.norm() * self.base_ka(fault.row));
                self.options.kind.largest(lines)
            };
            let ikss_ka = current(fault.i);
            for (out, others) in [
                (&mut states, &fault.others),
                (&mut together, &fault.if_one_stays),
            ] {
                let mut others_ka: Vec<f64> = others.iter().map(|&i| current(i)).collect();
                others_ka.sort_by(f64::total_cmp);
                others_ka.dedup_by(|a, b| (*a - *b).abs() < 1e-6 * *b);
                if !others_ka.is_empty() {
                    out.push(StatesOfFault {
                        bus,
                        ikss_ka,
                        others_ka,
                    });
                }
            }
            let sources = self.problem.sources.iter().zip(&fault.sources);
            for ((source, state), of) in sources.zip(&self.limited) {
                if state.out_of_step {
                    slipped.push((of.element, bus));
                }
                if of.converter.is_none() || state.blocked {
                    continue;
                }
                let highest = state.v[0].norm().max(state.v[1].norm());
                if highest > 1.5 {
                    above.push((of.element, bus));
                    highest_pu = highest_pu.max(highest);
                }
                let follows = matches!(
                    source.law,
                    SourceLaw::VoltageSupport {
                        angle: AngleReference::During,
                        ..
                    }
                );
                if follows && state.v[0].norm() < 0.01 && state.i[0].norm() > 1e-3 * source.limit {
                    without.push((of.element, bus));
                }
            }
        }
        let states = (!states.is_empty()).then_some(Caveat::SeveralStates(states));
        let together = (!together.is_empty()).then_some(Caveat::StoppedTogether(together));
        let slipped = (!slipped.is_empty()).then_some(Caveat::OutOfStep(slipped));
        let above = (!above.is_empty()).then_some(Caveat::OvervoltageAtConverters {
            converters: above,
            highest_pu,
        });
        let without = (!without.is_empty()).then_some(Caveat::NoVoltageToFollow(without));
        (states.into_iter().chain(together))
            .chain(slipped)
            .chain(above)
            .chain(without)
            .collect()
    }
}

fn small(v: Complex64) -> Complex64 {
    if v.norm() < 1e-10 { Complex64::ZERO } else { v }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{CompileOptions, compile_with, results};
    use perunit_model::{Bus, Converter, ExtGrid, Line, Load, Motor, Sgen, Trafo, Xward};

    fn filled<T: Table>(mut table: T) -> T {
        let rows = table.len();
        for spec in T::COLUMNS {
            if table
                .column(spec.name)
                .is_some_and(|column| column.len() != rows)
            {
                let column = spec.fill.column(rows).unwrap();
                table.set_column(spec.name, column).unwrap();
            }
        }
        table
    }

    /// 110 kV, a transformer in Dyn5 and 10 km of 20 kV line without
    /// capacitance to bus 2.
    fn feeder_and_line() -> Network {
        Network {
            sn_mva: 10.0,
            buses: filled(Bus {
                index: vec![0, 1, 2],
                vn_kv: vec![110.0, 20.0, 20.0],
                ..Bus::default()
            }),
            ext_grids: filled(ExtGrid {
                index: vec![0],
                bus: vec![0],
                vm_pu: vec![1.0],
                s_sc_max_mva: vec![1000.0],
                rx_max: vec![0.0],
                s_sc_min_mva: vec![500.0],
                rx_min: vec![0.0],
                x0x_max: vec![1.0],
                r0x0_max: vec![0.0],
                ..ExtGrid::default()
            }),
            trafos: filled(Trafo {
                index: vec![0],
                hv_bus: vec![0],
                lv_bus: vec![1],
                sn_mva: vec![25.0],
                vn_hv_kv: vec![110.0],
                vn_lv_kv: vec![21.0],
                vk_percent: vec![10.0],
                vkr_percent: vec![0.0],
                pfe_kw: vec![0.0],
                i0_percent: vec![0.0],
                shift_degree: vec![150.0],
                vector_group: vec![Some("Dyn".into())],
                vk0_percent: vec![10.0],
                vkr0_percent: vec![0.0],
                ..Trafo::default()
            }),
            lines: filled(Line {
                index: vec![0],
                from_bus: vec![1],
                to_bus: vec![2],
                length_km: vec![10.0],
                r_ohm_per_km: vec![0.0],
                x_ohm_per_km: vec![0.4],
                c_nf_per_km: vec![0.0],
                r0_ohm_per_km: vec![0.0],
                x0_ohm_per_km: vec![1.2],
                c0_nf_per_km: vec![0.0],
                ..Line::default()
            }),
            ..Network::default()
        }
    }

    /// Compiled at voltages that are near those of the network without
    /// load; no fault needs them to be a solution.
    fn at_no_load<R>(
        net: &Network,
        kind: FaultKind,
        maximum: bool,
        read: impl FnOnce(Result<Superposition<'_>, CompileError>) -> R,
    ) -> R {
        let compiled = compile_with(net, &CompileOptions::default()).unwrap();
        let turned = Complex64::from_polar(1.05, (-150.0_f64).to_radians());
        let voltages: Vec<_> = compiled
            .provenance
            .bus_of_row
            .iter()
            .map(|&bus| if bus == 0 { Complex64::ONE } else { turned })
            .collect();
        let flows = results(net, &compiled, &voltages);
        read(compile_superposition(
            net,
            &compiled,
            &voltages,
            &flows,
            &[2],
            &SuperpositionOptions {
                kind,
                maximum,
                lv_tolerance_percent: 10,
                r_fault_ohm: 0.0,
                x_fault_ohm: 0.0,
            },
        ))
    }

    fn entry(y: &CscMatrix<Complex64>, row: usize, col: usize) -> Complex64 {
        y.position(row, col)
            .map_or(Complex64::ZERO, |at| y.values()[at])
    }

    fn close(found: Complex64, expected: Complex64) {
        assert!(
            (found - expected).norm() <= 1e-12 * expected.norm().max(1.0),
            "{found} is not {expected}"
        );
    }

    #[test]
    fn the_negative_sequence_turns_the_other_way_and_nothing_else_differs() {
        at_no_load(
            &feeder_and_line(),
            FaultKind::LineToLineToEarth,
            true,
            |faulted| {
                let problem = faulted.unwrap().problem;
                let row = |bus: usize| problem.negative.row[bus].unwrap();
                for (a, b) in [(0, 0), (1, 1), (1, 2), (2, 2)] {
                    close(
                        entry(&problem.negative.y, row(a), row(b)),
                        entry(&problem.y1, a, b),
                    );
                }
                let y = entry(&problem.y1, 1, 0);
                // 10 % on 25 MVA is 0.04 on 10 MVA, at 21 kV on a base of 20
                let expected = Complex64::from_polar(
                    1.0 / (0.04 * 1.05),
                    90.0_f64.to_radians() - 150.0_f64.to_radians(),
                );
                close(y, expected);
                // both sequences have reactances only, so one is the other
                // turned back
                close(entry(&problem.negative.y, row(1), row(0)), -y.conj());
                // and the delta joins nothing in the zero sequence
                let [hv, lv] = [0, 1].map(|bus: usize| problem.zero.row[bus].unwrap());
                close(entry(&problem.zero.y, lv, hv), Complex64::ZERO);
            },
        );
    }

    #[test]
    fn case_chooses_the_feeder_and_whether_motors_turn_on() {
        let mut net = feeder_and_line();
        net.motors = filled(Motor {
            index: vec![0],
            bus: vec![2],
            pn_mech_mw: vec![0.9],
            cos_phi: vec![0.9],
            efficiency_percent: vec![100.0],
            cos_phi_n: vec![0.9],
            efficiency_n_percent: vec![100.0],
            lrc_pu: vec![5.0],
            rx: vec![0.0],
            vn_kv: vec![20.0],
            ..Motor::default()
        });
        let read = |maximum| {
            at_no_load(&net, FaultKind::ThreePhase, maximum, |faulted| {
                let faulted = faulted.unwrap();
                let y = &faulted.problem.y1;
                (faulted.machines[0].y[0], entry(y, 2, 2) + entry(y, 2, 1))
            })
        };
        // 1 MVA at five times the rated current: 5 / 10 per unit
        let (feeder, turning) = read(true);
        close(feeder, Complex64::new(0.0, -1000.0 / (1.1 * 10.0)));
        close(turning, Complex64::new(0.0, -0.5));
        let (feeder, taking) = read(false);
        close(feeder, Complex64::new(0.0, -500.0 / 10.0));
        // 0.9 MW + 0.436 Mvar at 1.05
        let s = Complex64::new(0.9, 0.9 * (0.9_f64).acos().tan());
        close(taking, s.conj() / (10.0 * 1.05 * 1.05));
    }

    #[test]
    fn what_a_converter_does_is_per_unit_of_the_network() {
        let mut net = feeder_and_line();
        net.sgens = filled(Sgen {
            index: vec![7],
            bus: vec![2],
            p_mw: vec![1.05],
            q_mvar: vec![0.42],
            sn_mva: vec![2.0],
            ..Sgen::default()
        });
        net.converters = filled(Converter {
            index: vec![0],
            element_type: vec![Some("sgen".into())],
            element: vec![7],
            control: vec![Some("grid_following".into())],
            k: vec![1.2],
            k_factor: vec![2.0],
            x2_pu: vec![0.5],
            vm_block_pu: vec![0.2],
            ..Converter::default()
        });
        at_no_load(&net, FaultKind::LineToLine, true, |faulted| {
            let problem = faulted.unwrap().problem;
            let source = problem.sources[0];
            // 2 MVA of 10
            assert!((source.limit - 0.24).abs() < 1e-15);
            assert_eq!((source.row, source.blocks_below), (2, 0.2));
            let SourceLaw::VoltageSupport {
                reactive_current,
                gain,
                support_below,
                active_power,
                angle,
                y2,
            } = source.law
            else {
                panic!("{:?}", source.law)
            };
            // at 1.05 per unit: 0.42 Mvar are 0.04 per unit of current
            assert!((reactive_current - 0.04).abs() < 1e-15);
            assert!((active_power - 0.105).abs() < 1e-15);
            assert!((gain - 0.4).abs() < 1e-15);
            assert_eq!((support_below, angle), (0.9, AngleReference::Before));
            close(y2, Complex64::new(0.0, -0.4));
            // the angle of the voltage at the bus is in the current
            close(
                source.before,
                Complex64::from_polar(1.0, (-150.0_f64).to_radians()) * Complex64::new(0.1, -0.04),
            );
        });
        // a three-phase fault has no negative sequence to read
        net.converters.x2_pu = vec![0.0];
        at_no_load(&net, FaultKind::ThreePhase, true, |faulted| {
            assert!(faulted.is_ok());
        });
        at_no_load(&net, FaultKind::LineToLine, true, |faulted| {
            assert!(matches!(
                faulted.unwrap_err(),
                CompileError::BadValue {
                    column: "x2_pu",
                    ..
                }
            ));
        });
    }

    #[test]
    fn an_asynchronous_generator_loses_its_current_at_the_minimum() {
        let mut net = feeder_and_line();
        net.sgens = filled(Sgen {
            index: vec![7],
            bus: vec![2],
            p_mw: vec![1.05],
            q_mvar: vec![0.0],
            sn_mva: vec![2.0],
            lrc_pu: vec![5.0],
            rx: vec![0.0],
            generator_type: vec![Some("async".into())],
            ..Sgen::default()
        });
        let y = |maximum| {
            at_no_load(&net, FaultKind::ThreePhase, maximum, |faulted| {
                let faulted = faulted.unwrap();
                let y1 = &faulted.problem.y1;
                let own = entry(y1, 2, 2) + entry(y1, 2, 1);
                (own, faulted.problem.sources.clone())
            })
        };
        let (own, sources) = y(true);
        close(own, Complex64::new(0.0, -1.0));
        assert!(sources.is_empty());
        let (own, sources) = y(false);
        close(own, Complex64::ZERO);
        assert_eq!((sources.len(), sources[0].limit), (1, 0.0));
        assert!((sources[0].before.norm() - 0.1).abs() < 1e-15);
    }

    #[test]
    fn rounding_is_no_way_back_for_the_negative_sequence() {
        // a converter without x2_pu feeds the line, and nothing takes power
        let mut net = feeder_and_line();
        net.converters = filled(Converter {
            index: vec![0],
            element_type: vec![Some("ext_grid".into())],
            element: vec![0],
            control: vec![Some("grid_forming".into())],
            sn_mva: vec![50.0],
            k: vec![1.5],
            x1_pu: vec![0.1],
            ..Converter::default()
        });
        at_no_load(&net, FaultKind::LineToLine, true, |faulted| {
            let faulted = faulted.unwrap();
            assert_eq!(faulted.problem.negative.row, [None; 3]);
            let caveats = faulted.caveats(&[2], &|_| None);
            assert_eq!(caveats, [Caveat::NoNegativeSequence(vec![2])]);
        });
        // the smallest load is one
        net.loads = filled(Load {
            index: vec![0],
            bus: vec![2],
            p_mw: vec![0.001],
            q_mvar: vec![0.0],
            ..Load::default()
        });
        at_no_load(&net, FaultKind::LineToLine, true, |faulted| {
            let problem = faulted.unwrap().problem;
            assert!(problem.negative.row.iter().all(Option::is_some));
        });
        // and a converter that takes part needs no other
        net.loads = Load::default();
        net.converters.x2_pu = vec![0.2];
        at_no_load(&net, FaultKind::LineToLine, true, |faulted| {
            let faulted = faulted.unwrap();
            assert!(faulted.problem.negative.row.iter().all(Option::is_some));
            assert!(faulted.caveats(&[2], &|_| None).is_empty());
        });
    }

    #[test]
    fn the_legs_of_a_ratio_are_no_way_back_and_those_of_a_cable_are() {
        // the line is an impedance element instead: 0.1 p.u. on 10 MVA behind a ratio and an angle
        let mut net = feeder_and_line();
        net.converters = filled(Converter {
            index: vec![0],
            element_type: vec![Some("ext_grid".into())],
            element: vec![0],
            control: vec![Some("grid_forming".into())],
            sn_mva: vec![50.0],
            k: vec![1.5],
            x1_pu: vec![0.1],
            ..Converter::default()
        });
        net.lines = Line::default();
        let ways = |charging: f64, ratio: f64, degrees: f64| {
            let mut net = net.clone();
            let (ys, leg) = (Complex64::new(0.1, -10.0), Complex64::new(0.0, charging));
            let turn = Complex64::from_polar(1.0, degrees.to_radians());
            let (ft, tf) = (-ys * turn / ratio, -ys / turn / ratio);
            let from = (ys + leg) / (ratio * ratio) + ft;
            let to = ys + leg + tf;
            net.impedances = filled(perunit_model::Impedance {
                index: vec![0],
                from_bus: vec![1],
                to_bus: vec![2],
                sn_mva: vec![10.0],
                rft_pu: vec![-ft.inv().re],
                xft_pu: vec![-ft.inv().im],
                rtf_pu: vec![-tf.inv().re],
                xtf_pu: vec![-tf.inv().im],
                gf_pu: vec![from.re],
                bf_pu: vec![from.im],
                gt_pu: vec![to.re],
                bt_pu: vec![to.im],
                ..Default::default()
            });
            at_no_load(&net, FaultKind::LineToLine, true, |faulted| {
                faulted.unwrap().problem.negative.row
            })
        };
        assert_eq!(ways(0.0, 1.05, 0.0), [None; 3]);
        assert_eq!(ways(0.0, 0.95, 30.0), [None; 3]);
        assert!(ways(0.01, 1.05, 0.0).iter().all(Option::is_some));
        assert!(ways(0.01, 1.0, 0.0).iter().all(Option::is_some));
    }

    #[test]
    fn an_element_without_a_model_is_refused_where_it_counts() {
        let mut net = feeder_and_line();
        net.xwards = filled(Xward {
            index: vec![3],
            bus: vec![2],
            ps_mw: vec![0.0],
            qs_mvar: vec![0.0],
            pz_mw: vec![0.0],
            qz_mvar: vec![0.0],
            r_ohm: vec![0.1],
            x_ohm: vec![1.0],
            vm_pu: vec![1.0],
            ..Xward::default()
        });
        at_no_load(&net, FaultKind::ThreePhase, true, |faulted| {
            let message = faulted.unwrap_err().to_string();
            assert!(message.contains("xward[3]"), "{message}");
        });
        net.xwards.in_service = vec![false];
        at_no_load(&net, FaultKind::ThreePhase, true, |faulted| {
            assert!(faulted.is_ok());
        });
    }
}

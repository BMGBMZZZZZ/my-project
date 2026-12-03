//! The network as it behaves in a fault, in sequence components (ADR-0009).
//!
//! Every source stands behind its own internal voltage, rather than one
//! equivalent voltage source at the fault as in IEC 60909: external grids,
//! generators, motors and asynchronous generators behind their impedances,
//! converters as their control makes them behave, cut to their current
//! limits. So what the method of IEC 60909 leaves out can take part: loads,
//! the capacitances to earth, arc-suppression coils, the phase shifts of
//! transformers, the angles of converter currents.
//!
//! The internal voltages are those of the network without load: `c` at the
//! angle the external grids give (`va_degree`), carried through the phase
//! shifts of transformers; where no external grid is, the angle of the
//! first row of the island is zero. There is no load flow before the fault:
//! with loads, the voltages before the fault are those the internal
//! voltages give them.
//!
//! Branches are those of IEC 60909 (no capacitance of lines and no
//! magnetising branch in the positive and the negative sequence), with the
//! phase shifts of transformers; the negative sequence shifts the other
//! way. The negative-sequence impedance of a machine is its
//! positive-sequence one. The zero sequence is built without pandapower's
//! own conventions: generators have isolated star points.

use std::collections::{HashMap, HashSet};

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{
    Complex64, Converter, CscMatrix, FaultType, Negative, Positive, SequenceFault, SequenceProblem,
};

use crate::elements::{self, active};
use crate::short_circuit::{Fault, with_ratio};
use crate::topology::UnionFind;
use crate::zero_sequence::{Contribution, Conventions, Extras};
use crate::{CompileError, Provenance, ResultTable, assemble, topology};

pub use crate::zero_sequence::Coil;

/// How a converter answers a negative-sequence voltage.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum NegativeModel {
    /// No negative-sequence current: its control holds it at zero.
    Suppressed,
    /// An admittance, in per unit of the converter's rating. Its current is
    /// cut to `share` of the converter's limit, and the positive sequence
    /// keeps what it leaves.
    Admittance {
        /// The admittance, per unit of the rating.
        admittance: Complex64,
        /// The part of the limit it may take, between 0 and 1.
        share: f64,
    },
}

/// How a full-size converter behaves in a fault. Impedances and currents are
/// in per unit of its rating: its `sn_mva` at the nominal voltage of its
/// bus.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum ConverterModel {
    /// A voltage behind an impedance, as grid-forming control makes it. The
    /// voltage is that of the other sources: `c` at the angle of its bus
    /// without load. Above `limit` its current keeps its angle and is cut.
    GridForming {
        /// The impedance it holds its voltage behind, per unit.
        impedance: Complex64,
        /// The highest phase current, in units of the rated current.
        limit: f64,
        /// Its negative sequence.
        negative: NegativeModel,
    },
    /// A current that follows the voltage at its terminal, as
    /// grid-following control with fault ride-through makes it: below
    /// `threshold` (per unit) the reactive current `gain (threshold - |V1|)`
    /// in units of the rated current, lagging the voltage; the active
    /// current as far as `limit` leaves room for it.
    GridFollowing {
        /// The highest phase current, in units of the rated current.
        limit: f64,
        /// Reactive current per unit of voltage below the threshold.
        gain: f64,
        /// The voltage below which it feeds reactive current, per unit.
        threshold: f64,
        /// The active current before the fault, in units of the rated one;
        /// `None` for `p_mw * scaling / sn_mva` of the static generator.
        active: Option<f64>,
        /// Its negative sequence.
        negative: NegativeModel,
    },
    /// A current that does not follow the voltage: `current` times the rated
    /// current, at `angle_degree` from the voltage of its bus without load
    /// (-90 for a reactive current that holds the voltage up).
    CurrentSource {
        /// The current, in units of the rated current; also its limit.
        current: f64,
        /// Its angle from the voltage without load, in degrees.
        angle_degree: f64,
        /// Its negative sequence.
        negative: NegativeModel,
    },
}

impl ConverterModel {
    fn negative(&self) -> NegativeModel {
        match *self {
            ConverterModel::GridForming { negative, .. }
            | ConverterModel::GridFollowing { negative, .. }
            | ConverterModel::CurrentSource { negative, .. } => negative,
        }
    }

    /// What is wrong with the numbers, if anything.
    fn problem(&self) -> Option<&'static str> {
        let usable = |z: Complex64| z.re.is_finite() && z.im.is_finite();
        let limit = match *self {
            ConverterModel::GridForming {
                impedance, limit, ..
            } => {
                if !usable(impedance) || impedance == Complex64::ZERO {
                    return Some("has a grid-forming impedance that is zero or not finite");
                }
                limit
            }
            ConverterModel::GridFollowing {
                limit,
                gain,
                threshold,
                active,
                ..
            } => {
                if !(gain.is_finite() && gain >= 0.0) {
                    return Some("has a gain that is negative or not finite");
                }
                if !(threshold.is_finite() && threshold > 0.0) {
                    return Some("has a threshold that is not a positive voltage");
                }
                if active.is_some_and(|value| !value.is_finite()) {
                    return Some("has an active current that is not finite");
                }
                limit
            }
            ConverterModel::CurrentSource {
                current,
                angle_degree,
                ..
            } => {
                if !angle_degree.is_finite() {
                    return Some("has an angle that is not finite");
                }
                current
            }
        };
        if !(limit.is_finite() && limit > 0.0) {
            return Some("has a current or a limit that is not a positive number");
        }
        if let NegativeModel::Admittance { admittance, share } = self.negative()
            && (!usable(admittance) || !(0.0..=1.0).contains(&share))
        {
            return Some(
                "has a negative-sequence admittance that is not finite, or a share outside 0 to 1",
            );
        }
        None
    }
}

/// What a study of faults is asked for.
#[derive(Debug, Clone, PartialEq)]
pub struct StudyOptions {
    /// The data the impedances are taken for: external grids at their
    /// highest or lowest short-circuit power, lines at 20 degrees Celsius or
    /// at `endtemp_degree`.
    pub fault: Fault,
    /// The voltage factor `c` of the internal voltages, which is also in
    /// the impedance of external grids; `None` for IEC 60909's of `fault`
    /// at the nominal voltage of each source's bus.
    pub voltage_factor: Option<f64>,
    /// Whether transformers take the correction factor `K_T`, which belongs
    /// to the method of IEC 60909.
    pub correct_transformers: bool,
    /// Whether loads take part: admittances that draw their power at
    /// nominal voltage, in the positive and the negative sequence.
    pub loads: bool,
    /// Whether shunts take part, as in the power flow, in the positive and
    /// the negative sequence.
    pub shunts: bool,
    /// Models of static generators, by label: those that are full-size
    /// converters, and any other that is to be one.
    pub converters: Vec<(i64, ConverterModel)>,
    /// The model of full-size converters that have none in `converters`;
    /// without one, such a converter in service is an error.
    pub default_converter: Option<ConverterModel>,
    /// Capacitances to earth at buses besides those of lines, in nF per
    /// phase, by label of the bus.
    pub earth_capacitance_nf: Vec<(i64, f64)>,
    /// Arc-suppression coils at the star point of two-winding transformers,
    /// by label of the transformer.
    pub coils: Vec<(i64, Coil)>,
    /// Whether faults to earth are asked for: the zero-sequence network is
    /// built.
    pub to_earth: bool,
}

/// A branch in every sequence.
#[derive(Debug, Clone, PartialEq)]
pub struct StudyBranch {
    /// The line, transformer, switch or impedance.
    pub element: ElementRef,
    /// Its from-side row: the high-voltage side of a transformer.
    pub from: usize,
    /// Its to-side row.
    pub to: usize,
    /// `[Yff, Yft, Ytf, Ytt]` of the zero, positive and negative sequence,
    /// per unit; `None` where it carries none of that sequence. A path to
    /// earth of a transformer winding is in `Yff` or `Ytt`.
    pub y: [Option<[Complex64; 4]>; 3],
}

/// What an element puts at a row in every sequence, besides branches and
/// converters: an internal voltage behind an admittance, or an admittance.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct StudyInjection {
    /// The external grid, generator, motor, load, shunt or bus.
    pub element: ElementRef,
    /// Its row.
    pub row: usize,
    /// Its admittance in the zero, positive and negative sequence, per
    /// unit.
    pub y: [Complex64; 3],
    /// Its internal voltage, per unit; zero for a passive element.
    pub voltage: Complex64,
}

/// The zero-sequence parts of a network, for the capacitive current of a
/// fault to earth.
#[derive(Debug, Clone, PartialEq)]
pub struct EarthParts {
    /// For every row, the first row of its part.
    pub part: Vec<usize>,
    /// For every row, the capacitive susceptance to earth of its part, per
    /// unit.
    pub capacitance: Vec<f64>,
    /// For every row, the coil that compensates its part, if one does.
    pub coil: Vec<Option<Coil>>,
    /// For every row, whether its part has a path to earth other than
    /// capacitances and a coil: an earthed star point, a neutral resistor.
    pub earthed: Vec<bool>,
}

/// A network compiled for a study of faults in sequence components.
#[derive(Debug, Clone)]
pub struct SequenceStudy {
    /// The numeric problem.
    pub problem: SequenceProblem,
    /// Where the rows come from and what was left out.
    pub provenance: Provenance,
    /// The nominal voltage of every row in kV.
    pub vn_kv: Vec<f64>,
    /// The branches in every sequence.
    pub branches: Vec<StudyBranch>,
    /// Sources, loads, shunts, capacitances: what is at the rows.
    pub injections: Vec<StudyInjection>,
    /// The static generator behind every converter of the problem, in the
    /// order of [`SequenceProblem::converters`].
    pub converters: Vec<ElementRef>,
    /// The zero-sequence parts, if the zero sequence was built.
    pub earth: Option<EarthParts>,
}

/// A value that has to be finite and positive.
fn needed(value: f64, element: ElementRef, column: &'static str) -> Result<f64, CompileError> {
    if value.is_finite() && value > 0.0 {
        Ok(value)
    } else if value.is_nan() {
        Err(CompileError::MissingValue { element, column })
    } else {
        Err(CompileError::BadValue {
            element,
            column,
            problem: "has to be positive",
        })
    }
}

/// A value that has to be finite and zero or positive.
fn ratio(value: f64, element: ElementRef, column: &'static str) -> Result<f64, CompileError> {
    if value.is_finite() && value >= 0.0 {
        Ok(value)
    } else if value.is_nan() {
        Err(CompileError::MissingValue { element, column })
    } else {
        Err(CompileError::BadValue {
            element,
            column,
            problem: "has to be zero or positive",
        })
    }
}

fn same_angle(a: f64, b: f64) -> bool {
    let turn = std::f64::consts::TAU;
    let d = (a - b).rem_euclid(turn);
    d < 1e-9 || turn - d < 1e-9
}

/// Compiles `net` for a study of faults in which every source stands behind
/// its internal voltage and converters behave as `options` says.
///
/// What feeds a fault: external grids (`s_sc_max_mva`, `rx_max`, or their
/// `_min`) at `c` and `va_degree`; generators behind `rdss_ohm + j xdss_pu`
/// on their rating, without the correction factor `K_G`; motors and
/// asynchronous generators behind their locked-rotor impedance; static
/// generators that are full-size converters by their model. Grid-forming
/// converters supply the part of the network they are in, as external
/// grids and generators do.
///
/// # Errors
///
/// Data missing for a source, named; a full-size converter in service
/// without a model; a doubly-fed generator without one; storages, ward
/// equivalents and DC lines in service, whose behaviour in a fault is not
/// modelled; a loop whose transformers' phase shifts do not add up to a
/// whole turn; an impedance element that is not reciprocal; options that
/// name what the network does not have, or values that cannot be; for
/// faults to earth what the zero sequence refuses (three-winding
/// transformers, impedance elements, `Yzn`, a coil at a transformer that is
/// not earthed at one side only, two coils in one part of the network).
pub fn compile_study(net: &Network, options: &StudyOptions) -> Result<SequenceStudy, CompileError> {
    net.validate().map_err(CompileError::Invalid)?;
    if !(net.sn_mva.is_finite() && net.sn_mva > 0.0 && net.f_hz.is_finite() && net.f_hz > 0.0) {
        return Err(CompileError::BadBase {
            sn_mva: net.sn_mva,
            f_hz: net.f_hz,
        });
    }
    let fault = options.fault;
    let sn = net.sn_mva;
    if let Some(c) = options.voltage_factor
        && !(c.is_finite() && c > 0.0)
    {
        return Err(CompileError::BadOption {
            option: "voltage_factor",
            problem: format!("has to be a positive number, not {c}"),
        });
    }
    let c_at = |vn: f64| options.voltage_factor.unwrap_or_else(|| fault.c(vn));

    // What is not modelled: refused rather than left out.
    let refuse =
        |kind: Kind, index: &[i64], in_service: &[bool], what: &'static str| match in_service
            .iter()
            .position(|&on| on)
        {
            Some(i) => Err(CompileError::Unsupported {
                element: ElementRef::new(kind, index[i]),
                what,
            }),
            None => Ok(()),
        };
    refuse(
        Kind::Storage,
        &net.storages.index,
        &net.storages.in_service,
        "a storage in a fault study; give its converter as a static generator with a model",
    )?;
    refuse(
        Kind::Ward,
        &net.wards.index,
        &net.wards.in_service,
        "a ward equivalent in a fault study",
    )?;
    refuse(
        Kind::Xward,
        &net.xwards.index,
        &net.xwards.in_service,
        "an extended ward equivalent in a fault study",
    )?;
    refuse(
        Kind::Dcline,
        &net.dclines.index,
        &net.dclines.in_service,
        "a DC line in a fault study",
    )?;

    // The model of every static generator in service that is a converter.
    let mut given: HashMap<i64, ConverterModel> = HashMap::new();
    let labels: HashSet<i64> = net.sgens.index.iter().copied().collect();
    for &(label, model) in &options.converters {
        if !labels.contains(&label) {
            return Err(CompileError::BadOption {
                option: "converters",
                problem: format!("names sgen[{label}], which the network does not have"),
            });
        }
        if let Some(problem) = model.problem() {
            return Err(CompileError::BadValue {
                element: ElementRef::new(Kind::Sgen, label),
                column: "converter model",
                problem,
            });
        }
        given.insert(label, model);
    }
    if let Some(problem) = options.default_converter.and_then(|model| model.problem()) {
        return Err(CompileError::BadOption {
            option: "default_converter",
            problem: problem.to_string(),
        });
    }
    let mut models: Vec<Option<ConverterModel>> = Vec::with_capacity(net.sgens.len());
    for i in 0..net.sgens.len() {
        let t = &net.sgens;
        let element = ElementRef::new(Kind::Sgen, t.index[i]);
        let model = if !t.in_service[i] {
            None
        } else if let Some(model) = given.get(&t.index[i]) {
            Some(*model)
        } else {
            match t.generator_type[i].as_deref() {
                Some("async") => None,
                Some("async_doubly_fed") => {
                    return Err(CompileError::NoModel {
                        element,
                        what: "a converter model for a fault study: one for a doubly-fed generator is not established, so give one",
                    });
                }
                None | Some("" | "current_source") => {
                    Some(options.default_converter.ok_or(CompileError::NoModel {
                        element,
                        what: "a converter model for a fault study: give one, or a default",
                    })?)
                }
                Some(_) => {
                    return Err(CompileError::BadValue {
                        element,
                        column: "generator_type",
                        problem: "has to be \"current_source\", \"async\" or \"async_doubly_fed\"",
                    });
                }
            }
        };
        models.push(model);
    }
    let forming: Vec<(ElementRef, i64)> = (0..net.sgens.len())
        .filter(|&i| matches!(models[i], Some(ConverterModel::GridForming { .. })))
        .map(|i| {
            (
                ElementRef::new(Kind::Sgen, net.sgens.index[i]),
                net.sgens.bus[i],
            )
        })
        .collect();

    // Rows.
    let topology = topology::topology_with(net, true, &forming)?;
    let mut provenance = Provenance {
        bus_of_row: topology.bus_of_row.clone(),
        row_of_bus: topology.row_of_bus.clone(),
        internal_rows: topology.internal_rows,
        ..Provenance::default()
    };
    let mut position_of_bus = HashMap::with_capacity(net.buses.len());
    for (position, &bus) in net.buses.index.iter().enumerate() {
        position_of_bus.insert(bus, position);
        let element = ElementRef::new(Kind::Bus, bus);
        if !net.buses.in_service[position] {
            provenance
                .dropped
                .push((element, crate::Dropped::OutOfService));
        } else if topology.unsupplied.contains(&bus) {
            provenance
                .dropped
                .push((element, crate::Dropped::Unsupplied));
        }
    }
    let n = provenance.bus_of_row.len();
    if n == 0 {
        return Err(CompileError::NoSource);
    }
    provenance.at_row = vec![Vec::new(); n];
    let vn_kv: Vec<f64> = provenance
        .bus_of_row
        .iter()
        .map(|bus| net.buses.vn_kv[position_of_bus[bus]])
        .collect();
    let mut rows = elements::Rows {
        net,
        position_of_bus: &position_of_bus,
        provenance: &mut provenance,
        unsupplied: &topology.unsupplied,
        shares_at_row: vec![None; n],
        no_load_current: crate::NoLoadCurrent::default(),
        load_shares: crate::LoadShares::default(),
        enforce_q_limits: false,
        fault: Some(fault),
        fault_model: elements::FaultModel {
            correct_transformers: options.correct_transformers,
            phase_shifts: true,
        },
    };
    let positive_branches = assemble(net, &topology, &mut rows)?.branches;
    for branch in &positive_branches {
        if branch.element.kind == Kind::Impedance && branch.y[1] != branch.y[2] {
            return Err(CompileError::Unsupported {
                element: branch.element,
                what: "an impedance element that is not reciprocal in a fault study",
            });
        }
    }

    // The angle of every row without load: V_to = V_from e^{-j shift} / ratio.
    let mut angle: Vec<Option<f64>> = vec![None; n];
    let mut next: Vec<Vec<(usize, f64, usize)>> = vec![Vec::new(); n];
    for (b, branch) in positive_branches.iter().enumerate() {
        next[branch.from].push((branch.to, -branch.shift, b));
        next[branch.to].push((branch.from, branch.shift, b));
    }
    let mut seeds: Vec<(usize, f64)> = Vec::new();
    for i in 0..net.ext_grids.len() {
        let t = &net.ext_grids;
        if let (true, Some(row)) = (t.in_service[i], rows.provenance.row_of_bus(t.bus[i])) {
            let va = t.va_degree[i];
            if !va.is_finite() {
                return Err(CompileError::MissingValue {
                    element: ElementRef::new(Kind::ExtGrid, t.index[i]),
                    column: "va_degree",
                });
            }
            seeds.push((row, va.to_radians()));
        }
    }
    seeds.extend((0..n).map(|row| (row, 0.0)));
    for (seed, value) in seeds {
        if angle[seed].is_some() {
            continue;
        }
        angle[seed] = Some(value);
        let mut queue = vec![seed];
        while let Some(row) = queue.pop() {
            let here = angle[row].expect("visited");
            for &(other, delta, b) in &next[row] {
                match angle[other] {
                    None => {
                        angle[other] = Some(here + delta);
                        queue.push(other);
                    }
                    Some(there) if !same_angle(there, here + delta) => {
                        return Err(CompileError::BadValue {
                            element: positive_branches[b].element,
                            column: "shift_degree",
                            problem: "closes a loop whose phase shifts do not add up to a whole turn, so the sources have no common angle",
                        });
                    }
                    Some(_) => {}
                }
            }
        }
    }
    let angle: Vec<f64> = angle.into_iter().map(|a| a.unwrap_or(0.0)).collect();
    let at_angle = |c: f64, row: usize| Complex64::from_polar(c, angle[row]);

    // Sources behind their internal voltages, and passive elements.
    let mut injections: Vec<StudyInjection> = Vec::new();
    let usable = |y: Complex64| y.re.is_finite() && y.im.is_finite() && y != Complex64::ZERO;
    let machine = |injections: &mut Vec<StudyInjection>,
                   element: ElementRef,
                   row: usize,
                   z: Complex64,
                   voltage: Complex64|
     -> Result<(), CompileError> {
        let y = z.inv();
        if !(usable(z) && usable(y)) {
            return Err(CompileError::BadValue {
                element,
                column: "bus",
                problem: "has a source whose short-circuit data give no usable impedance: check its rated values",
            });
        }
        injections.push(StudyInjection {
            element,
            row,
            y: [Complex64::ZERO, y, y],
            voltage,
        });
        Ok(())
    };

    // External grids: Z_Q = c Un^2 / S"kQ.
    for i in 0..net.ext_grids.len() {
        let t = &net.ext_grids;
        let element = ElementRef::new(Kind::ExtGrid, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        let (power, r_over_x) = if fault.maximum {
            (
                needed(t.s_sc_max_mva[i], element, "s_sc_max_mva")?,
                ratio(t.rx_max[i], element, "rx_max")?,
            )
        } else {
            (
                needed(t.s_sc_min_mva[i], element, "s_sc_min_mva")?,
                ratio(t.rx_min[i], element, "rx_min")?,
            )
        };
        let c = c_at(vn);
        let voltage = Complex64::from_polar(c, t.va_degree[i].to_radians());
        machine(
            &mut injections,
            element,
            row,
            with_ratio(c * sn / power, r_over_x),
            voltage,
        )?;
    }

    // Synchronous generators: R + j X"d on their rating.
    for i in 0..net.gens.len() {
        let t = &net.gens;
        let element = ElementRef::new(Kind::Gen, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        let rated_kv = needed(t.vn_kv[i], element, "vn_kv")?;
        let rated_mva = needed(t.sn_mva[i], element, "sn_mva")?;
        let xdss = needed(t.xdss_pu[i], element, "xdss_pu")?;
        let rdss_ohm = ratio(t.rdss_ohm[i], element, "rdss_ohm")?;
        let ohm = Complex64::new(rdss_ohm, xdss * rated_kv * rated_kv / rated_mva);
        machine(
            &mut injections,
            element,
            row,
            ohm * (sn / (vn * vn)),
            at_angle(c_at(vn), row),
        )?;
    }

    // Motors: Z_M = Un^2 / (I_LR/I_r S_r).
    for i in 0..net.motors.len() {
        let t = &net.motors;
        let element = ElementRef::new(Kind::Motor, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        let rated_kv = needed(t.vn_kv[i], element, "vn_kv")?;
        let locked = needed(t.lrc_pu[i], element, "lrc_pu")?;
        let efficiency = needed(t.efficiency_n_percent[i], element, "efficiency_n_percent")?;
        let cos_phi = needed(t.cos_phi_n[i], element, "cos_phi_n")?;
        let r_over_x = ratio(t.rx[i], element, "rx")?;
        let mechanical = needed(t.pn_mech_mw[i], element, "pn_mech_mw")?;
        let rated_mva = mechanical / (efficiency / 100.0 * cos_phi);
        let z_ohm = rated_kv * rated_kv / (locked * rated_mva);
        machine(
            &mut injections,
            element,
            row,
            with_ratio(z_ohm * sn / (vn * vn), r_over_x),
            at_angle(c_at(vn), row),
        )?;
    }

    // Static generators: asynchronous ones behind their impedance,
    // converters by their model.
    let mut converters: Vec<Converter> = Vec::new();
    let mut converter_elements: Vec<ElementRef> = Vec::new();
    let mut forming_y: Vec<(usize, Complex64, Complex64)> = Vec::new(); // (row, y, E)
    let mut negative_y: Vec<(usize, Complex64)> = Vec::new();
    for i in 0..net.sgens.len() {
        let t = &net.sgens;
        let element = ElementRef::new(Kind::Sgen, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        let Some(model) = models[i] else {
            // an asynchronous generator
            let rated_mva = needed(t.sn_mva[i], element, "sn_mva")?;
            let locked = needed(t.lrc_pu[i], element, "lrc_pu")?;
            let r_over_x = ratio(t.rx[i], element, "rx")?;
            machine(
                &mut injections,
                element,
                row,
                with_ratio(sn / (locked * rated_mva), r_over_x),
                at_angle(c_at(vn), row),
            )?;
            continue;
        };
        let rated = needed(t.sn_mva[i], element, "sn_mva")? / sn;
        // from per unit of the rating to per unit of the system
        let negative = match model.negative() {
            NegativeModel::Suppressed => Negative::Suppressed,
            NegativeModel::Admittance { admittance, share } => {
                let admittance = admittance * rated;
                if admittance != Complex64::ZERO {
                    negative_y.push((row, admittance));
                }
                Negative::Admittance { admittance, share }
            }
        };
        let (limit, positive) = match model {
            ConverterModel::GridForming {
                impedance, limit, ..
            } => {
                let admittance = impedance.inv() * rated;
                let voltage = at_angle(c_at(vn), row);
                forming_y.push((row, admittance, voltage));
                (
                    limit * rated,
                    Positive::GridForming {
                        admittance,
                        voltage,
                    },
                )
            }
            ConverterModel::GridFollowing {
                limit,
                gain,
                threshold,
                active,
                ..
            } => {
                let active = match active {
                    Some(value) => value,
                    None => {
                        let p = t.p_mw[i] * t.scaling[i];
                        if !p.is_finite() {
                            return Err(CompileError::MissingValue {
                                element,
                                column: "p_mw",
                            });
                        }
                        p / (rated * sn)
                    }
                };
                (
                    limit * rated,
                    Positive::GridFollowing {
                        rated,
                        active,
                        gain,
                        threshold,
                        angle: angle[row],
                    },
                )
            }
            ConverterModel::CurrentSource {
                current,
                angle_degree,
                ..
            } => (
                current * rated,
                Positive::Current {
                    current: Complex64::from_polar(
                        current * rated,
                        angle[row] + angle_degree.to_radians(),
                    ),
                },
            ),
        };
        converters.push(Converter {
            row,
            limit,
            positive,
            negative,
        });
        converter_elements.push(element);
    }

    // Loads, at their power at nominal voltage.
    if options.loads {
        for i in 0..net.loads.len() {
            let t = &net.loads;
            let element = ElementRef::new(Kind::Load, t.index[i]);
            let (_, row) = rows.bus(element, "bus", t.bus[i])?;
            let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
                continue;
            };
            let s = Complex64::new(t.p_mw[i], t.q_mvar[i]) * (t.scaling[i] / sn);
            if !(s.re.is_finite() && s.im.is_finite()) {
                return Err(CompileError::MissingValue {
                    element,
                    column: "p_mw",
                });
            }
            if s != Complex64::ZERO {
                let y = s.conj();
                injections.push(StudyInjection {
                    element,
                    row,
                    y: [Complex64::ZERO, y, y],
                    voltage: Complex64::ZERO,
                });
            }
        }
    }
    if options.shunts {
        for i in 0..net.shunts.len() {
            if let Some((row, y)) = elements::shunt(&mut rows, i)? {
                injections.push(StudyInjection {
                    element: ElementRef::new(Kind::Shunt, net.shunts.index[i]),
                    row,
                    y: [Complex64::ZERO, y, y],
                    voltage: Complex64::ZERO,
                });
            }
        }
    }

    // The zero sequence.
    let zero = if options.to_earth {
        let mut capacitance = Vec::with_capacity(options.earth_capacitance_nf.len());
        for &(bus, nf) in &options.earth_capacitance_nf {
            let element = ElementRef::new(Kind::Bus, bus);
            if !(nf.is_finite() && nf >= 0.0) {
                return Err(CompileError::BadOption {
                    option: "earth_capacitance_nf",
                    problem: format!("gives bus {bus} {nf} nF, which is not zero or positive"),
                });
            }
            let (vn, row) = rows.bus(element, "bus", bus)?;
            if let Some(row) = row {
                let b = nf * 1e-9 * std::f64::consts::TAU * net.f_hz * vn * vn / sn;
                capacitance.push((element, row, b));
            }
        }
        let mut coils = Vec::with_capacity(options.coils.len());
        for &(label, coil) in &options.coils {
            let Some(position) = net.trafos.index.iter().position(|&index| index == label) else {
                return Err(CompileError::BadOption {
                    option: "coils",
                    problem: format!("names trafo[{label}], which the network does not have"),
                });
            };
            if !(coil.detuning.is_finite() && coil.damping.is_finite() && coil.damping >= 0.0)
                || (coil.detuning == 0.0 && coil.damping == 0.0)
            {
                return Err(CompileError::BadOption {
                    option: "coils",
                    problem: format!(
                        "gives trafo[{label}] a detuning or a damping that cannot be: both finite, the damping zero or positive, not both zero (resonance without loss)"
                    ),
                });
            }
            coils.push((position, coil));
        }
        Some(crate::zero_sequence::zero_network(
            net,
            &topology,
            &rows,
            n,
            &Conventions {
                fault,
                correct_transformers: options.correct_transformers,
                as_pandapower: false,
                voltage_factor: options.voltage_factor,
            },
            &Extras {
                capacitance: &capacitance,
                coils: &coils,
            },
        )?)
    } else {
        None
    };

    // The branches in every sequence; the negative sequence shifts the
    // other way, which transposes the two-port.
    let mut branches: Vec<StudyBranch> = positive_branches
        .iter()
        .map(|branch| {
            let y = branch.y;
            StudyBranch {
                element: branch.element,
                from: branch.from,
                to: branch.to,
                y: [None, Some(y), Some([y[0], y[2], y[1], y[3]])],
            }
        })
        .collect();
    let mut earth = None;
    let mut zero_matrix = CscMatrix::from_triplets(n, n, &[]);
    let mut earthed_zero = vec![false; n];
    if let Some(network) = zero {
        let mut branch_of: HashMap<ElementRef, usize> = HashMap::new();
        for (b, branch) in branches.iter().enumerate() {
            branch_of.entry(branch.element).or_insert(b);
        }
        let coil_elements: HashSet<ElementRef> = options
            .coils
            .iter()
            .map(|&(label, _)| ElementRef::new(Kind::Trafo, label))
            .collect();
        let mut otherwise = vec![false; n];
        let add = |two_port: &mut Option<[Complex64; 4]>, y: [Complex64; 4]| {
            let sum = two_port.get_or_insert([Complex64::ZERO; 4]);
            for (s, y) in sum.iter_mut().zip(y) {
                *s += y;
            }
        };
        for &(element, contribution) in &network.contributions {
            match contribution {
                Contribution::TwoPort { from, to, y } => {
                    if element.kind == Kind::Trafo {
                        // a T with its magnetising branch to earth
                        otherwise[from] = true;
                    }
                    match branch_of.get(&element) {
                        Some(&b) if branches[b].from == from && branches[b].to == to => {
                            add(&mut branches[b].y[0], y);
                        }
                        _ => branches.push(StudyBranch {
                            element,
                            from,
                            to,
                            y: [Some(y), None, None],
                        }),
                    }
                }
                Contribution::Shunt { row, y } => {
                    match element.kind {
                        Kind::Bus => {}
                        Kind::Trafo if coil_elements.contains(&element) => {}
                        _ => otherwise[row] = true,
                    }
                    let at_branch = branch_of
                        .get(&element)
                        .copied()
                        .filter(|&b| branches[b].from == row || branches[b].to == row);
                    if let Some(b) = at_branch {
                        let side = if branches[b].from == row {
                            [y, Complex64::ZERO, Complex64::ZERO, Complex64::ZERO]
                        } else {
                            [Complex64::ZERO, Complex64::ZERO, Complex64::ZERO, y]
                        };
                        add(&mut branches[b].y[0], side);
                    } else if let Some(injection) = injections
                        .iter_mut()
                        .find(|injection| injection.element == element && injection.row == row)
                    {
                        injection.y[0] += y;
                    } else {
                        injections.push(StudyInjection {
                            element,
                            row,
                            y: [y, Complex64::ZERO, Complex64::ZERO],
                            voltage: Complex64::ZERO,
                        });
                    }
                }
            }
        }
        let mut earthed_part = vec![false; n];
        let mut coil_of_part: Vec<Option<Coil>> = vec![None; n];
        for row in 0..n {
            if otherwise[row] {
                earthed_part[network.part[row]] = true;
            }
        }
        for &(element, contribution) in &network.contributions {
            if let (true, Contribution::Shunt { row, .. }) =
                (coil_elements.contains(&element), contribution)
            {
                let coil = options
                    .coils
                    .iter()
                    .find(|&&(label, _)| label == element.index)
                    .map(|&(_, coil)| coil);
                coil_of_part[network.part[row]] = coil;
            }
        }
        earth = Some(EarthParts {
            part: network.part.clone(),
            capacitance: network.capacitance.clone(),
            coil: (0..n).map(|row| coil_of_part[network.part[row]]).collect(),
            earthed: (0..n).map(|row| earthed_part[network.part[row]]).collect(),
        });
        earthed_zero = network.sequence.earthed.clone();
        zero_matrix = network.sequence.ybus;
    }

    // The positive and the negative sequence matrices, and which parts of
    // them have a path to the neutral.
    let mut triplets: [Vec<(usize, usize, Complex64)>; 2] = [Vec::new(), Vec::new()];
    let mut to_neutral = [vec![false; n], vec![false; n]];
    for (s, triplets) in triplets.iter_mut().enumerate() {
        triplets.extend((0..n).map(|row| (row, row, Complex64::ZERO)));
        for branch in &branches {
            if let Some(y) = branch.y[s + 1] {
                let (f, t) = (branch.from, branch.to);
                triplets.extend([(f, f, y[0]), (f, t, y[1]), (t, f, y[2]), (t, t, y[3])]);
            }
        }
        for injection in &injections {
            let y = injection.y[s + 1];
            if y != Complex64::ZERO {
                triplets.push((injection.row, injection.row, y));
                to_neutral[s][injection.row] = true;
            }
        }
    }
    let mut injection = vec![Complex64::ZERO; n];
    for source in &injections {
        injection[source.row] += source.y[1] * source.voltage;
    }
    for &(row, y, voltage) in &forming_y {
        triplets[0].push((row, row, y));
        to_neutral[0][row] = true;
        injection[row] += y * voltage;
    }
    for &(row, y) in &negative_y {
        triplets[1].push((row, row, y));
        to_neutral[1][row] = true;
    }
    let mut joined = UnionFind((0..n).collect());
    for branch in &branches {
        if branch.y[1].is_some() {
            joined.union(branch.from, branch.to);
        }
    }
    let part: Vec<usize> = (0..n).map(|row| joined.find(row)).collect();
    let grounded = to_neutral.map(|flags| {
        let mut of_part = vec![false; n];
        for row in 0..n {
            if flags[row] {
                of_part[part[row]] = true;
            }
        }
        (0..n).map(|row| of_part[part[row]]).collect::<Vec<bool>>()
    });
    let [positive_triplets, negative_triplets] = triplets;
    let [grounded_positive, grounded_negative] = grounded;
    let problem = SequenceProblem {
        base_mva: sn,
        ybus: [
            zero_matrix,
            CscMatrix::from_triplets(n, n, &positive_triplets),
            CscMatrix::from_triplets(n, n, &negative_triplets),
        ],
        grounded: [earthed_zero, grounded_positive, grounded_negative],
        injection,
        converters,
    };
    Ok(SequenceStudy {
        problem,
        provenance,
        vn_kv,
        branches,
        injections,
        converters: converter_elements,
        earth,
    })
}

/// What the solve layer found for one fault, as the result tables need it:
/// copied, or borrowed, by whoever calls both, since this crate does not
/// depend on that one.
#[derive(Debug, Clone, Copy)]
pub struct StudyValues<'a> {
    /// The voltages of the zero, positive and negative sequence at every
    /// row, per unit.
    pub voltages: &'a [Vec<Complex64>; 3],
    /// The currents into the fault, per unit, by sequence.
    pub fault_currents: [Complex64; 3],
    /// For every converter, its positive- and negative-sequence current.
    pub converter_currents: &'a [[Complex64; 2]],
    /// For every converter, whether it runs at its limit.
    pub limited: &'a [bool],
    /// Whether the converters' currents converged.
    pub converged: bool,
    /// Evaluations of the converters' behaviour it took.
    pub iterations: usize,
    /// The largest change of a converter's current at the last evaluation.
    pub residual: f64,
}

/// Phase quantities `a, b, c` from sequence ones `0, 1, 2`.
fn phases(s: [Complex64; 3]) -> [Complex64; 3] {
    let a = Complex64::from_polar(1.0, std::f64::consts::TAU / 3.0);
    let a2 = a * a;
    [
        s[0] + s[1] + s[2],
        s[0] + a2 * s[1] + a * s[2],
        s[0] + a * s[1] + a2 * s[2],
    ]
}

/// The columns of `res_line_fault`.
const LINE_COLUMNS: [&str; 20] = [
    "fault_bus",
    "line",
    "i0_from_ka",
    "i0_from_degree",
    "i1_from_ka",
    "i1_from_degree",
    "i2_from_ka",
    "i2_from_degree",
    "ia_from_ka",
    "ib_from_ka",
    "ic_from_ka",
    "i0_to_ka",
    "i0_to_degree",
    "i1_to_ka",
    "i1_to_degree",
    "i2_to_ka",
    "i2_to_degree",
    "ia_to_ka",
    "ib_to_ka",
    "ic_to_ka",
];

/// The columns of `res_trafo_fault`.
const TRAFO_COLUMNS: [&str; 20] = [
    "fault_bus",
    "trafo",
    "i0_hv_ka",
    "i0_hv_degree",
    "i1_hv_ka",
    "i1_hv_degree",
    "i2_hv_ka",
    "i2_hv_degree",
    "ia_hv_ka",
    "ib_hv_ka",
    "ic_hv_ka",
    "i0_lv_ka",
    "i0_lv_degree",
    "i1_lv_ka",
    "i1_lv_degree",
    "i2_lv_ka",
    "i2_lv_degree",
    "ia_lv_ka",
    "ib_lv_ka",
    "ic_lv_ka",
];

impl SequenceStudy {
    /// The rows to fault for results at `buses`, each once, in ascending
    /// order. Buses without a row have none.
    pub fn rows_of(&self, buses: &[i64]) -> Vec<usize> {
        let mut rows: Vec<usize> = buses
            .iter()
            .filter_map(|&bus| self.provenance.row_of_bus(bus))
            .collect();
        rows.sort_unstable();
        rows.dedup();
        rows
    }

    /// Faults of one kind at `rows`, through `r_fault_ohm + j x_fault_ohm`
    /// in every faulted phase.
    pub fn faults(
        &self,
        rows: &[usize],
        kind: FaultType,
        r_fault_ohm: f64,
        x_fault_ohm: f64,
    ) -> Vec<SequenceFault> {
        let z = Complex64::new(r_fault_ohm, x_fault_ohm);
        rows.iter()
            .map(|&row| SequenceFault {
                row,
                kind,
                impedance: z * (self.problem.base_mva / (self.vn_kv[row] * self.vn_kv[row])),
            })
            .collect()
    }

    /// The current base of a row in kA.
    fn base_ka(&self, row: usize) -> f64 {
        self.problem.base_mva / (3.0_f64.sqrt() * self.vn_kv[row])
    }

    /// The tables of faults at `buses`, each its own: `at_row` gives what
    /// was found for a fault at a row; a bus whose row it does not know, or
    /// that has none, holds NaN.
    ///
    /// - `res_fault`, by fault bus: the current into the fault, by phase
    ///   (`ia_ka`, `ib_ka`, `ic_ka`, the largest as `ikss_ka`) and by
    ///   sequence, `3 I0` in A; whether the converters' currents converged.
    ///   A line-to-earth fault is in phase a, the other unbalanced faults
    ///   between phases b and c.
    /// - `res_bus_fault`, by fault and bus: the voltages by sequence and by
    ///   phase, between phases in per unit of the nominal voltage.
    /// - `res_line_fault` and `res_trafo_fault`, by fault and branch: the
    ///   currents into the branch at either end, by sequence and by phase.
    ///   The zero sequence of a transformer includes its path to earth.
    /// - `res_sgen_fault`, by fault and converter: its currents and
    ///   whether it runs at its limit.
    ///
    /// Angles are in degrees; the phase shifts of transformers are in them.
    pub fn results<'a>(
        &self,
        net: &Network,
        buses: &[i64],
        at_row: &dyn Fn(usize) -> Option<StudyValues<'a>>,
    ) -> Vec<ResultTable> {
        let degrees = |z: Complex64| z.arg().to_degrees();
        let found: Vec<(i64, Option<(usize, StudyValues<'a>)>)> = buses
            .iter()
            .map(|&bus| {
                let value = self
                    .provenance
                    .row_of_bus(bus)
                    .and_then(|row| at_row(row).map(|values| (row, values)));
                (bus, value)
            })
            .collect();

        // the faults
        let mut fault_table = ResultTable::with_columns(
            "res_fault",
            buses,
            &[
                "ikss_ka",
                "ia_ka",
                "ib_ka",
                "ic_ka",
                "i0_ka",
                "i0_degree",
                "i1_ka",
                "i1_degree",
                "i2_ka",
                "i2_degree",
                "i0x3_a",
                "converged",
                "iterations",
                "residual",
            ],
        );
        for (k, (_, value)) in found.iter().enumerate() {
            let Some((row, values)) = value else { continue };
            let base = self.base_ka(*row);
            let s = values.fault_currents;
            let p = phases(s);
            let largest = p.iter().map(|i| i.norm()).fold(0.0, f64::max);
            fault_table.set(
                k,
                &[
                    largest * base,
                    p[0].norm() * base,
                    p[1].norm() * base,
                    p[2].norm() * base,
                    s[0].norm() * base,
                    degrees(s[0]),
                    s[1].norm() * base,
                    degrees(s[1]),
                    s[2].norm() * base,
                    degrees(s[2]),
                    3.0 * s[0].norm() * base * 1000.0,
                    if values.converged { 1.0 } else { 0.0 },
                    values.iterations as f64,
                    values.residual,
                ],
            );
        }

        // the buses in every fault
        let labels = &net.buses.index;
        let long = |count: usize| (0..count as i64).collect::<Vec<i64>>();
        let mut bus_table = ResultTable::with_columns(
            "res_bus_fault",
            &long(buses.len() * labels.len()),
            &[
                "fault_bus",
                "bus",
                "vm0_pu",
                "va0_degree",
                "vm1_pu",
                "va1_degree",
                "vm2_pu",
                "va2_degree",
                "vma_pu",
                "vmb_pu",
                "vmc_pu",
                "vmab_pu",
                "vmbc_pu",
                "vmca_pu",
            ],
        );
        let sqrt3 = 3.0_f64.sqrt();
        let mut k = 0;
        for (fault_bus, value) in &found {
            for &bus in labels {
                let mut values = vec![f64::NAN; 14];
                values[0] = *fault_bus as f64;
                values[1] = bus as f64;
                if let (Some((_, found)), Some(row)) = (value, self.provenance.row_of_bus(bus)) {
                    let s = [0, 1, 2].map(|q| found.voltages[q][row]);
                    let p = phases(s);
                    values[2..].copy_from_slice(&[
                        s[0].norm(),
                        degrees(s[0]),
                        s[1].norm(),
                        degrees(s[1]),
                        s[2].norm(),
                        degrees(s[2]),
                        p[0].norm(),
                        p[1].norm(),
                        p[2].norm(),
                        (p[0] - p[1]).norm() / sqrt3,
                        (p[1] - p[2]).norm() / sqrt3,
                        (p[2] - p[0]).norm() / sqrt3,
                    ]);
                }
                bus_table.set(k, &values);
                k += 1;
            }
        }

        // the lines and transformers in every fault
        let ends = |branch: &StudyBranch, voltages: &[Vec<Complex64>; 3]| {
            let mut out = [[Complex64::ZERO; 3]; 2];
            for s in 0..3 {
                if let Some(y) = branch.y[s] {
                    let (vf, vt) = (voltages[s][branch.from], voltages[s][branch.to]);
                    out[0][s] = y[0] * vf + y[1] * vt;
                    out[1][s] = y[2] * vf + y[3] * vt;
                }
            }
            out
        };
        let branch_table = |name: &'static str,
                            kind: Kind,
                            table: &[i64],
                            columns: &[&'static str; 20]|
         -> ResultTable {
            let mut out =
                ResultTable::with_columns(name, &long(buses.len() * table.len()), columns);
            let mut k = 0;
            for (fault_bus, value) in &found {
                for &label in table {
                    let mut values = vec![f64::NAN; 20];
                    values[0] = *fault_bus as f64;
                    values[1] = label as f64;
                    let branch = self
                        .branches
                        .iter()
                        .find(|branch| branch.element == ElementRef::new(kind, label));
                    if let (Some((_, found)), Some(branch)) = (value, branch) {
                        let currents = ends(branch, found.voltages);
                        for (side, row) in [branch.from, branch.to].into_iter().enumerate() {
                            let base = self.base_ka(row);
                            let s = currents[side];
                            let p = phases(s);
                            values[2 + 9 * side..11 + 9 * side].copy_from_slice(&[
                                s[0].norm() * base,
                                degrees(s[0]),
                                s[1].norm() * base,
                                degrees(s[1]),
                                s[2].norm() * base,
                                degrees(s[2]),
                                p[0].norm() * base,
                                p[1].norm() * base,
                                p[2].norm() * base,
                            ]);
                        }
                    }
                    out.set(k, &values);
                    k += 1;
                }
            }
            out
        };
        let line_table = branch_table(
            "res_line_fault",
            Kind::Line,
            &net.lines.index,
            &LINE_COLUMNS,
        );
        let trafo_table = branch_table(
            "res_trafo_fault",
            Kind::Trafo,
            &net.trafos.index,
            &TRAFO_COLUMNS,
        );

        // the converters in every fault
        let mut sgen_table = ResultTable::with_columns(
            "res_sgen_fault",
            &long(buses.len() * self.converters.len()),
            &[
                "fault_bus",
                "sgen",
                "i1_ka",
                "i1_degree",
                "i2_ka",
                "i2_degree",
                "imax_ka",
                "limited",
            ],
        );
        let mut k = 0;
        for (fault_bus, value) in &found {
            for (c, element) in self.converters.iter().enumerate() {
                let mut values = vec![f64::NAN; 8];
                values[0] = *fault_bus as f64;
                values[1] = element.index as f64;
                if let Some((_, found)) = value {
                    let base = self.base_ka(self.problem.converters[c].row);
                    let [i1, i2] = found.converter_currents[c];
                    let p = phases([Complex64::ZERO, i1, i2]);
                    let largest = p.iter().map(|i| i.norm()).fold(0.0, f64::max);
                    values[2..].copy_from_slice(&[
                        i1.norm() * base,
                        degrees(i1),
                        i2.norm() * base,
                        degrees(i2),
                        largest * base,
                        if found.limited[c] { 1.0 } else { 0.0 },
                    ]);
                }
                sgen_table.set(k, &values);
                k += 1;
            }
        }
        vec![fault_table, bus_table, line_table, trafo_table, sgen_table]
    }

    /// `res_bus_earth`, by bus: what a fault to earth there draws through
    /// the capacitances of its part of the zero-sequence network at nominal
    /// voltage, the series impedances neglected. `part` names the part by
    /// the first bus of it; `b0_pu` is its capacitive susceptance, `ic_a`
    /// the capacitive current `3 b0 U / sqrt(3)`; with a coil, `il_a` and
    /// `ir_a` the inductive and resistive current of the coil and `ires_a`
    /// the residual current through the fault; without one, the residual
    /// current is the capacitive one. In a part earthed otherwise (a star
    /// point, a neutral resistor) the residual current is not this, and is
    /// NaN: the study of the fault gives it. `None` without the zero
    /// sequence.
    pub fn earth_results(&self, net: &Network) -> Option<ResultTable> {
        let earth = self.earth.as_ref()?;
        let labels = &net.buses.index;
        let mut table = ResultTable::with_columns(
            "res_bus_earth",
            labels,
            &["part", "b0_pu", "ic_a", "il_a", "ir_a", "ires_a"],
        );
        for (k, &bus) in labels.iter().enumerate() {
            let Some(row) = self.provenance.row_of_bus(bus) else {
                continue;
            };
            let b0 = earth.capacitance[row];
            let ic = 3.0 * b0 * self.base_ka(row) * 1000.0;
            let (il, ir, residual) = match (earth.coil[row], earth.earthed[row]) {
                (Some(coil), earthed) => (
                    (1.0 - coil.detuning) * ic,
                    coil.damping * ic,
                    if earthed {
                        f64::NAN
                    } else {
                        ic * coil.detuning.hypot(coil.damping)
                    },
                ),
                (None, false) => (0.0, 0.0, ic),
                (None, true) => (0.0, 0.0, f64::NAN),
            };
            table.set(
                k,
                &[
                    self.provenance.bus_of_row[earth.part[row]] as f64,
                    b0,
                    ic,
                    il,
                    ir,
                    residual,
                ],
            );
        }
        Some(table)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use perunit_model::{Bus, ExtGrid, Line, Load, Sgen, Storage, Trafo};

    /// Fills every column of a table that is still empty with its default.
    fn filled<T: Table>(mut table: T) -> T {
        let rows = table.len();
        for spec in T::COLUMNS {
            if table
                .column(spec.name)
                .is_some_and(|column| column.len() != rows)
            {
                let column = spec
                    .fill
                    .column(rows)
                    .unwrap_or_else(|| panic!("{}.{} has to be given", T::NAME, spec.name));
                table.set_column(spec.name, column).unwrap();
            }
        }
        table
    }

    fn c(re: f64, im: f64) -> Complex64 {
        Complex64::new(re, im)
    }

    fn dense(m: &CscMatrix<Complex64>) -> Vec<Vec<Complex64>> {
        let mut out = vec![vec![Complex64::ZERO; m.ncols()]; m.nrows()];
        for col in 0..m.ncols() {
            for p in m.col_range(col) {
                out[m.row_idx()[p]][col] += m.values()[p];
            }
        }
        out
    }

    fn options() -> StudyOptions {
        StudyOptions {
            fault: Fault {
                maximum: true,
                lv_tolerance_percent: 10,
                correct_transformers_at_minimum: false,
            },
            voltage_factor: Some(1.1),
            correct_transformers: false,
            loads: true,
            shunts: false,
            converters: Vec::new(),
            default_converter: None,
            earth_capacitance_nf: Vec::new(),
            coils: Vec::new(),
            to_earth: false,
        }
    }

    fn text(value: &str) -> Option<String> {
        Some(value.to_string())
    }

    /// A 110 kV grid at 10 degrees, a Dy5 transformer to 10 kV, a cable and
    /// a load at its end. 100 MVA base, 50 Hz.
    fn feeder() -> Network {
        Network {
            sn_mva: 100.0,
            buses: filled(Bus {
                index: vec![0, 1, 2],
                vn_kv: vec![110.0, 10.0, 10.0],
                ..Bus::default()
            }),
            ext_grids: filled(ExtGrid {
                index: vec![0],
                bus: vec![0],
                vm_pu: vec![1.0],
                va_degree: vec![10.0],
                s_sc_max_mva: vec![1000.0],
                rx_max: vec![0.1],
                x0x_max: vec![f64::INFINITY],
                r0x0_max: vec![0.0],
                ..ExtGrid::default()
            }),
            trafos: filled(Trafo {
                index: vec![0],
                hv_bus: vec![0],
                lv_bus: vec![1],
                sn_mva: vec![25.0],
                vn_hv_kv: vec![110.0],
                vn_lv_kv: vec![10.0],
                vk_percent: vec![12.0],
                vkr_percent: vec![0.5],
                pfe_kw: vec![0.0],
                i0_percent: vec![0.0],
                shift_degree: vec![150.0],
                vector_group: vec![text("Dy")],
                ..Trafo::default()
            }),
            lines: filled(Line {
                index: vec![7],
                from_bus: vec![1],
                to_bus: vec![2],
                length_km: vec![5.0],
                r_ohm_per_km: vec![0.1],
                x_ohm_per_km: vec![0.4],
                c_nf_per_km: vec![0.0],
                r0_ohm_per_km: vec![0.3],
                x0_ohm_per_km: vec![1.2],
                c0_nf_per_km: vec![300.0],
                ..Line::default()
            }),
            loads: filled(Load {
                index: vec![3],
                bus: vec![2],
                p_mw: vec![4.0],
                q_mvar: vec![1.0],
                ..Load::default()
            }),
            ..Network::default()
        }
    }

    #[test]
    fn sources_stand_behind_their_voltages_and_the_negative_sequence_shifts_the_other_way() {
        let mut net = feeder();
        net.sgens = filled(Sgen {
            index: vec![9],
            bus: vec![2],
            p_mw: vec![1.0],
            q_mvar: vec![0.0],
            sn_mva: vec![2.0],
            ..Sgen::default()
        });
        let mut asked = options();
        asked.converters = vec![(
            9,
            ConverterModel::CurrentSource {
                current: 1.0,
                angle_degree: -90.0,
                negative: NegativeModel::Suppressed,
            },
        )];
        let study = compile_study(&net, &asked).unwrap();
        let p = &study.problem;
        assert_eq!(p.n_bus(), 3);
        let (y1, y2) = (dense(&p.ybus[1]), dense(&p.ybus[2]));
        // the phase shift makes the positive sequence unsymmetric, and the
        // negative sequence is its transpose: sources and loads the same
        assert!((y1[0][1] - y1[1][0]).norm() > 1e-3);
        for i in 0..3 {
            for j in 0..3 {
                assert!((y2[i][j] - y1[j][i]).norm() < 1e-12, "{i} {j}");
            }
        }
        // the external grid: c Un^2 / S at R/X 0.1, behind 1.1 at 10 degrees
        let z = with_ratio(1.1 * 100.0 / 1000.0, 0.1);
        let e = Complex64::from_polar(1.1, 10.0_f64.to_radians());
        assert!((p.injection[0] - e / z).norm() < 1e-12);
        // the load at its power at nominal voltage; the cable without its
        // capacitance in the positive sequence
        let cable = c(0.1, 0.4) * (5.0 / (10.0 * 10.0 / 100.0));
        assert!((y1[2][2] - cable.inv() - c(0.04, -0.01)).norm() < 1e-12);
        // the converter's current at 10 - 150 - 90 degrees, 2 MVA on 100
        let [
            Converter {
                row,
                limit,
                positive: Positive::Current { current },
                ..
            },
        ] = p.converters[..]
        else {
            panic!("one current source: {:?}", p.converters);
        };
        assert_eq!((row, limit), (2, 0.02));
        let expected = Complex64::from_polar(0.02, (10.0_f64 - 150.0 - 90.0).to_radians());
        assert!((current - expected).norm() < 1e-15);
        assert_eq!(study.converters, vec![ElementRef::new(Kind::Sgen, 9)]);
        assert!(p.grounded[1].iter().chain(&p.grounded[2]).all(|&g| g));
        assert!(study.earth.is_none());
    }

    /// Two 10 kV buses on a cable, a grid-forming converter at one, a load
    /// and a grid-following one at the other; no external grid.
    fn island() -> Network {
        Network {
            sn_mva: 100.0,
            buses: filled(Bus {
                index: vec![0, 1],
                vn_kv: vec![10.0, 10.0],
                ..Bus::default()
            }),
            lines: filled(Line {
                index: vec![0],
                from_bus: vec![0],
                to_bus: vec![1],
                length_km: vec![2.0],
                r_ohm_per_km: vec![0.1],
                x_ohm_per_km: vec![0.1],
                c_nf_per_km: vec![0.0],
                ..Line::default()
            }),
            loads: filled(Load {
                index: vec![0],
                bus: vec![1],
                p_mw: vec![2.0],
                q_mvar: vec![0.5],
                ..Load::default()
            }),
            sgens: filled(Sgen {
                index: vec![10, 11],
                bus: vec![0, 1],
                p_mw: vec![0.0, 0.6],
                q_mvar: vec![0.0, 0.0],
                sn_mva: vec![5.0, 1.0],
                ..Sgen::default()
            }),
            ..Network::default()
        }
    }

    #[test]
    fn a_grid_forming_converter_supplies_an_island() {
        let net = island();
        let forming = ConverterModel::GridForming {
            impedance: c(0.0, 0.1),
            limit: 1.2,
            negative: NegativeModel::Admittance {
                admittance: c(0.0, -10.0),
                share: 0.5,
            },
        };
        let following = ConverterModel::GridFollowing {
            limit: 1.1,
            gain: 2.0,
            threshold: 0.9,
            active: None,
            negative: NegativeModel::Suppressed,
        };
        let mut asked = options();
        asked.converters = vec![(10, forming)];
        // the follower has no model
        assert_eq!(
            compile_study(&net, &asked).unwrap_err(),
            CompileError::NoModel {
                element: ElementRef::new(Kind::Sgen, 11),
                what: "a converter model for a fault study: give one, or a default",
            }
        );
        asked.default_converter = Some(following);
        let study = compile_study(&net, &asked).unwrap();
        let p = &study.problem;
        assert_eq!(p.n_bus(), 2);
        let y = c(0.0, 0.1).inv() * 0.05;
        let e = c(1.1, 0.0);
        assert_eq!(
            p.converters[0],
            Converter {
                row: 0,
                limit: 1.2 * 0.05,
                positive: Positive::GridForming {
                    admittance: y,
                    voltage: e,
                },
                negative: Negative::Admittance {
                    admittance: c(0.0, -10.0) * 0.05,
                    share: 0.5,
                },
            }
        );
        let Positive::GridFollowing { rated, active, .. } = p.converters[1].positive else {
            panic!("a follower: {:?}", p.converters[1]);
        };
        // 0.6 MW of 1 MVA before the fault
        assert!((rated - 0.01).abs() < 1e-15 && (active - 0.6).abs() < 1e-12);
        // its internal admittance and voltage are in the problem, the
        // negative-sequence admittance in that matrix
        let cable = c(0.1, 0.1) * 2.0;
        let (y1, y2) = (dense(&p.ybus[1]), dense(&p.ybus[2]));
        assert!((y1[0][0] - cable.inv() - y).norm() < 1e-12);
        assert!((y2[0][0] - cable.inv() - c(0.0, -0.5)).norm() < 1e-12);
        assert!((p.injection[0] - y * e).norm() < 1e-12);
        // without the converter that forms it, the island is dead
        let mut dead = net.clone();
        dead.sgens.in_service[0] = false;
        assert_eq!(
            compile_study(&dead, &asked).unwrap_err(),
            CompileError::NoSource
        );
    }

    /// The feeder with an earthing transformer at the end of the cable and
    /// a capacitance at its start.
    fn compensated() -> Network {
        let mut net = feeder();
        net.buses = filled(Bus {
            index: vec![0, 1, 2, 3, 4],
            vn_kv: vec![110.0, 10.0, 10.0, 0.4, 0.4],
            ..Bus::default()
        });
        net.trafos = filled(Trafo {
            index: vec![0, 5, 6],
            hv_bus: vec![0, 2, 1],
            lv_bus: vec![1, 3, 4],
            sn_mva: vec![25.0, 0.1, 0.1],
            vn_hv_kv: vec![110.0, 10.0, 10.0],
            vn_lv_kv: vec![10.0, 0.4, 0.4],
            vk_percent: vec![12.0, 4.0, 4.0],
            vkr_percent: vec![0.5, 1.0, 1.0],
            pfe_kw: vec![0.0; 3],
            i0_percent: vec![0.0; 3],
            shift_degree: vec![150.0, 330.0, 330.0],
            vector_group: vec![text("Dy"), text("YNd"), text("YNd")],
            vk0_percent: vec![f64::NAN, 4.0, 4.0],
            vkr0_percent: vec![f64::NAN, 1.0, 1.0],
            ..Trafo::default()
        });
        net.trafos.in_service[2] = false;
        net
    }

    #[test]
    fn a_coil_is_tuned_to_the_capacitance_of_its_part() {
        let net = compensated();
        let coil = Coil {
            detuning: -0.1,
            damping: 0.05,
        };
        let mut asked = options();
        asked.to_earth = true;
        asked.coils = vec![(5, coil)];
        asked.earth_capacitance_nf = vec![(1, 1000.0)];
        let study = compile_study(&net, &asked).unwrap();
        let w = std::f64::consts::TAU * 50.0;
        // the cable's c0 and the capacitance at the bus, on a base of 1 ohm
        let b = (300.0 * 5.0 + 1000.0) * 1e-9 * w;
        let earth = study.earth.as_ref().unwrap();
        let row = |bus| study.provenance.row_of_bus(bus).unwrap();
        for bus in [1, 2] {
            assert!((earth.capacitance[row(bus)] - b).abs() < 1e-15);
            assert_eq!(earth.coil[row(bus)], Some(coil));
            assert!(!earth.earthed[row(bus)]);
        }
        // the coil stands for the earthing transformer's path to earth
        let y_coil = c(0.05, -1.1) * b;
        let branch = study
            .branches
            .iter()
            .find(|branch| branch.element == ElementRef::new(Kind::Trafo, 5))
            .unwrap();
        let [yff, yft, ytf, ytt] = branch.y[0].unwrap();
        assert!((yff - y_coil).norm() < 1e-15);
        assert_eq!([yft, ytf, ytt], [Complex64::ZERO; 3]);
        let y0 = dense(&study.problem.ybus[0]);
        let cable = c(0.3, 1.2) * 5.0;
        let half = c(0.0, 300.0 * 5.0 * 1e-9 * w / 2.0);
        assert!((y0[row(2)][row(2)] - cable.inv() - half - y_coil).norm() < 1e-12);
        // the 110 kV bus has no path to earth, the 10 kV part has one
        assert!(!study.problem.grounded[0][row(0)]);
        assert!(study.problem.grounded[0][row(1)]);
        // 3 b0 U / sqrt(3) at 10 kV, and the residual current
        let table = study.earth_results(&net).unwrap();
        let ic = 3.0 * b * 100.0 / (3.0_f64.sqrt() * 10.0) * 1000.0;
        let k = 1; // bus 1
        assert!((table.column("ic_a").unwrap()[k] - ic).abs() < 1e-9);
        assert!((table.column("il_a").unwrap()[k] - 1.1 * ic).abs() < 1e-9);
        assert!((table.column("ires_a").unwrap()[k] - ic * 0.1_f64.hypot(0.05)).abs() < 1e-9);
        assert_eq!(table.column("part").unwrap()[k], 1.0);
        // a second coil in that part is refused
        let mut twice = net.clone();
        twice.trafos.in_service[2] = true;
        asked.coils.push((6, coil));
        assert!(matches!(
            compile_study(&twice, &asked).unwrap_err(),
            CompileError::BadOption {
                option: "coils",
                ..
            }
        ));
    }

    #[test]
    fn what_is_not_modelled_is_refused() {
        let mut net = feeder();
        net.storages = filled(Storage {
            index: vec![4],
            bus: vec![2],
            p_mw: vec![1.0],
            ..Storage::default()
        });
        assert!(matches!(
            compile_study(&net, &options()).unwrap_err(),
            CompileError::Unsupported { element, .. } if element == ElementRef::new(Kind::Storage, 4)
        ));
        let net = feeder();
        let mut asked = options();
        asked.converters = vec![(
            42,
            ConverterModel::CurrentSource {
                current: 1.0,
                angle_degree: 0.0,
                negative: NegativeModel::Suppressed,
            },
        )];
        assert!(matches!(
            compile_study(&net, &asked).unwrap_err(),
            CompileError::BadOption {
                option: "converters",
                ..
            }
        ));
        asked.converters.clear();
        asked.voltage_factor = Some(0.0);
        assert!(matches!(
            compile_study(&net, &asked).unwrap_err(),
            CompileError::BadOption {
                option: "voltage_factor",
                ..
            }
        ));
        // two transformers of different groups in parallel: no common angle
        let mut parallel = feeder();
        parallel.trafos = filled(Trafo {
            index: vec![0, 1],
            hv_bus: vec![0, 0],
            lv_bus: vec![1, 1],
            sn_mva: vec![25.0; 2],
            vn_hv_kv: vec![110.0; 2],
            vn_lv_kv: vec![10.0; 2],
            vk_percent: vec![12.0; 2],
            vkr_percent: vec![0.5; 2],
            pfe_kw: vec![0.0; 2],
            i0_percent: vec![0.0; 2],
            shift_degree: vec![150.0, 330.0],
            ..Trafo::default()
        });
        assert!(matches!(
            compile_study(&parallel, &options()).unwrap_err(),
            CompileError::BadValue {
                column: "shift_degree",
                ..
            }
        ));
    }
}

//! The network as IEC 60909-0:2016 sees it for a fault.
//!
//! The method of the equivalent voltage source at the fault location: every
//! source is short-circuited behind its impedance, the network is passive,
//! and one voltage `c Un / sqrt(3)` at the fault drives the current. What
//! the compile layer hands on is therefore an admittance matrix that holds
//! the sources' impedances, and the voltage factor `c` of every row; for a
//! fault to earth, the zero-sequence matrix besides. The negative-sequence
//! network is the positive-sequence one, as in pandapower.

/// Which currents are asked for, and what that says about the network.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Fault {
    /// The highest currents (`case="max"`); otherwise the lowest.
    pub maximum: bool,
    /// The tolerance of the voltage in low-voltage systems (up to and
    /// including 1 kV), which decides their voltage factor (IEC 60909-0,
    /// table 1): 6 percent; any other value is taken as 10 percent.
    pub lv_tolerance_percent: u8,
    /// Whether the correction factor `K_T` of network transformers applies
    /// to the lowest currents too. pandapower applies it to the highest
    /// only (`false`); whether IEC 60909-0, 6.3.3, suspends it for the
    /// lowest is not settled here, hence the choice.
    pub correct_transformers_at_minimum: bool,
}

impl Fault {
    /// The voltage factor for the highest currents at a nominal voltage.
    pub fn c_max(&self, vn_kv: f64) -> f64 {
        if vn_kv <= 1.0 && self.lv_tolerance_percent == 6 {
            1.05
        } else {
            1.1
        }
    }

    /// The voltage factor for the lowest currents at a nominal voltage.
    pub fn c_min(&self, vn_kv: f64) -> f64 {
        match (vn_kv <= 1.0, self.lv_tolerance_percent) {
            (false, _) => 1.0,
            (true, 6) => 0.95,
            (true, _) => 0.9,
        }
    }

    /// The voltage factor of this calculation at a nominal voltage.
    pub fn c(&self, vn_kv: f64) -> f64 {
        if self.maximum {
            self.c_max(vn_kv)
        } else {
            self.c_min(vn_kv)
        }
    }

    /// The impedance correction factor of a network transformer,
    /// `K_T = 0.95 c_max / (1 + 0.6 x_T)` (IEC 60909-0, equation 12a), from
    /// its short-circuit voltages in percent and the nominal voltage of the
    /// system at its low-voltage side. For the lowest currents it is 1
    /// unless `correct_transformers_at_minimum` is set.
    pub fn transformer_correction(&self, vk_percent: f64, vkr_percent: f64, vn_lv_kv: f64) -> f64 {
        if !(self.maximum || self.correct_transformers_at_minimum) {
            return 1.0;
        }
        let x = (vk_percent * vk_percent - vkr_percent * vkr_percent).sqrt() / 100.0;
        0.95 * self.c_max(vn_lv_kv) / (1.0 + 0.6 * x)
    }
}

use std::collections::HashMap;

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{Complex64, CscMatrix, CurrentSource, FaultProblem};

use crate::elements::{self, Branch, active, finite};
use crate::{CompileError, Provenance, assemble, topology};

/// The kind of fault, as pandapower names them.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum FaultKind {
    /// Three-phase (`"3ph"`).
    #[default]
    ThreePhase,
    /// Line-to-line, without earth (`"2ph"`).
    LineToLine,
    /// Line-to-earth (`"1ph"`).
    LineToEarth,
}

/// What a short-circuit calculation is asked for.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ShortCircuitOptions {
    /// The kind of fault.
    pub kind: FaultKind,
    /// The currents asked for.
    pub fault: Fault,
    /// Resistance of the fault itself in ohm.
    pub r_fault_ohm: f64,
    /// Reactance of the fault itself in ohm.
    pub x_fault_ohm: f64,
}

impl Default for ShortCircuitOptions {
    fn default() -> Self {
        Self {
            kind: FaultKind::ThreePhase,
            fault: Fault {
                maximum: true,
                lv_tolerance_percent: 10,
                correct_transformers_at_minimum: false,
            },
            r_fault_ohm: 0.0,
            x_fault_ohm: 0.0,
        }
    }
}

/// A network compiled for faults.
#[derive(Debug, Clone)]
pub struct ShortCircuit {
    /// The numeric problem.
    pub problem: FaultProblem,
    /// Where the rows of the problem come from and what was left out.
    pub provenance: Provenance,
    /// The branches, as they stand in the admittance matrix.
    pub branches: Vec<Branch>,
    /// What was asked for.
    pub options: ShortCircuitOptions,
    /// The nominal voltage of every row in kV.
    pub vn_kv: Vec<f64>,
    /// Rows at which a machine prescribes the factor for the peak current
    /// of a fault there (a doubly-fed asynchronous generator).
    pub peak_factor: Vec<Option<f64>>,
    /// For every three-winding transformer, the positions in `branches` of
    /// its parts at the high-, medium- and low-voltage side.
    pub(crate) trafo3w_parts: Vec<Option<[Option<usize>; 3]>>,
}

/// An impedance to earth that feeds the fault, and the one that takes its
/// place for the peak current where the standard gives a fictitious
/// resistance.
struct Feed {
    element: ElementRef,
    row: usize,
    z: Complex64,
    for_peak: Option<Complex64>,
}

/// `|z|` split by `R/X`.
pub(crate) fn with_ratio(magnitude: f64, r_over_x: f64) -> Complex64 {
    let x = magnitude / 1.0_f64.hypot(r_over_x);
    Complex64::new(r_over_x * x, x)
}

/// Compiles `net` for faults by IEC 60909-0:2016, as pandapower 3.5.6
/// computes them.
///
/// Network feeders, synchronous generators, asynchronous machines and
/// doubly-fed generators feed a fault through their impedances; full-size
/// converters as sources of current, and for the highest currents only, as
/// in pandapower. Loads, shunts, the capacitances of lines, the magnetising
/// branches of transformers and ward equivalents are left out: the standard
/// neglects them in the positive-sequence system. Every generator supplies
/// the part of the network it is in.
///
/// For a fault to earth the zero-sequence network is compiled too, with
/// pandapower's conventions (ADR-0009): external grids by `x0x` and
/// `r0x0`, lines by `r0`, `x0` and `c0`, two-winding transformers by vector
/// group and neutral impedance, `K_T` on their zero-sequence impedance as
/// on the positive-sequence one, generators as `(1 + j) 1000 Un^2` ohm to
/// earth.
///
/// # Errors
///
/// Data that is missing for a source in service, named; a power station
/// unit; for a fault to earth, zero-sequence data missing, a three-winding
/// transformer, an impedance element or the vector group `Yzn`; whatever
/// [`compile`](crate::compile) reports for the network itself.
pub fn compile_short_circuit(
    net: &Network,
    options: &ShortCircuitOptions,
) -> Result<ShortCircuit, CompileError> {
    net.validate().map_err(CompileError::Invalid)?;
    if !(net.sn_mva.is_finite() && net.sn_mva > 0.0 && net.f_hz.is_finite() && net.f_hz > 0.0) {
        return Err(CompileError::BadBase {
            sn_mva: net.sn_mva,
            f_hz: net.f_hz,
        });
    }
    let fault = options.fault;
    let sn = net.sn_mva;
    let topology = topology::topology(net, true)?;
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
        fault_model: elements::FaultModel::IEC,
    };
    let assembled = assemble(net, &topology, &mut rows)?;
    let trafo3w_parts = assembled
        .trafo3w_parts
        .iter()
        .map(|parts| parts.map(|(positions, _)| positions))
        .collect();
    let branches = assembled.branches;

    // What feeds a fault.
    let mut feeds: Vec<Feed> = Vec::new();
    let mut current_sources: Vec<CurrentSource> = Vec::new();
    let mut peak_factor: Vec<Option<f64>> = vec![None; n];
    let needed = |value: f64, element: ElementRef, column: &'static str| {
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
    };
    let ratio = |value: f64, element: ElementRef, column: &'static str| {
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
    };

    // Network feeders: Z_Q = c Un^2 / S"kQ (IEC 60909-0, equation 4).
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
        rows.provenance.at_row[row].push(element);
        feeds.push(Feed {
            element,
            row,
            z: with_ratio(fault.c(vn) * sn / power, r_over_x),
            for_peak: None,
        });
    }

    // Synchronous generators: Z_GK = K_G (R_G + j X"d) (equations 17, 18).
    for i in 0..net.gens.len() {
        let t = &net.gens;
        let element = ElementRef::new(Kind::Gen, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        if !t.power_station_trafo[i].is_nan() {
            return Err(CompileError::Unsupported {
                element,
                what: "a power station unit (power_station_trafo) in a short-circuit calculation",
            });
        }
        let rated_kv = needed(t.vn_kv[i], element, "vn_kv")?;
        let rated_mva = needed(t.sn_mva[i], element, "sn_mva")?;
        let xdss = needed(t.xdss_pu[i], element, "xdss_pu")?;
        let rdss_ohm = ratio(t.rdss_ohm[i], element, "rdss_ohm")?;
        let cos_phi = finite(t.cos_phi[i], element, "cos_phi")?;
        if !(0.0..=1.0).contains(&cos_phi) {
            return Err(CompileError::BadValue {
                element,
                column: "cos_phi",
                problem: "has to be between 0 and 1",
            });
        }
        let regulation = if t.pg_percent[i].is_nan() {
            0.0
        } else {
            t.pg_percent[i] / 100.0
        };
        if !(regulation.is_finite() && regulation > -1.0) {
            return Err(CompileError::BadValue {
                element,
                column: "pg_percent",
                problem: "has to be a range of the voltage regulation, above -100",
            });
        }
        let x_ohm = xdss * rated_kv * rated_kv / rated_mva;
        let sin_phi = (1.0 - cos_phi * cos_phi).sqrt();
        let k_g = vn / (rated_kv * (1.0 + regulation)) * fault.c_max(vn) / (1.0 + xdss * sin_phi);
        // The fictitious resistance for the peak current (6.6.1).
        let fictitious = if rated_kv <= 1.0 {
            0.15
        } else if rated_mva < 100.0 {
            0.07
        } else {
            0.05
        } * x_ohm;
        let per_unit = k_g * sn / (vn * vn);
        rows.provenance.at_row[row].push(element);
        feeds.push(Feed {
            element,
            row,
            z: Complex64::new(rdss_ohm, x_ohm) * per_unit,
            for_peak: Some(Complex64::new(fictitious, x_ohm) * per_unit),
        });
    }

    // Asynchronous motors, for the highest currents: Z_M = Un^2 / (I_LR/I_r S_r) (equation 26).
    for i in 0..net.motors.len() {
        let t = &net.motors;
        let element = ElementRef::new(Kind::Motor, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        if !fault.maximum {
            continue;
        }
        let rated_kv = needed(t.vn_kv[i], element, "vn_kv")?;
        let locked = needed(t.lrc_pu[i], element, "lrc_pu")?;
        let efficiency = needed(t.efficiency_n_percent[i], element, "efficiency_n_percent")?;
        let cos_phi = needed(t.cos_phi_n[i], element, "cos_phi_n")?;
        let r_over_x = ratio(t.rx[i], element, "rx")?;
        let mechanical = needed(t.pn_mech_mw[i], element, "pn_mech_mw")?;
        let rated_mva = mechanical / (efficiency / 100.0 * cos_phi);
        let z_ohm = rated_kv * rated_kv / (locked * rated_mva);
        rows.provenance.at_row[row].push(element);
        feeds.push(Feed {
            element,
            row,
            z: with_ratio(z_ohm * sn / (vn * vn), r_over_x),
            for_peak: None,
        });
    }

    // Static generators, by what they are.
    for i in 0..net.sgens.len() {
        let t = &net.sgens;
        let element = ElementRef::new(Kind::Sgen, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        match t.generator_type[i].as_deref() {
            Some("async") => {
                let rated_mva = needed(t.sn_mva[i], element, "sn_mva")?;
                let locked = needed(t.lrc_pu[i], element, "lrc_pu")?;
                let r_over_x = ratio(t.rx[i], element, "rx")?;
                rows.provenance.at_row[row].push(element);
                feeds.push(Feed {
                    element,
                    row,
                    z: with_ratio(sn / (locked * rated_mva), r_over_x),
                    for_peak: None,
                });
            }
            // Z_WD = sqrt(2) kappa_WD Un / (sqrt(3) i_WDmax) (equation 28)
            Some("async_doubly_fed") => {
                let kappa = needed(t.kappa[i], element, "kappa")?;
                if !(1.0..=2.0).contains(&kappa) {
                    return Err(CompileError::BadValue {
                        element,
                        column: "kappa",
                        problem: "has to be a factor of the peak current, between 1 and 2",
                    });
                }
                let highest = needed(t.max_ik_ka[i], element, "max_ik_ka")?;
                let r_over_x = ratio(t.rx[i], element, "rx")?;
                let z_ohm = 2.0_f64.sqrt() * kappa * vn / (3.0_f64.sqrt() * highest);
                rows.provenance.at_row[row].push(element);
                feeds.push(Feed {
                    element,
                    row,
                    z: with_ratio(z_ohm * sn / (vn * vn), r_over_x),
                    for_peak: None,
                });
                peak_factor[row] = Some(kappa);
            }
            // A full-size converter: a source of the current k I_r, counted
            // for the highest currents only, as in pandapower.
            None | Some("" | "current_source") => {
                if !(t.current_source[i] && fault.maximum) {
                    continue;
                }
                let rated_mva = needed(t.sn_mva[i], element, "sn_mva")?;
                let k = ratio(t.k[i], element, "k")?;
                rows.provenance.at_row[row].push(element);
                // beyond 1e100 p.u. the results would not be finite
                let current = rated_mva / sn * k;
                if current.is_nan() || current >= 1e100 {
                    return Err(CompileError::BadValue {
                        element,
                        column: "k",
                        problem: "gives a current that is not usable",
                    });
                }
                let angle = match options.kind {
                    FaultKind::ThreePhase => (!t.current_angle_degree[i].is_nan())
                        .then(|| t.current_angle_degree[i].to_radians()),
                    // in an unbalanced fault pandapower adds the currents of
                    // all converters in phase, whatever their angle
                    FaultKind::LineToLine | FaultKind::LineToEarth => Some(0.0),
                };
                current_sources.push(CurrentSource {
                    row,
                    magnitude: rated_mva / sn * k,
                    angle,
                });
            }
            Some(_) => {
                return Err(CompileError::BadValue {
                    element,
                    column: "generator_type",
                    problem: "has to be \"current_source\", \"async\" or \"async_doubly_fed\"",
                });
            }
        }
    }

    // What a converter station of a DC line feeds into a fault is not
    // modelled, and leaving it out would not show.
    for i in 0..net.dclines.len() {
        if net.dclines.in_service[i] {
            return Err(CompileError::Unsupported {
                element: ElementRef::new(Kind::Dcline, net.dclines.index[i]),
                what: "a DC line in a short-circuit calculation",
            });
        }
    }

    // The two matrices: the network as it is, and at the equivalent
    // frequency of method C, where every reactance is scaled.
    let scale = equivalent_frequency_ratio(net.f_hz);
    let at_equivalent_frequency = |z: Complex64| Complex64::new(z.re, z.im * scale);
    let mut triplets = Vec::with_capacity(4 * branches.len() + n);
    let mut scaled = Vec::with_capacity(4 * branches.len() + n);
    for row in 0..n {
        // a diagonal entry for every row
        triplets.push((row, row, Complex64::ZERO));
        scaled.push((row, row, Complex64::ZERO));
    }
    for branch in &branches {
        let (f, t) = (branch.from, branch.to);
        triplets.extend([
            (f, f, branch.y[0]),
            (f, t, branch.y[1]),
            (t, f, branch.y[2]),
            (t, t, branch.y[3]),
        ]);
        // series impedance in either direction and what goes to earth
        let tap = Complex64::from_polar(branch.ratio, branch.shift);
        let series = [-branch.y[1] * tap.conj(), -branch.y[2] * tap];
        let earth = [
            branch.y[0] * branch.ratio * branch.ratio - series[0],
            branch.y[3] - series[1],
        ];
        let series = series.map(|y| at_equivalent_frequency(y.inv()).inv());
        scaled.extend([
            (f, f, (series[0] + earth[0]) / (branch.ratio * branch.ratio)),
            (f, t, -series[0] / tap.conj()),
            (t, f, -series[1] / tap),
            (t, t, series[1] + earth[1]),
        ]);
    }
    for feed in &feeds {
        // values so large or so small that the impedance is none
        let usable = |z: Complex64| z.re.is_finite() && z.im.is_finite() && z != Complex64::ZERO;
        let scaled_z = at_equivalent_frequency(feed.for_peak.unwrap_or(feed.z));
        if !(usable(feed.z) && usable(feed.z.inv()) && usable(scaled_z) && usable(scaled_z.inv())) {
            return Err(CompileError::BadValue {
                element: feed.element,
                column: "bus",
                problem: "has a source whose short-circuit data give no usable impedance: check its rated values",
            });
        }
        triplets.push((feed.row, feed.row, feed.z.inv()));
        scaled.push((
            feed.row,
            feed.row,
            at_equivalent_frequency(feed.for_peak.unwrap_or(feed.z)).inv(),
        ));
    }
    let zero_sequence = match options.kind {
        FaultKind::LineToEarth => Some(crate::zero_sequence::zero_sequence(
            net,
            &topology,
            &rows,
            n,
            &crate::zero_sequence::Conventions {
                fault,
                correct_transformers: true,
                as_pandapower: true,
                voltage_factor: None,
            },
        )?),
        FaultKind::ThreePhase | FaultKind::LineToLine => None,
    };
    let fault_z = Complex64::new(options.r_fault_ohm, options.x_fault_ohm);
    let problem = FaultProblem {
        base_mva: sn,
        ybus: CscMatrix::from_triplets(n, n, &triplets),
        ybus_equivalent_frequency: CscMatrix::from_triplets(n, n, &scaled),
        frequency_ratio: scale,
        voltage_factor: vn_kv.iter().map(|&vn| fault.c(vn)).collect(),
        fault_impedance: vn_kv.iter().map(|&vn| fault_z * sn / (vn * vn)).collect(),
        current_sources,
        zero_sequence,
    };
    Ok(ShortCircuit {
        problem,
        provenance,
        branches,
        options: *options,
        vn_kv,
        peak_factor,
        trafo3w_parts,
    })
}

/// `fc / f` of method C: 20 Hz at 50 Hz, 24 Hz at 60 Hz (IEC 60909-0, 8.1.2).
fn equivalent_frequency_ratio(_f_hz: f64) -> f64 {
    0.4
}

/// How the factor for the peak current is found (IEC 60909-0, 8.1).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PeakMethod {
    /// From `R/X` of the impedance at the fault: exact in a radial network.
    Radial,
    /// Method B for meshed networks: 1.15 times the radial factor, not
    /// above 1.8 at low voltage and 2.0 elsewhere.
    MeshedB,
    /// Method C: from `R/X` at the equivalent frequency.
    EquivalentFrequency,
}

/// Which currents are written besides the initial one.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Currents {
    /// How the factor of the peak current is found, which the thermal
    /// current needs too.
    pub method: PeakMethod,
    /// Whether the peak current `ip` is written.
    pub peak: bool,
    /// The thermal equivalent current `Ith` for a fault of this duration in
    /// seconds.
    pub thermal_s: Option<f64>,
}

/// The values of a fault that the result tables are written from: what the
/// solve layer found, copied by whoever calls both, since this crate does
/// not depend on that one.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FaultValues {
    /// Impedance at the fault, the fault's own included, per unit.
    pub impedance: Complex64,
    /// Current driven by the equivalent voltage source, per unit.
    pub from_voltage_source: Complex64,
    /// Current added by the current sources, per unit.
    pub from_current_sources: Complex64,
    /// `R/X` by method C.
    pub r_over_x_equivalent_frequency: f64,
    /// For a fault to earth: the zero-sequence impedance at the fault, the
    /// fault's own included, per unit; infinite where there is no path to
    /// earth.
    pub impedance_zero: Option<Complex64>,
}

impl ShortCircuit {
    /// The rows to fault for results at `buses`, each once, in ascending
    /// order. Buses without a row (out of service, not supplied) have none.
    pub fn rows_of(&self, buses: &[i64]) -> Vec<usize> {
        let mut rows: Vec<usize> = buses
            .iter()
            .filter_map(|&bus| self.provenance.row_of_bus(bus))
            .collect();
        rows.sort_unstable();
        rows.dedup();
        rows
    }

    /// `res_bus_sc`, pandapower's table of fault currents, for `buses`.
    /// `at_row` gives the fault at a row; a bus whose row it does not know,
    /// or that has none, holds NaN.
    ///
    /// - Three-phase faults: `ikss_ka`, `skss_mw`, `ip_ka` and `ith_ka` if
    ///   asked for, `rk_ohm`, `xk_ohm`.
    /// - Line-to-line faults, the same: `Ik2 = c Un / |2 (Z1 + Zf)|`, the
    ///   fault impedance in both sequences as pandapower has it;
    ///   `skss_mw = Un Ik2 / sqrt(3)`; `ip` and `ith` by the formulas of the
    ///   three-phase fault.
    /// - Line-to-earth faults: `ikss_ka`, `rk0_ohm`, `xk0_ohm`, `ip_ka` and
    ///   `ith_ka` if asked for but NaN, `rk_ohm`, `xk_ohm`:
    ///   `Ik1 = sqrt(3) c Un / |2 (Z1 + Zf) + Z0 + Zf|`, none where the
    ///   zero sequence has no path to earth.
    ///
    /// As in pandapower, what current sources add is added by magnitude,
    /// the same for every kind of fault, and it adds to the peak current
    /// without the peak factor.
    pub fn bus_results(
        &self,
        net: &Network,
        buses: &[i64],
        at_row: &dyn Fn(usize) -> Option<FaultValues>,
        currents: &Currents,
    ) -> crate::ResultTable {
        let kind = self.options.kind;
        let mut columns = vec!["ikss_ka"];
        match kind {
            FaultKind::ThreePhase | FaultKind::LineToLine => columns.push("skss_mw"),
            FaultKind::LineToEarth => columns.extend(["rk0_ohm", "xk0_ohm"]),
        }
        if currents.peak {
            columns.push("ip_ka");
        }
        if currents.thermal_s.is_some() {
            columns.push("ith_ka");
        }
        columns.extend(["rk_ohm", "xk_ohm"]);
        let mut table = crate::ResultTable::with_columns("res_bus_sc", buses, &columns);
        let sn = net.sn_mva;
        let sqrt3 = 3.0_f64.sqrt();
        for (k, &bus) in buses.iter().enumerate() {
            let Some(row) = self.provenance.row_of_bus(bus) else {
                continue;
            };
            let Some(fault) = at_row(row) else { continue };
            let vn = self.vn_kv[row];
            let base_ka = sn / (sqrt3 * vn);
            let base_z = vn * vn / sn;
            let z = fault.impedance;
            let c = self.problem.voltage_factor[row];
            // the current the equivalent voltage source drives, in per unit
            // of the current base
            let driven = match kind {
                FaultKind::ThreePhase => fault.from_voltage_source.norm(),
                FaultKind::LineToLine => sqrt3 * c / (2.0 * z).norm(),
                FaultKind::LineToEarth => {
                    let z0 = fault
                        .impedance_zero
                        .unwrap_or(Complex64::new(f64::NAN, f64::NAN));
                    3.0 * c / (2.0 * z + z0).norm()
                }
            };
            let first = driven * base_ka;
            let second = fault.from_current_sources.norm() * base_ka;
            let initial = first + second;
            let mut values = vec![initial];
            match kind {
                FaultKind::ThreePhase => values.push(sqrt3 * initial * vn),
                FaultKind::LineToLine => values.push(initial * vn / sqrt3),
                FaultKind::LineToEarth => {
                    let z0 = fault
                        .impedance_zero
                        .unwrap_or(Complex64::new(f64::NAN, f64::NAN));
                    values.extend([z0.re * base_z, z0.im * base_z]);
                }
            }
            let factor = self.peak_factor_at(row, &fault, currents.method);
            let earth = kind == FaultKind::LineToEarth;
            if currents.peak {
                values.push(if earth {
                    f64::NAN
                } else {
                    2.0_f64.sqrt() * (factor * first + second)
                });
            }
            if let Some(duration) = currents.thermal_s {
                values.push(if earth {
                    f64::NAN
                } else {
                    initial * (thermal_m(factor, net.f_hz, duration) + 1.0).sqrt()
                });
            }
            values.extend([z.re * base_z, z.im * base_z]);
            table.set(k, &values);
        }
        table
    }
}

/// The factor `m` for the heat of the decaying component of the current
/// (IEC 60909-0, equation 105), from the peak factor, the frequency and the
/// duration of the fault. `n` is 1 far from generators.
fn thermal_m(peak_factor: f64, f_hz: f64, duration_s: f64) -> f64 {
    if peak_factor > 1.99 {
        return 0.0;
    }
    let x = 2.0 * f_hz * duration_s * (peak_factor - 1.0).ln();
    ((2.0 * x).exp() - 1.0) / x
}

/// The columns of `res_line_sc`.
fn line_columns(currents: &Currents) -> Vec<&'static str> {
    let mut columns = vec![
        "ikss_ka",
        "ikss_from_ka",
        "ikss_from_degree",
        "ikss_to_ka",
        "ikss_to_degree",
        "p_from_mw",
        "q_from_mvar",
        "p_to_mw",
        "q_to_mvar",
        "vm_from_pu",
        "va_from_degree",
        "vm_to_pu",
        "va_to_degree",
    ];
    if currents.peak {
        columns.push("ip_ka");
    }
    if currents.thermal_s.is_some() {
        columns.push("ith_ka");
    }
    columns
}

const TRAFO_COLUMNS: [&str; 12] = [
    "ikss_hv_ka",
    "ikss_hv_degree",
    "ikss_lv_ka",
    "ikss_lv_degree",
    "p_hv_mw",
    "q_hv_mvar",
    "p_lv_mw",
    "q_lv_mvar",
    "vm_hv_pu",
    "va_hv_degree",
    "vm_lv_pu",
    "va_lv_degree",
];

const TRAFO3W_COLUMNS: [&str; 3] = ["ikss_hv_ka", "ikss_mv_ka", "ikss_lv_ka"];

impl BranchResults {
    /// The tables of a fault at a bus that has no voltage: nothing flows
    /// that could be written, every row is NaN.
    pub fn without_fault(net: &Network, currents: &Currents) -> Self {
        let table = |name, index: &[i64], columns: &[&'static str]| {
            crate::ResultTable::with_columns(name, index, columns)
        };
        Self {
            lines: table("res_line_sc", &net.lines.index, &line_columns(currents)),
            trafos: table("res_trafo_sc", &net.trafos.index, &TRAFO_COLUMNS),
            trafo3ws: table("res_trafo3w_sc", &net.trafo3ws.index, &TRAFO3W_COLUMNS),
        }
    }
}

/// A fault at one row, with what is needed for the currents in the branches.
#[derive(Debug, Clone, Copy)]
pub struct BranchFault<'a> {
    /// The row of the fault.
    pub row: usize,
    /// The currents at the fault.
    pub values: FaultValues,
    /// The column of the impedance matrix for the row, per unit.
    pub transfer: &'a [Complex64],
    /// The voltages the current sources alone raise at every row, per unit.
    pub source_voltages: &'a [Complex64],
}

/// `res_line_sc`, `res_trafo_sc` and `res_trafo3w_sc` for one fault.
#[derive(Debug, Clone, PartialEq)]
pub struct BranchResults {
    /// Currents, powers and voltages at both ends of every line.
    pub lines: crate::ResultTable,
    /// The same at both sides of every transformer.
    pub trafos: crate::ResultTable,
    /// The currents at the three sides of every three-winding transformer.
    pub trafo3ws: crate::ResultTable,
}

impl ShortCircuit {
    /// The factor of the peak current for a fault at `row`.
    fn peak_factor_at(&self, row: usize, fault: &FaultValues, method: PeakMethod) -> f64 {
        let kappa = |r_over_x: f64| 1.02 + 0.98 * (-3.0 * r_over_x).exp();
        let z = fault.impedance;
        self.peak_factor[row].unwrap_or_else(|| match method {
            PeakMethod::Radial => kappa(z.re / z.im),
            PeakMethod::MeshedB => {
                let highest = if self.vn_kv[row] < 1.0 { 1.8 } else { 2.0 };
                (1.15 * kappa(z.re / z.im)).clamp(1.0, highest)
            }
            PeakMethod::EquivalentFrequency => kappa(fault.r_over_x_equivalent_frequency),
        })
    }

    /// What flows in the branches during one three-phase fault. For a
    /// network compiled for another kind of fault the values would be
    /// those of a three-phase fault: callers refuse to ask (pandapower's
    /// own branch results for unbalanced faults are marked beta).
    ///
    /// The currents are those the fault draws through the passive network,
    /// with what the current sources feed in superposed. Voltages and
    /// powers are written only if every branch has its nominal ratio:
    /// otherwise the one voltage factor of the method does not describe
    /// the voltages before the fault, and pandapower leaves them out too.
    ///
    /// A branch that is not part of the network that was solved (out of
    /// service, open at both ends, in a part without supply) holds NaN.
    ///
    /// # Panics
    ///
    /// Panics if `transfer` or `source_voltages` of the fault do not have
    /// one entry per row of the problem.
    pub fn branch_results(
        &self,
        net: &Network,
        fault: &BranchFault<'_>,
        currents: &Currents,
    ) -> BranchResults {
        assert_eq!(
            fault.transfer.len(),
            self.problem.n_bus(),
            "one entry per row"
        );
        assert_eq!(
            fault.source_voltages.len(),
            self.problem.n_bus(),
            "one entry per row"
        );
        let sn = net.sn_mva;
        let sqrt3 = 3.0_f64.sqrt();
        let n = self.problem.n_bus();
        // What the equivalent voltage source drives, and what the current
        // sources add: the peak factor applies to the first only.
        let (first, second) = (
            fault.values.from_voltage_source,
            fault.values.from_current_sources,
        );
        let small = |v: Complex64| if v.norm() < 1e-10 { Complex64::ZERO } else { v };
        let v1: Vec<Complex64> = fault.transfer.iter().map(|&z| small(-z * first)).collect();
        let v2: Vec<Complex64> = (0..n)
            .map(|row| small(fault.source_voltages[row] - fault.transfer[row] * second))
            .collect();
        let c = self.problem.voltage_factor[fault.row];
        let nominal = self.branches.iter().all(|branch| branch.ratio == 1.0);
        let voltage = |row: usize| small(c + v1[row]) + v2[row];
        let factor = self.peak_factor_at(fault.row, &fault.values, currents.method);
        let m = currents
            .thermal_s
            .map(|duration| thermal_m(factor, net.f_hz, duration));
        let position: HashMap<ElementRef, usize> = self
            .branches
            .iter()
            .enumerate()
            .map(|(k, branch)| (branch.element, k))
            .collect();
        // Both ends of a branch: current of each part in per unit, and the row.
        let ends = |branch: &Branch| {
            let (f, t) = (branch.from, branch.to);
            let through = |v: &[Complex64]| {
                [
                    small(branch.y[0] * v[f] + branch.y[1] * v[t]),
                    small(branch.y[2] * v[f] + branch.y[3] * v[t]),
                ]
            };
            (through(&v1), through(&v2), [f, t])
        };
        let ka = |row: usize| sn / (sqrt3 * self.vn_kv[row]);
        let degrees = |z: Complex64| z.arg().to_degrees();

        let line_columns = line_columns(currents);
        // currents, then powers and voltages, of the two ends
        let two_ends = |branch: &Branch| {
            let (i1, i2, rows) = ends(branch);
            let mut values = Vec::with_capacity(12);
            let mut rest = Vec::with_capacity(8);
            for side in 0..2 {
                let current = i1[side] + i2[side];
                values.extend([current.norm() * ka(rows[side]), degrees(current)]);
                if nominal {
                    let v = voltage(rows[side]);
                    let s = v * current.conj() * sn;
                    rest.push([s.re, s.im, v.norm(), degrees(v)]);
                } else {
                    rest.push([f64::NAN; 4]);
                }
            }
            values.extend([rest[0][0], rest[0][1], rest[1][0], rest[1][1]]);
            values.extend([rest[0][2], rest[0][3], rest[1][2], rest[1][3]]);
            let peak = (0..2)
                .map(|side| 2.0_f64.sqrt() * (i1[side] * factor + i2[side]).norm() * ka(rows[side]))
                .fold(0.0, f64::max);
            (values, peak)
        };

        let mut lines =
            crate::ResultTable::with_columns("res_line_sc", &net.lines.index, &line_columns);
        for i in 0..net.lines.len() {
            let element = ElementRef::new(Kind::Line, net.lines.index[i]);
            let Some(&k) = position.get(&element) else {
                continue;
            };
            let (ends, peak) = two_ends(&self.branches[k]);
            let largest = ends[0].max(ends[2]);
            let mut values = vec![largest];
            values.extend(ends);
            if currents.peak {
                values.push(peak);
            }
            if let Some(m) = m {
                values.push(largest * (m + 1.0).sqrt());
            }
            lines.set(i, &values);
        }

        let mut trafos =
            crate::ResultTable::with_columns("res_trafo_sc", &net.trafos.index, &TRAFO_COLUMNS);
        for i in 0..net.trafos.len() {
            let element = ElementRef::new(Kind::Trafo, net.trafos.index[i]);
            let Some(&k) = position.get(&element) else {
                continue;
            };
            trafos.set(i, &two_ends(&self.branches[k]).0);
        }

        let mut trafo3ws = crate::ResultTable::with_columns(
            "res_trafo3w_sc",
            &net.trafo3ws.index,
            &TRAFO3W_COLUMNS,
        );
        for i in 0..net.trafo3ws.len() {
            let Some(parts) = self.trafo3w_parts[i] else {
                continue;
            };
            // a side at a bus out of service is not part of the network
            let mut values = [f64::NAN; 3];
            for (side, part) in parts.iter().enumerate() {
                let Some(k) = *part else { continue };
                let (i1, i2, rows) = ends(&self.branches[k]);
                // the high-voltage side is the from end of its part, the
                // others the to end of theirs
                let end = usize::from(side != 0);
                values[side] = (i1[end] + i2[end]).norm() * ka(rows[end]);
            }
            trafo3ws.set(i, &values);
        }
        BranchResults {
            lines,
            trafos,
            trafo3ws,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn voltage_and_correction_factors_are_the_standards() {
        let ten = Fault {
            maximum: true,
            lv_tolerance_percent: 10,
            correct_transformers_at_minimum: false,
        };
        let six = Fault {
            maximum: false,
            lv_tolerance_percent: 6,
            correct_transformers_at_minimum: false,
        };
        // IEC 60909-0, table 1
        assert_eq!((ten.c(20.0), ten.c(0.4)), (1.1, 1.1));
        assert_eq!((six.c(20.0), six.c(0.4)), (1.0, 0.95));
        assert_eq!((six.c_max(0.4), ten.c_min(0.4)), (1.05, 0.9));
        // K_T = 0.95 c_max / (1 + 0.6 x_T): a transformer of 12 % with 0.5 % losses
        let x = (0.12_f64 * 0.12 - 0.005 * 0.005).sqrt();
        let expected = 0.95 * 1.1 / (1.0 + 0.6 * x);
        assert!((ten.transformer_correction(12.0, 0.5, 20.0) - expected).abs() < 1e-15);
        // none for the lowest currents, unless asked for; then with c_max
        assert_eq!(six.transformer_correction(12.0, 0.5, 20.0), 1.0);
        let corrected = Fault {
            correct_transformers_at_minimum: true,
            ..six
        };
        assert!((corrected.transformer_correction(12.0, 0.5, 20.0) - expected).abs() < 1e-15);
        assert!(
            (corrected.transformer_correction(12.0, 0.5, 0.4) - expected * 1.05 / 1.1).abs()
                < 1e-15
        );
        // m of a fault of one second at a peak factor of 1.8 and 50 Hz
        // (IEC 60909-0, figure 18, reads about 0.05)
        let m = thermal_m(1.8, 50.0, 1.0);
        assert!((0.04..0.06).contains(&m), "{m}");
        assert_eq!(thermal_m(1.995, 50.0, 1.0), 0.0);
    }
}

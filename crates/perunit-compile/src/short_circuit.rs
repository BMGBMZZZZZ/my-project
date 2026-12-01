//! The network as IEC 60909-0:2016 sees it for a three-phase fault.
//!
//! The method of the equivalent voltage source at the fault location: every
//! source is short-circuited behind its impedance, the network is passive,
//! and one voltage `c Un / sqrt(3)` at the fault drives the current. What
//! the compile layer hands on is therefore an admittance matrix that holds
//! the sources' impedances, and the voltage factor `c` of every row.

/// Which currents are asked for, and what that says about the network.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Fault {
    /// The highest currents (`case="max"`); otherwise the lowest.
    pub maximum: bool,
    /// The tolerance of the voltage in low-voltage systems, 6 or 10 percent,
    /// which decides their voltage factor (IEC 60909-0, table 1).
    pub lv_tolerance_percent: u8,
}

impl Fault {
    /// The voltage factor for the highest currents at a nominal voltage.
    pub fn c_max(&self, vn_kv: f64) -> f64 {
        if vn_kv < 1.0 && self.lv_tolerance_percent == 6 {
            1.05
        } else {
            1.1
        }
    }

    /// The voltage factor for the lowest currents at a nominal voltage.
    pub fn c_min(&self, vn_kv: f64) -> f64 {
        match (vn_kv < 1.0, self.lv_tolerance_percent) {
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
    /// system at its low-voltage side. 1 for the lowest currents, as in
    /// pandapower.
    pub fn transformer_correction(&self, vk_percent: f64, vkr_percent: f64, vn_lv_kv: f64) -> f64 {
        if !self.maximum {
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

/// What a short-circuit calculation is asked for.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ShortCircuitOptions {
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
            fault: Fault {
                maximum: true,
                lv_tolerance_percent: 10,
            },
            r_fault_ohm: 0.0,
            x_fault_ohm: 0.0,
        }
    }
}

/// A network compiled for three-phase faults.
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
}

/// An impedance to earth that feeds the fault, and the one that takes its
/// place for the peak current where the standard gives a fictitious
/// resistance.
struct Feed {
    row: usize,
    z: Complex64,
    for_peak: Option<Complex64>,
}

/// `|z|` split by `R/X`.
fn with_ratio(magnitude: f64, r_over_x: f64) -> Complex64 {
    let x = magnitude / (1.0 + r_over_x * r_over_x).sqrt();
    Complex64::new(r_over_x * x, x)
}

/// Compiles `net` for three-phase faults by IEC 60909-0:2016.
///
/// Network feeders, synchronous generators, asynchronous machines and
/// doubly-fed generators feed a fault through their impedances; full-size
/// converters as sources of current, and for the highest currents only, as
/// in pandapower. Loads, shunts, the capacitances of lines, the magnetising
/// branches of transformers and ward equivalents are left out: the standard
/// neglects them in the positive-sequence system. Every generator supplies
/// the part of the network it is in.
///
/// # Errors
///
/// Data that is missing for a source in service, named; a power station
/// unit; whatever [`compile`](crate::compile) reports for the network
/// itself.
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
        return Err(CompileError::NoReference);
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
    };
    let branches = assemble(net, &topology, &mut rows)?.branches;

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
                    row,
                    z: with_ratio(sn / (locked * rated_mva), r_over_x),
                    for_peak: None,
                });
            }
            // Z_WD = sqrt(2) kappa_WD Un / (sqrt(3) i_WDmax) (equation 28)
            Some("async_doubly_fed") => {
                let kappa = needed(t.kappa[i], element, "kappa")?;
                let highest = needed(t.max_ik_ka[i], element, "max_ik_ka")?;
                let r_over_x = ratio(t.rx[i], element, "rx")?;
                let z_ohm = 2.0_f64.sqrt() * kappa * vn / (3.0_f64.sqrt() * highest);
                rows.provenance.at_row[row].push(element);
                feeds.push(Feed {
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
                current_sources.push(CurrentSource {
                    row,
                    magnitude: rated_mva / sn * k,
                    angle: (!t.current_angle_degree[i].is_nan())
                        .then(|| t.current_angle_degree[i].to_radians()),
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
        if feed.z == Complex64::ZERO {
            return Err(CompileError::ZeroImpedance {
                element: *rows.provenance.at_row[feed.row]
                    .first()
                    .expect("a feed is recorded at its row"),
            });
        }
        triplets.push((feed.row, feed.row, feed.z.inv()));
        scaled.push((
            feed.row,
            feed.row,
            at_equivalent_frequency(feed.for_peak.unwrap_or(feed.z)).inv(),
        ));
    }
    let fault_z = Complex64::new(options.r_fault_ohm, options.x_fault_ohm);
    let problem = FaultProblem {
        base_mva: sn,
        ybus: CscMatrix::from_triplets(n, n, &triplets),
        ybus_equivalent_frequency: CscMatrix::from_triplets(n, n, &scaled),
        frequency_ratio: scale,
        voltage_factor: vn_kv.iter().map(|&vn| fault.c(vn)).collect(),
        fault_impedance: vn_kv.iter().map(|&vn| fault_z * sn / (vn * vn)).collect(),
        current_sources,
    };
    Ok(ShortCircuit {
        problem,
        provenance,
        branches,
        options: *options,
        vn_kv,
        peak_factor,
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

    /// `res_bus_sc`, pandapower's table of fault currents, for `buses`:
    /// `ikss_ka`, `skss_mw`, `ip_ka` and `ith_ka` if asked for, `rk_ohm`,
    /// `xk_ohm`. `at_row` gives the fault at a row; a bus whose row it does
    /// not know, or that has none, holds NaN.
    ///
    /// As in pandapower, what current sources add is added by magnitude,
    /// and it adds to the peak current without the peak factor.
    pub fn bus_results(
        &self,
        net: &Network,
        buses: &[i64],
        at_row: &dyn Fn(usize) -> Option<FaultValues>,
        currents: &Currents,
    ) -> crate::ResultTable {
        let mut columns = vec!["ikss_ka", "skss_mw"];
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
            let first = fault.from_voltage_source.norm() * base_ka;
            let second = fault.from_current_sources.norm() * base_ka;
            let initial = first + second;
            let z = fault.impedance;
            let kappa = |r_over_x: f64| 1.02 + 0.98 * (-3.0 * r_over_x).exp();
            let factor = self.peak_factor[row].unwrap_or_else(|| match currents.method {
                PeakMethod::Radial => kappa(z.re / z.im),
                PeakMethod::MeshedB => {
                    let highest = if vn < 1.0 { 1.8 } else { 2.0 };
                    (1.15 * kappa(z.re / z.im)).clamp(1.0, highest)
                }
                PeakMethod::EquivalentFrequency => kappa(fault.r_over_x_equivalent_frequency),
            });
            let mut values = vec![initial, sqrt3 * initial * vn];
            if currents.peak {
                values.push(2.0_f64.sqrt() * (factor * first + second));
            }
            if let Some(duration) = currents.thermal_s {
                // m of IEC 60909-0, equation 105; n = 1 far from generators
                let m = if factor > 1.99 {
                    0.0
                } else {
                    let ln = (factor - 1.0).ln();
                    let x = 2.0 * net.f_hz * duration * ln;
                    ((2.0 * x).exp() - 1.0) / x
                };
                values.push(initial * (m + 1.0).sqrt());
            }
            let base_z = vn * vn / sn;
            values.extend([z.re * base_z, z.im * base_z]);
            table.set(k, &values);
        }
        table
    }
}

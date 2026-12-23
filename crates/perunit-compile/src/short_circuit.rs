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

/// Which of the networks of one calculation.
///
/// The correction factors of a power station unit (a generator with its
/// unit transformer) depend on where the fault is, so a network with such
/// units is not one network for every fault: there is one for the faults
/// outside the units, and one for each bus at which the generator of a unit
/// is. A network without units has the first only. Whoever compiles asks
/// for one of them; [`ShortCircuit::variants_of`] says which ones the
/// faults at given buses need, and [`ShortCircuit::rows_of`] gives a
/// compiled network the rows it serves and no others.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
pub enum Variant {
    /// For a fault anywhere but at the bus of the generator of a power
    /// station unit: the generator and the transformer of every unit have
    /// the factor of the unit, `K_S` or `K_SO`.
    #[default]
    Outside,
    /// For a fault at the bus with this label, at which the generator of a
    /// power station unit is: that generator has the factor `K_G,S` or
    /// `K_G,SO`, its transformer none, and the voltage at the fault is the
    /// rated voltage of the generator. Everything else is as for a fault
    /// outside. Buses joined by closed switches are one; a bus at which no
    /// generator of a unit is gives the network for faults outside.
    AtGenerator(i64),
}

/// What a short-circuit calculation is asked for.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ShortCircuitOptions {
    /// The currents asked for.
    pub fault: Fault,
    /// Resistance of the fault itself in ohm.
    pub r_fault_ohm: f64,
    /// Reactance of the fault itself in ohm.
    pub x_fault_ohm: f64,
    /// Which network, if the network has power station units.
    pub variant: Variant,
}

impl Default for ShortCircuitOptions {
    fn default() -> Self {
        Self {
            fault: Fault {
                maximum: true,
                lv_tolerance_percent: 10,
                correct_transformers_at_minimum: false,
            },
            r_fault_ohm: 0.0,
            x_fault_ohm: 0.0,
            variant: Variant::Outside,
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
    /// For every three-winding transformer, the positions in `branches` of
    /// its parts at the high-, medium- and low-voltage side.
    pub(crate) trafo3w_parts: Vec<Option<[Option<usize>; 3]>>,
    /// For every external grid that feeds a fault, by table position: its
    /// row and its positive-sequence impedance, per unit.
    pub(crate) feeders: Vec<Option<(usize, Complex64)>>,
    /// For every generator that feeds a fault, by table position: its row
    /// and its correction factor: `K_G`, or that of its power station unit
    /// in this network.
    pub(crate) generators: Vec<Option<(usize, f64)>>,
    /// Which of the networks of the calculation this is: the one asked
    /// for, or [`Variant::Outside`] if no generator of a power station unit
    /// is at the bus that was named. A bus is named by the first of the
    /// buses that share its row.
    pub variant: Variant,
    /// The rows at which the generator of a power station unit is,
    /// ascending, each once.
    pub(crate) unit_rows: Vec<usize>,
    /// For every two-winding transformer that is marked as the transformer
    /// of a power station unit, by table position: the factor that takes
    /// the place of `K_T` in this network.
    pub(crate) unit_trafo_factor: Vec<Option<f64>>,
    /// For every power station unit, in the order of the generators: the
    /// table position of its transformer, the label of its generator, and
    /// whether the transformer has the factor of the unit in this network
    /// (it has none in the network of a fault at the generator's bus).
    pub(crate) units: Vec<(usize, i64, bool)>,
}

impl ShortCircuit {
    /// What is said of the transformer at table position `trafo` if it has
    /// no usable impedance and is that of a power station unit: the unit is
    /// named by its generator. `None` for any other transformer.
    pub(crate) fn unusable_unit_trafo(&self, trafo: usize) -> Option<CompileError> {
        let &(_, generator, with_factor) = self
            .units
            .iter()
            .find(|(position, _, _)| *position == trafo)?;
        Some(unusable_unit_trafo(generator, with_factor))
    }
}

/// The refusal of a power station unit whose transformer has no usable
/// impedance, by the label of its generator: with the factor of the unit,
/// or in a network in which the transformer has none.
fn unusable_unit_trafo(generator: i64, with_factor: bool) -> CompileError {
    CompileError::BadValue {
        element: ElementRef::new(Kind::Gen, generator),
        column: "power_station_trafo",
        problem: if with_factor {
            "names a transformer that has no usable impedance with the correction factor of the power station unit: check the rated values of both"
        } else {
            "names a transformer that has no usable impedance in the network of a fault at the generator's bus, where it has no correction factor: check its rated values"
        },
    }
}

/// Whether an impedance or an admittance is one: finite and not zero.
fn usable(z: Complex64) -> bool {
    z.re.is_finite() && z.im.is_finite() && z != Complex64::ZERO
}

/// An impedance at the equivalent frequency of method C, at which every
/// reactance is `scale` times what it is.
fn at_equivalent_frequency(z: Complex64, scale: f64) -> Complex64 {
    Complex64::new(z.re, z.im * scale)
}

/// A branch at the equivalent frequency of method C.
struct Slowed {
    /// The series impedance of the branch from either side, per unit.
    z: [Complex64; 2],
    /// The same at the equivalent frequency.
    z_slow: [Complex64; 2],
    /// The admittances `[Yff, Yft, Ytf, Ytt]` at the equivalent frequency.
    y: [Complex64; 4],
}

impl Slowed {
    fn of(branch: &Branch, scale: f64) -> Self {
        // series impedance in either direction and what goes to earth
        let tap = Complex64::from_polar(branch.ratio, branch.shift);
        let series = [-branch.y[1] * tap.conj(), -branch.y[2] * tap];
        let earth = [
            branch.y[0] * branch.ratio * branch.ratio - series[0],
            branch.y[3] - series[1],
        ];
        let z = series.map(|y| y.inv());
        let z_slow = z.map(|z| at_equivalent_frequency(z, scale));
        let series = z_slow.map(|z| z.inv());
        Self {
            z,
            z_slow,
            y: [
                (series[0] + earth[0]) / (branch.ratio * branch.ratio),
                -series[0] / tap.conj(),
                -series[1] / tap,
                series[1] + earth[1],
            ],
        }
    }

    /// Whether the branch has an impedance at the power frequency and at
    /// the equivalent frequency: each of them and its reciprocal is finite
    /// and not zero, and so is every admittance of the two-port at either
    /// frequency. This is what both admittance matrices are made of, so
    /// that none of them holds a value that is not finite for this branch.
    fn is_usable(&self, branch: &Branch) -> bool {
        let finite = |y: &Complex64| y.re.is_finite() && y.im.is_finite();
        branch.y.iter().chain(&self.y).all(finite)
            && self
                .z
                .iter()
                .chain(&self.z_slow)
                .all(|&z| usable(z) && usable(z.inv()))
    }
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
fn with_ratio(magnitude: f64, r_over_x: f64) -> Complex64 {
    let x = magnitude / 1.0_f64.hypot(r_over_x);
    Complex64::new(r_over_x * x, x)
}

/// A value that a source in service has to have, and that has to be positive.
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

/// A value that a source in service has to have, and that is not negative.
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

/// What a fault needs to know of a synchronous generator.
struct Machine {
    /// Rated voltage `U_rG` in kV.
    rated_kv: f64,
    /// Rated power in MVA.
    rated_mva: f64,
    /// Subtransient reactance `x"d`, per unit of the rated values.
    xdss: f64,
    /// Resistance in ohm.
    rdss_ohm: f64,
    /// `sin(phi_rG)`.
    sin_phi: f64,
    /// The range of the voltage regulation `p_G`, as a fraction.
    regulation: f64,
}

/// The short-circuit data of the generator at table position `i`.
fn machine(net: &Network, i: usize) -> Result<Machine, CompileError> {
    let t = &net.gens;
    let element = ElementRef::new(Kind::Gen, t.index[i]);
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
    Ok(Machine {
        rated_kv,
        rated_mva,
        xdss,
        rdss_ohm,
        sin_phi: (1.0 - cos_phi * cos_phi).sqrt(),
        regulation,
    })
}

/// The data that the correction factors of a power station unit are made
/// of: a generator and its unit transformer.
///
/// The formulas are those of IEC 60909-0:2016 for power station units as
/// they are recalled and as pandapower 3.5.6 has them; they were not
/// checked against the text of the standard.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct UnitRatings {
    /// Nominal voltage of the system at the high-voltage side of the unit
    /// transformer, `U_nQ`, in kV.
    pub system_kv: f64,
    /// Rated voltage of the generator, `U_rG`, in kV.
    pub generator_kv: f64,
    /// Rated voltage of the high-voltage winding of the transformer,
    /// `U_rTHV`, in kV.
    pub trafo_hv_kv: f64,
    /// Rated voltage of its low-voltage winding, `U_rTLV`, in kV.
    pub trafo_lv_kv: f64,
    /// Reactance of the transformer `x_T`, per unit of its rated values.
    pub x_t: f64,
    /// Subtransient reactance of the generator `x"d`, per unit of its
    /// rated values.
    pub xdss: f64,
    /// `sin(phi_rG)` of the generator.
    pub sin_phi: f64,
    /// The range of the voltage regulation of the generator `p_G`, as a
    /// fraction. It is read only without an on-load tap changer.
    pub regulation: f64,
    /// The position of an off-load tap of the transformer that is
    /// permanently used, `p_T`, as a fraction; 0 for none. It is read only
    /// without an on-load tap changer.
    pub tap: f64,
    /// Whether the transformer has an on-load tap changer.
    pub on_load_tap_changer: bool,
    /// The voltage factor `c_max` at the bus of the generator.
    pub c_max: f64,
}

impl UnitRatings {
    /// The factor of the generator and of the transformer for a fault
    /// outside the unit.
    ///
    /// With an on-load tap changer
    /// `K_S = (U_nQ / U_rG)^2 (U_rTLV / U_rTHV)^2 c_max / (1 + |x"d - x_T| sin(phi_rG))`,
    /// without one
    /// `K_SO = U_nQ / (U_rG (1 + p_G)) * U_rTLV / U_rTHV * (1 - p_T) * c_max / (1 + x"d sin(phi_rG))`.
    pub fn outside(&self) -> f64 {
        let voltages = self.system_kv / self.generator_kv * self.trafo_lv_kv / self.trafo_hv_kv;
        if self.on_load_tap_changer {
            voltages * voltages * self.c_max / (1.0 + (self.xdss - self.x_t).abs() * self.sin_phi)
        } else {
            voltages / (1.0 + self.regulation) * (1.0 - self.tap) * self.c_max
                / (1.0 + self.xdss * self.sin_phi)
        }
    }

    /// The factor of the generator for a fault at its own bus, between
    /// generator and transformer: with an on-load tap changer
    /// `K_G,S = c_max / (1 + x"d sin(phi_rG))`, without one
    /// `K_G,SO = 1 / (1 + p_G) * c_max / (1 + x"d sin(phi_rG))`.
    pub fn at_generator(&self) -> f64 {
        let factor = self.c_max / (1.0 + self.xdss * self.sin_phi);
        if self.on_load_tap_changer {
            factor
        } else {
            factor / (1.0 + self.regulation)
        }
    }
}

/// A power station unit: a generator in service and the transformer it
/// names.
struct Unit {
    /// Table position of the generator.
    generator: usize,
    /// Table position of the transformer.
    trafo: usize,
    /// The row of the bus of the generator.
    row: usize,
    /// Rated voltage of the generator in kV.
    rated_kv: f64,
    /// `K_S` or `K_SO`.
    outside: f64,
    /// `K_G,S` or `K_G,SO`.
    at_generator: f64,
}

/// The power station units of the network: the generators in service that
/// name a transformer in `power_station_trafo`.
///
/// A unit is what its generator says. The transformer it names has to be
/// marked with `power_station_unit` and has to have its low-voltage side at
/// the bus of the generator; that it is in service is not asked.
fn power_station_units(rows: &elements::Rows<'_>, fault: Fault) -> Result<Vec<Unit>, CompileError> {
    let net = rows.net;
    let (gens, trafos) = (&net.gens, &net.trafos);
    let mut units: Vec<Unit> = Vec::new();
    if gens.power_station_trafo.iter().all(|label| label.is_nan()) {
        return Ok(units);
    }
    let position: HashMap<i64, usize> = trafos
        .index
        .iter()
        .enumerate()
        .map(|(j, &label)| (label, j))
        .collect();
    for i in 0..gens.len() {
        let label = gens.power_station_trafo[i];
        if label.is_nan() {
            continue;
        }
        let element = ElementRef::new(Kind::Gen, gens.index[i]);
        let bad = |problem: &'static str| CompileError::BadValue {
            element,
            column: "power_station_trafo",
            problem,
        };
        let (vn, row) = rows.bus(element, "bus", gens.bus[i])?;
        let (true, Some(row)) = (gens.in_service[i], row) else {
            continue;
        };
        // a row label is a whole number
        let found = (label.fract() == 0.0 && label.abs() < 9.0e15)
            .then(|| position.get(&(label as i64)).copied())
            .flatten();
        let Some(j) = found else {
            return Err(bad("names a transformer that does not exist"));
        };
        let trafo = ElementRef::new(Kind::Trafo, trafos.index[j]);
        if !trafos.power_station_unit[j] {
            return Err(bad(
                "names a transformer whose power_station_unit is not set: it would have the factor of a network transformer and that of the unit",
            ));
        }
        if units.iter().any(|unit| unit.trafo == j) {
            return Err(bad(
                "names a transformer that another generator in service names already",
            ));
        }
        let (system_kv, _) = rows.bus(trafo, "hv_bus", trafos.hv_bus[j])?;
        let (_, low) = rows.bus(trafo, "lv_bus", trafos.lv_bus[j])?;
        if low != Some(row) {
            return Err(bad(
                "names a transformer whose low-voltage side is not at the bus of the generator",
            ));
        }
        let trafo_hv_kv = needed(trafos.vn_hv_kv[j], trafo, "vn_hv_kv")?;
        let trafo_lv_kv = needed(trafos.vn_lv_kv[j], trafo, "vn_lv_kv")?;
        let vk = finite(trafos.vk_percent[j], trafo, "vk_percent")?;
        let vkr = finite(trafos.vkr_percent[j], trafo, "vkr_percent")?;
        if vkr.abs() > vk.abs() {
            return Err(CompileError::BadValue {
                element: trafo,
                column: "vkr_percent",
                problem: "exceeds vk_percent: the resistive part of an impedance cannot exceed the impedance",
            });
        }
        // An off-load tap is read only where there is no on-load tap
        // changer; not given, there is none in use.
        let on_load_tap_changer = trafos.oltc[j];
        let tap = if on_load_tap_changer || trafos.pt_percent[j].is_nan() {
            0.0
        } else {
            trafos.pt_percent[j] / 100.0
        };
        if !(tap.is_finite() && tap.abs() < 1.0) {
            return Err(CompileError::BadValue {
                element: trafo,
                column: "pt_percent",
                problem: "has to be the position of an off-load tap in percent of the rated voltage, between -100 and 100",
            });
        }
        let machine = machine(net, i)?;
        if units
            .iter()
            .any(|unit| unit.row == row && unit.rated_kv != machine.rated_kv)
        {
            return Err(CompileError::BadValue {
                element,
                column: "vn_kv",
                problem: "differs from that of another generator of a power station unit at the same bus: the voltage at a fault there has to be one",
            });
        }
        let ratings = UnitRatings {
            system_kv,
            generator_kv: machine.rated_kv,
            trafo_hv_kv,
            trafo_lv_kv,
            x_t: (vk * vk - vkr * vkr).sqrt() / 100.0,
            xdss: machine.xdss,
            sin_phi: machine.sin_phi,
            regulation: machine.regulation,
            tap,
            on_load_tap_changer,
            c_max: fault.c_max(vn),
        };
        let (outside, at_generator) = (ratings.outside(), ratings.at_generator());
        if !(outside.is_finite() && outside > 0.0 && at_generator.is_finite() && at_generator > 0.0)
        {
            return Err(bad(
                "names a transformer with which the correction factor of the power station unit is not usable: check the rated voltages of both",
            ));
        }
        units.push(Unit {
            generator: i,
            trafo: j,
            row,
            rated_kv: machine.rated_kv,
            outside,
            at_generator,
        });
    }
    Ok(units)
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
/// A generator that names a transformer in `power_station_trafo` forms a
/// power station unit with it. For a fault outside the unit both have the
/// factor `K_S`, or `K_SO` if the transformer has no on-load tap changer
/// (`oltc`); for a fault at the bus of the generator the generator has
/// `K_G,S` or `K_G,SO`, the transformer no factor, and the voltage at the
/// fault is the rated voltage of the generator ([`UnitRatings`]). These are
/// different networks: `options.variant` says which one is compiled, and
/// [`ShortCircuit::variants_of`] which ones the faults at given buses need.
/// A transformer marked `power_station_unit` that no generator in service
/// names has no correction factor.
///
/// # Errors
///
/// Data that is missing for a source in service, named; whatever
/// [`compile`](crate::compile) reports for the network itself. Of a power
/// station unit, each with the element and the column:
///
/// - a generator that names a transformer that does not exist, or one
///   that is not marked `power_station_unit`, that another generator in
///   service names, or whose low-voltage side is not at the generator's
///   bus (`gen.power_station_trafo`);
/// - generators of units at one bus with different rated voltages
///   (`gen.vn_kv`);
/// - a value that the factors are made of and that is missing or is not
///   one: of the generator `vn_kv`, `sn_mva`, `xdss_pu`, `rdss_ohm`,
///   `cos_phi` outside 0 to 1, `pg_percent` at or below -100; of the
///   transformer `vn_hv_kv`, `vn_lv_kv`, `vk_percent`, `vkr_percent`,
///   `vkr_percent` above `vk_percent`, and without an on-load tap changer
///   `pt_percent` not between -100 and 100, the two refused too;
/// - a factor that is no number above zero (`gen.power_station_trafo`);
/// - a transformer that has no usable impedance with the factor of its
///   unit (`gen.power_station_trafo`): the impedance per unit, its
///   reciprocal, or one of the two at the equivalent frequency of method
///   C is not finite or is zero, or an admittance of its two-port at
///   either frequency is not finite. In the network of a fault at the
///   generator's bus, where the transformer has no factor, the same is
///   said of the transformer without one. A transformer whose own
///   columns give it no impedance is refused as any transformer is
///   ([`CompileError::ZeroImpedance`]).
///
/// Not refused: values of a unit that are absurd without going that far,
/// such as a subtransient reactance of 1e20 p.u., which leaves the
/// transformer 2e-20 of its impedance. The network is compiled as the
/// formulas say. The solve layer then meets admittances that differ by
/// more orders of magnitude than double precision holds, as with such a
/// value in any other element: it may refuse the matrix as singular, and
/// what it returns may not be what the formulas give
/// (`docs/reports/G.md`, "Absurd values of a unit").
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
        unit_trafo_factor: Vec::new(),
    };

    // Power station units, and which of their networks this is: a
    // transformer that is marked as one of a unit has no `K_T`; the factor
    // of the unit applies to it and to its generator, or for a fault at
    // the bus of the generator `K_G,S` to the generator and nothing to the
    // transformer.
    let units = power_station_units(&rows, fault)?;
    let at_generator = match options.variant {
        Variant::Outside => None,
        Variant::AtGenerator(bus) => rows
            .provenance
            .row_of_bus(bus)
            .filter(|row| units.iter().any(|unit| unit.row == *row)),
    };
    let variant = at_generator.map_or(Variant::Outside, |row| {
        Variant::AtGenerator(rows.provenance.bus_of_row[row])
    });
    // Between the generator of a power station unit and its transformer
    // the voltage of the fault is the rated voltage of the generator,
    // `c U_rG / sqrt(3)`, whatever the nominal voltage of the bus. The
    // units at one bus have one rated voltage.
    let at_generator_kv = at_generator.map(|row| {
        let unit = units
            .iter()
            .find(|unit| unit.row == row)
            .expect("the row of a unit");
        (row, unit.rated_kv)
    });
    let mut unit_trafo_factor: Vec<Option<f64>> = net
        .trafos
        .power_station_unit
        .iter()
        .map(|&marked| marked.then_some(1.0))
        .collect();
    let mut unit_generator_factor: Vec<Option<f64>> = vec![None; net.gens.len()];
    for unit in &units {
        let inside = at_generator == Some(unit.row);
        unit_trafo_factor[unit.trafo] = Some(if inside { 1.0 } else { unit.outside });
        unit_generator_factor[unit.generator] = Some(if inside {
            unit.at_generator
        } else {
            unit.outside
        });
    }
    let mut unit_rows: Vec<usize> = units.iter().map(|unit| unit.row).collect();
    unit_rows.sort_unstable();
    unit_rows.dedup();
    rows.unit_trafo_factor = unit_trafo_factor;

    // A transformer whose impedance is nothing at all is refused where it
    // is made (`trafo[i] has no series impedance`). Where it is that of a
    // unit and has an impedance in its own columns, the factor of the unit
    // took part: the unit is named.
    let assembled = assemble(net, &topology, &mut rows).map_err(|error| match error {
        CompileError::ZeroImpedance { element } if element.kind == Kind::Trafo => units
            .iter()
            .find(|unit| {
                net.trafos.index[unit.trafo] == element.index
                    && net.trafos.vk_percent[unit.trafo] != 0.0
            })
            .map_or(error, |unit| {
                unusable_unit_trafo(
                    net.gens.index[unit.generator],
                    at_generator != Some(unit.row),
                )
            }),
        other => other,
    })?;
    let unit_trafo_factor = std::mem::take(&mut rows.unit_trafo_factor);
    // A factor that is a number above zero can still leave the transformer
    // of a unit an impedance that is none: values so large or so small
    // that the impedance, its reciprocal, or one of the two at the
    // equivalent frequency of method C is not finite or is zero, as with a
    // subtransient reactance of 1e300 or of 1e158 p.u. Said here by name,
    // for the power frequency and for the equivalent frequency alike,
    // before the solver finds an admittance matrix it cannot use. One pass
    // over the branches, and none in a network without units.
    let scale = equivalent_frequency_ratio(net.f_hz);
    let to_check = if units.is_empty() {
        &[][..]
    } else {
        &assembled.branches[..]
    };
    for branch in to_check {
        if branch.element.kind != Kind::Trafo {
            continue;
        }
        let its_unit = units
            .iter()
            .find(|unit| net.trafos.index[unit.trafo] == branch.element.index);
        if let Some(unit) = its_unit
            && !Slowed::of(branch, scale).is_usable(branch)
        {
            return Err(unusable_unit_trafo(
                net.gens.index[unit.generator],
                at_generator != Some(unit.row),
            ));
        }
    }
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
    let mut feeders = vec![None; net.ext_grids.len()];
    let mut generators = vec![None; net.gens.len()];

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
        let z = with_ratio(fault.c(vn) * sn / power, r_over_x);
        feeders[i] = Some((row, z));
        feeds.push(Feed {
            element,
            row,
            z,
            for_peak: None,
        });
    }

    // Synchronous generators: Z_GK = K_G (R_G + j X"d) (equations 17, 18);
    // the generator of a power station unit has the factor of its unit.
    for i in 0..net.gens.len() {
        let t = &net.gens;
        let element = ElementRef::new(Kind::Gen, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        let Machine {
            rated_kv,
            rated_mva,
            xdss,
            rdss_ohm,
            sin_phi,
            regulation,
        } = machine(net, i)?;
        let x_ohm = xdss * rated_kv * rated_kv / rated_mva;
        // `K_G` has the voltage of the source in it, which makes the
        // current of the generator at its terminals its own: the nominal
        // voltage of the bus, and at the bus of a unit's generator, in the
        // network for a fault there, the rated voltage of that generator.
        let source_kv = match at_generator_kv {
            Some((at, unit_kv)) if at == row => unit_kv,
            _ => vn,
        };
        let k_g = match unit_generator_factor[i] {
            Some(factor) => factor,
            None => {
                source_kv / (rated_kv * (1.0 + regulation)) * fault.c_max(vn)
                    / (1.0 + xdss * sin_phi)
            }
        };
        // The fictitious resistance for the peak current (6.6.1).
        let fictitious = if rated_kv <= 1.0 {
            0.15
        } else if rated_mva < 100.0 {
            0.07
        } else {
            0.05
        } * x_ohm;
        let per_unit = k_g * sn / (vn * vn);
        generators[i] = Some((row, k_g));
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
        let slowed = Slowed::of(branch, scale).y;
        scaled.extend([
            (f, f, slowed[0]),
            (f, t, slowed[1]),
            (t, f, slowed[2]),
            (t, t, slowed[3]),
        ]);
    }
    for feed in &feeds {
        // values so large or so small that the impedance is none
        let scaled_z = at_equivalent_frequency(feed.for_peak.unwrap_or(feed.z), scale);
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
            at_equivalent_frequency(feed.for_peak.unwrap_or(feed.z), scale).inv(),
        ));
    }
    let fault_z = Complex64::new(options.r_fault_ohm, options.x_fault_ohm);
    let mut voltage_factor: Vec<f64> = vn_kv.iter().map(|&vn| fault.c(vn)).collect();
    if let Some((row, unit_kv)) = at_generator_kv {
        voltage_factor[row] *= unit_kv / vn_kv[row];
    }
    let problem = FaultProblem {
        base_mva: sn,
        ybus: CscMatrix::from_triplets(n, n, &triplets),
        ybus_equivalent_frequency: CscMatrix::from_triplets(n, n, &scaled),
        frequency_ratio: scale,
        voltage_factor,
        fault_impedance: vn_kv.iter().map(|&vn| fault_z * sn / (vn * vn)).collect(),
        current_sources,
    };
    Ok(ShortCircuit {
        problem,
        provenance,
        branches,
        options: ShortCircuitOptions {
            variant,
            ..*options
        },
        vn_kv,
        peak_factor,
        trafo3w_parts,
        feeders,
        generators,
        variant,
        unit_rows,
        unit_trafo_factor,
        units: units
            .iter()
            .map(|unit| {
                (
                    unit.trafo,
                    net.gens.index[unit.generator],
                    at_generator != Some(unit.row),
                )
            })
            .collect(),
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
    /// The network a fault at `bus` needs: the one for the generator of a
    /// power station unit if one is at the bus, else the one for faults
    /// outside the units. Every network of a calculation gives the same
    /// answer.
    pub fn variant_of(&self, bus: i64) -> Variant {
        match self.provenance.row_of_bus(bus) {
            Some(row) if self.unit_rows.binary_search(&row).is_ok() => {
                Variant::AtGenerator(self.provenance.bus_of_row[row])
            }
            _ => Variant::Outside,
        }
    }

    /// The networks that faults at `buses` need, each once:
    /// [`Variant::Outside`] first, if a bus needs it or there is no bus at
    /// all, then those of the generators of power station units in the
    /// order of their rows. Whoever wants the faults at all of `buses`
    /// compiles each of them, solves the rows [`rows_of`](Self::rows_of)
    /// gives it, and puts the tables together
    /// ([`ResultTable::fill_from`](crate::ResultTable::fill_from)). A
    /// network without power station units has the one.
    pub fn variants_of(&self, buses: &[i64]) -> Vec<Variant> {
        let mut outside = buses.is_empty();
        let mut rows = Vec::new();
        for &bus in buses {
            match self.provenance.row_of_bus(bus) {
                Some(row) if self.unit_rows.binary_search(&row).is_ok() => rows.push(row),
                _ => outside = true,
            }
        }
        rows.sort_unstable();
        rows.dedup();
        let mut variants = Vec::with_capacity(rows.len() + 1);
        if outside {
            variants.push(Variant::Outside);
        }
        variants.extend(
            rows.into_iter()
                .map(|row| Variant::AtGenerator(self.provenance.bus_of_row[row])),
        );
        variants
    }

    /// Whether a fault at `row` is one this network is for.
    pub(crate) fn serves(&self, row: usize) -> bool {
        let needed = if self.unit_rows.binary_search(&row).is_ok() {
            Variant::AtGenerator(self.provenance.bus_of_row[row])
        } else {
            Variant::Outside
        };
        needed == self.variant
    }

    /// The rows to fault for results at `buses`, each once, in ascending
    /// order. Buses without a row (out of service, not supplied) have none,
    /// and neither have buses whose faults need another network than this
    /// one ([`variant_of`](Self::variant_of)): in a network with power
    /// station units the bus of the generator of a unit has a network of
    /// its own.
    pub fn rows_of(&self, buses: &[i64]) -> Vec<usize> {
        let mut rows: Vec<usize> = buses
            .iter()
            .filter_map(|&bus| self.provenance.row_of_bus(bus))
            .filter(|&row| self.serves(row))
            .collect();
        rows.sort_unstable();
        rows.dedup();
        rows
    }

    /// `res_bus_sc`, pandapower's table of fault currents, for `buses`:
    /// `ikss_ka`, `skss_mw`, `ip_ka` and `ith_ka` if asked for, `rk_ohm`,
    /// `xk_ohm`. `at_row` gives the fault at a row; a bus whose row it does
    /// not know, or that has none, holds NaN, and so does a bus whose
    /// faults need another network than this one
    /// ([`variant_of`](Self::variant_of)).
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
            if !self.serves(row) {
                continue;
            }
            let Some(fault) = at_row(row) else { continue };
            let vn = self.vn_kv[row];
            let base_ka = sn / (sqrt3 * vn);
            let first = fault.from_voltage_source.norm() * base_ka;
            let second = fault.from_current_sources.norm() * base_ka;
            let initial = first + second;
            let z = fault.impedance;
            let factor = self.peak_factor_at(row, &fault, currents.method);
            let mut values = vec![initial, sqrt3 * initial * vn];
            if currents.peak {
                values.push(2.0_f64.sqrt() * (factor * first + second));
            }
            if let Some(duration) = currents.thermal_s {
                values.push(initial * (thermal_m(factor, net.f_hz, duration) + 1.0).sqrt());
            }
            let base_z = vn * vn / sn;
            values.extend([z.re * base_z, z.im * base_z]);
            table.set(k, &values);
        }
        table
    }
}

/// The factor `m` for the heat of the decaying component of the current
/// (IEC 60909-0, equation 105), from the peak factor, the frequency and the
/// duration of the fault. `n` is 1 far from generators.
pub(crate) fn thermal_m(peak_factor: f64, f_hz: f64, duration_s: f64) -> f64 {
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

/// How far the ratio of a branch may be from 1 and still be the nominal
/// one. The ratio is a product of rated and nominal voltages, and for a
/// transformer rated at the nominal voltages of its buses that product is 1
/// to rounding only: `(110 / 6) * (6 / 110)` is one bit short of it. A ratio
/// that differs from 1 by this much moves a voltage by as little.
const NOMINAL_RATIO_TOLERANCE: f64 = 1e-12;

impl ShortCircuit {
    /// Whether every branch has its nominal ratio: the rated voltages of
    /// every transformer are to each other as the nominal voltages of its
    /// buses. Only then does the one voltage factor of the method describe
    /// the voltages before a fault.
    pub(crate) fn nominal_ratios(&self) -> bool {
        self.branches
            .iter()
            .all(|branch| (branch.ratio - 1.0).abs() <= NOMINAL_RATIO_TOLERANCE)
    }

    /// The factor of the peak current for a fault at `row`.
    pub(crate) fn peak_factor_at(
        &self,
        row: usize,
        fault: &FaultValues,
        method: PeakMethod,
    ) -> f64 {
        let kappa = |r_over_x: f64| 1.02 + 0.98 * (-3.0 * r_over_x).exp();
        let z = fault.impedance;
        self.peak_factor[row].unwrap_or_else(|| match method {
            PeakMethod::Radial => kappa(z.re / z.im),
            PeakMethod::MeshedB => {
                // low voltage is up to and including 1 kV, as for the voltage factors
                let highest = if self.vn_kv[row] <= 1.0 { 1.8 } else { 2.0 };
                (1.15 * kappa(z.re / z.im)).clamp(1.0, highest)
            }
            PeakMethod::EquivalentFrequency => kappa(fault.r_over_x_equivalent_frequency),
        })
    }

    /// What flows in the branches during one fault.
    ///
    /// The currents are those the fault draws through the passive network,
    /// with what the current sources feed in superposed. Voltages and
    /// powers are written only if every branch has its nominal ratio (the
    /// rated voltages of every transformer are to each other as the nominal
    /// voltages of its buses, to 1e-12): otherwise the one voltage factor
    /// of the method does not describe the voltages before the fault, and
    /// pandapower leaves them out too.
    ///
    /// A branch that is not part of the network that was solved (out of
    /// service, open at both ends, in a part without supply) holds NaN.
    /// Every row holds NaN if the fault is at a row that needs another
    /// network than this one ([`variant_of`](Self::variant_of)).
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
        if !self.serves(fault.row) {
            return BranchResults::without_fault(net, currents);
        }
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
        let nominal = self.nominal_ratios();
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

    /// A 110 kV feeder and a transformer to a bus of 6 kV, rated
    /// `rated_kv` at buses of 110 and 6 kV.
    fn feeder_and_transformer(rated_kv: [f64; 2]) -> ShortCircuit {
        use perunit_model::{Bus, ExtGrid, Table, Trafo};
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
        let net = Network {
            sn_mva: 100.0,
            buses: filled(Bus {
                index: vec![0, 1],
                vn_kv: vec![110.0, 6.0],
                ..Bus::default()
            }),
            ext_grids: filled(ExtGrid {
                index: vec![0],
                bus: vec![0],
                vm_pu: vec![1.0],
                s_sc_max_mva: vec![5000.0],
                rx_max: vec![0.1],
                ..ExtGrid::default()
            }),
            trafos: filled(Trafo {
                index: vec![0],
                hv_bus: vec![0],
                lv_bus: vec![1],
                sn_mva: vec![25.0],
                vn_hv_kv: vec![rated_kv[0]],
                vn_lv_kv: vec![rated_kv[1]],
                vk_percent: vec![12.0],
                vkr_percent: vec![0.5],
                pfe_kw: vec![0.0],
                i0_percent: vec![0.0],
                ..Trafo::default()
            }),
            ..Network::default()
        };
        compile_short_circuit(&net, &ShortCircuitOptions::default()).unwrap()
    }

    #[test]
    fn a_ratio_is_nominal_to_rounding() {
        // Rated at the nominal voltages of its buses. The ratio is
        // (110 / 6) * (6 / 110), which is not 1 in floating point: one
        // bit is missing. It is the nominal ratio all the same.
        let rated_at_nominal = feeder_and_transformer([110.0, 6.0]);
        assert_eq!(rated_at_nominal.branches[0].ratio, 1.0 - f64::EPSILON / 2.0);
        assert!(rated_at_nominal.nominal_ratios());
        // Both windings 5 % above the voltages of their buses: the same
        // ratio as theirs.
        assert!(feeder_and_transformer([115.5, 6.3]).nominal_ratios());
        // One winding off, by 5 % and by one part in a million: not nominal.
        assert!(!feeder_and_transformer([115.5, 6.0]).nominal_ratios());
        assert!(!feeder_and_transformer([110.0, 6.000_006]).nominal_ratios());
    }
}

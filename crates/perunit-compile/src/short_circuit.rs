//! The network as IEC 60909-0:2016 sees it for a three-phase fault.
//!
//! The method of the equivalent voltage source at the fault location: every
//! source is short-circuited behind its impedance, the network is passive,
//! and one voltage `c Un / sqrt(3)` at the fault drives the current. What
//! the compile layer hands on is therefore an admittance matrix that holds
//! the sources' impedances, and the voltage factor `c` of every row.
//!
//! The text of the standard was not at hand: the numbers of clauses and
//! equations here and in the modules beside it are those by which others quote
//! it (`docs/reports/M2S.md`, "Open against the standard").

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
    /// to the lowest currents too. `false`: to the highest only, which is how
    /// others quote IEC 60909-0:2016 (6.3.3 and 7.1.2) and what pandapower
    /// does. `true` is the reading of the edition of 2001, whose conditions
    /// for the lowest currents do not mention the factor.
    pub correct_transformers_at_minimum: bool,
}

/// Whether the standard counts a nominal voltage as low voltage: up to and
/// including 1 kV.
fn is_low_voltage(vn_kv: f64) -> bool {
    vn_kv <= 1.0
}

impl Fault {
    /// The voltage factor for the highest currents at a nominal voltage.
    pub fn c_max(&self, vn_kv: f64) -> f64 {
        if is_low_voltage(vn_kv) && self.lv_tolerance_percent == 6 {
            1.05
        } else {
            1.1
        }
    }

    /// The voltage factor for the lowest currents at a nominal voltage.
    pub fn c_min(&self, vn_kv: f64) -> f64 {
        match (is_low_voltage(vn_kv), self.lv_tolerance_percent) {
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
    /// system at its low-voltage side: the lower of the two, whichever side
    /// it is entered at. For the lowest currents it is 1 unless
    /// `correct_transformers_at_minimum` is set.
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
use perunit_numeric::{
    Complex64, CscMatrix, CurrentSource, FaultProblem, FaultStudy, OtherFrequency, at_frequency,
    r_over_x,
};

use crate::breaking::{Breaking, Left, Machine, Opening, Ways, dc_frequency_ratio};
use crate::caveat::no_source;
use crate::decay::decay_frequencies;
use crate::elements::{self, Branch, active, finite};
use crate::loops::Loops;
use crate::one_loop::OneLoop;
use crate::sequence::leave_out_vector_groups;
use crate::shares::{Course, Seen, Shares};
use crate::topology::Joints;
use crate::units::{self, AtRest, Unit};
use crate::without_load::WithoutLoad;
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
    /// Which currents are written besides the initial one.
    pub currents: Currents,
    /// Whether what flows in the network during a fault is written. It is
    /// for one fault at a time.
    pub flows: bool,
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
            currents: Currents::default(),
            flows: false,
        }
    }
}

/// How the factor for the peak current is found (IEC 60909-0, 8.1).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PeakMethod {
    /// From `R/X` of the impedance at the fault: exact where one path leads
    /// from one source to the fault. With several sources it is too low
    /// where they differ in `R/X`.
    Radial,
    /// Method B for meshed networks: 1.15 times the factor above, not above
    /// 1.8 at low voltage and 2.0 elsewhere. It concerns the peak current;
    /// the heat of the d.c. component goes by method C.
    MeshedB,
    /// Method C: from `R/X` at the equivalent frequency.
    EquivalentFrequency,
}

/// Which currents are written besides the initial one.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Currents {
    /// How the factor of the peak current is found, from which the thermal
    /// equivalent current follows too.
    pub method: PeakMethod,
    /// Whether the peak current `ip` is written.
    pub peak: bool,
    /// The thermal equivalent current `Ith` for a fault of this duration in
    /// seconds.
    pub thermal_s: Option<f64>,
    /// The symmetrical breaking current `Ib` and the d.c. component at the
    /// moment a circuit breaker opens.
    pub breaking: Option<Breaking>,
}

impl Default for Currents {
    /// None, and method C for those that are asked for.
    fn default() -> Self {
        Self {
            method: PeakMethod::EquivalentFrequency,
            peak: false,
            thermal_s: None,
            breaking: None,
        }
    }
}

impl Currents {
    /// Whether the factor of the peak current is needed for any of them.
    pub(crate) fn need_peak_factor(&self) -> bool {
        self.peak || self.thermal_s.is_some()
    }

    /// The names that those asked for have in the tables.
    pub(crate) fn columns(&self) -> impl Iterator<Item = &'static str> {
        let breaking = self.breaking.is_some();
        [
            (self.peak, "ip_ka"),
            (self.thermal_s.is_some(), "ith_ka"),
            (breaking, "ib_ka"),
            (breaking, "idc_ka"),
        ]
        .into_iter()
        .filter_map(|(asked, name)| asked.then_some(name))
    }

    /// Those that a line has: what is left when a breaker opens is known at
    /// the fault and at the sources only.
    pub(crate) fn columns_of_a_line(&self) -> impl Iterator<Item = &'static str> {
        let columns = self.columns();
        columns.filter(|name| !matches!(*name, "ib_ka" | "idc_ka"))
    }
}

/// Where the other frequencies of the problem stand that the currents asked
/// for need.
#[derive(Debug, Clone, Copy, Default)]
pub(crate) struct Places {
    /// The equivalent frequency of method C for the peak current.
    pub(crate) peak: Option<usize>,
    /// That for the d.c. component, for sources with common ways to a fault.
    pub(crate) method_c: Option<usize>,
    /// The first of those from which the d.c. component is solved for when
    /// the breaker opens ([`decay_frequencies`]).
    pub(crate) opening: Option<usize>,
    /// For the peak and the heat of single sources: the frequency of the
    /// network, with the resistances for the peak, and after it those from
    /// which the course of the d.c. component is solved for
    /// ([`OneLoop::frequencies`]).
    pub(crate) one_loop: Option<usize>,
    /// Whether what is there for a d.c. component is so for the conjugate
    /// frequencies too.
    pub both: bool,
}

/// The [loops](Loops) of a network where some branch has a negative resistance
/// or reactance, and a d.c. component could grow.
#[derive(Debug, Clone, Default)]
pub(crate) struct Growth {
    /// With the resistances of the generators for the peak, if the peak or
    /// the heat of a current is asked for.
    pub(crate) for_peak: Option<Loops>,
    /// With those of their armatures, if it is asked for what is left when a
    /// breaker opens.
    pub(crate) opening: Option<Loops>,
}

impl Growth {
    fn of(
        branches: &[Branch],
        feeds: &[Feed],
        fault_impedance: &[Complex64],
        currents: &Currents,
    ) -> Self {
        let loops = |asked: bool, of: fn(&Feed) -> Complex64| {
            asked.then(|| Loops::of(branches, feeds, of, fault_impedance))
        };
        Self {
            for_peak: loops(currents.need_peak_factor(), Feed::z_for_peak).flatten(),
            opening: loops(currents.breaking.is_some(), |feed| feed.z).flatten(),
        }
    }
}

/// A network compiled for three-phase faults.
///
/// For the highest currents a power station unit has other impedances for a
/// fault at the voltage of its generator than for one elsewhere
/// (IEC 60909-0:2016, 7.2.2 and 7.2.3), which one network cannot have. This
/// one is for the faults elsewhere, and
/// [`inside_units`](Self::inside_units) gives those for the others;
/// [`rows_of`](Self::rows_of) hands out the rows that a network is for.
#[derive(Debug, Clone)]
pub struct ShortCircuit {
    /// The numeric problem.
    pub problem: FaultProblem,
    /// Which of its other frequencies is for what.
    pub(crate) places: Places,
    /// Where the d.c. components of its faults may not decay.
    pub(crate) growth: Growth,
    /// Where the rows of the problem come from and what was left out.
    pub provenance: Provenance,
    /// The branches, as they stand in the admittance matrix.
    pub branches: Vec<Branch>,
    /// For every branch the angle in radians by which it turns the voltages
    /// from its from-side to its to-side and which its two-port does not have:
    /// the vector group of a transformer, however it is entered.
    pub(crate) left_out: Vec<f64>,
    /// What was asked for.
    pub options: ShortCircuitOptions,
    /// The nominal voltage of every row in kV.
    pub vn_kv: Vec<f64>,
    /// For every three-winding transformer, the positions in `branches` of
    /// its parts at the high-, medium- and low-voltage side.
    pub(crate) trafo3w_parts: Vec<Option<[Option<usize>; 3]>>,
    /// The sources that feed a fault through their impedance.
    pub(crate) feeds: Vec<Feed>,
    /// The converters, in the order of the problem's current sources: kind
    /// and position in its table.
    pub(crate) converters: Vec<(Kind, usize)>,
    /// For every external grid that feeds a fault, by table position: its
    /// row and its positive-sequence impedance, per unit.
    pub(crate) feeders: Vec<Option<(usize, Complex64)>>,
    /// For every generator that feeds a fault, by table position: its row
    /// and its correction factor, `K_G` or that of its power station unit, 1
    /// for the lowest currents.
    pub(crate) generators: Vec<Option<(usize, f64)>>,
    /// The correction factor of every two-winding transformer by table
    /// position: `K_T` or that of its power station unit, and 1 for one that
    /// takes no part.
    pub(crate) trafo_factors: Vec<f64>,
    /// The power station units in operation.
    pub(crate) units: Vec<Unit>,
    /// The transformers of units whose generators are not in operation.
    pub(crate) at_rest: Vec<AtRest>,
    /// Which of the units this network has the impedances for a fault inside
    /// of; `None` for faults outside of all.
    pub(crate) inside: Option<usize>,
    /// What is worth a word about single elements.
    pub(crate) notes: Vec<(ElementRef, elements::Note)>,
    /// The two-winding transformers with one bus out of service.
    pub(crate) hanging: Vec<elements::Hanging>,
    /// The buses in service that nothing the method knows as a source of
    /// voltage supplies, each with the number of its part of the network.
    pub(crate) unsupplied: HashMap<i64, usize>,
}

/// A source that feeds a fault through its impedance.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Feed {
    pub(crate) element: ElementRef,
    /// Its position in its table.
    pub(crate) position: usize,
    pub(crate) row: usize,
    /// Its impedance to earth, corrected, per unit.
    pub(crate) z: Complex64,
    /// What takes its place for the peak current where the standard gives a
    /// fictitious resistance.
    pub(crate) for_peak: Option<Complex64>,
    /// Of a machine whose current decays, what decides how fast.
    pub(crate) machine: Option<Machine>,
}

impl Feed {
    /// Its impedance for the peak current.
    pub(crate) fn z_for_peak(&self) -> Complex64 {
        self.for_peak.unwrap_or(self.z)
    }
}

/// `|z|` split by `R/X`.
fn with_ratio(magnitude: f64, r_over_x: f64) -> Complex64 {
    let x = magnitude / 1.0_f64.hypot(r_over_x);
    Complex64::new(r_over_x * x, x)
}

/// A value that has to be given and to be positive.
pub(crate) fn positive(
    value: f64,
    element: ElementRef,
    column: &'static str,
) -> Result<f64, CompileError> {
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

/// A value that has to be given and to be zero or positive.
pub(crate) fn not_negative(
    value: f64,
    element: ElementRef,
    column: &'static str,
) -> Result<f64, CompileError> {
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

/// What is wrong with a source: `error`, unless that says that a value is
/// missing because the source is a converter.
fn or_a_converter(net: &Network, error: CompileError) -> CompileError {
    let t = &net.converters;
    match error {
        CompileError::MissingValue { element, .. }
            if (0..t.len()).any(|i| {
                t.in_service[i]
                    && t.element[i] == element.index
                    && t.element_type[i].as_deref() == Some(element.kind.table_name())
            }) =>
        {
            CompileError::ConverterAsVoltageSource { element }
        }
        error => error,
    }
}

/// The impedance of the external grid at table position `i`, per unit, at a
/// bus of `vn_kv`: `Z_Q = c Un^2 / S"kQ` (IEC 60909-0, equation 4).
pub(crate) fn feeder(
    net: &Network,
    i: usize,
    vn_kv: f64,
    fault: &Fault,
) -> Result<Complex64, CompileError> {
    let t = &net.ext_grids;
    let element = ElementRef::new(Kind::ExtGrid, t.index[i]);
    let (power, r_over_x) = if fault.maximum {
        (
            positive(t.s_sc_max_mva[i], element, "s_sc_max_mva")?,
            not_negative(t.rx_max[i], element, "rx_max")?,
        )
    } else {
        (
            positive(t.s_sc_min_mva[i], element, "s_sc_min_mva")?,
            not_negative(t.rx_min[i], element, "rx_min")?,
        )
    };
    Ok(with_ratio(fault.c(vn_kv) * net.sn_mva / power, r_over_x))
}

/// A synchronous generator behind its subtransient impedance.
pub(crate) struct Synchronous {
    pub(crate) rated_kv: f64,
    pub(crate) rated_mva: f64,
    pub(crate) xdss_pu: f64,
    /// `R_G + j X"d` in ohm.
    pub(crate) z_ohm: Complex64,
}

/// The synchronous generator at table position `i`.
pub(crate) fn synchronous(net: &Network, i: usize) -> Result<Synchronous, CompileError> {
    let t = &net.gens;
    let element = ElementRef::new(Kind::Gen, t.index[i]);
    let rated_kv = positive(t.vn_kv[i], element, "vn_kv")?;
    let rated_mva = positive(t.sn_mva[i], element, "sn_mva")?;
    let xdss_pu = positive(t.xdss_pu[i], element, "xdss_pu")?;
    let rdss_ohm = not_negative(t.rdss_ohm[i], element, "rdss_ohm")?;
    Ok(Synchronous {
        rated_kv,
        rated_mva,
        xdss_pu,
        z_ohm: Complex64::new(rdss_ohm, xdss_pu * rated_kv * rated_kv / rated_mva),
    })
}

/// `sin phi` of the rated power of the generator at table position `i`.
pub(crate) fn sin_phi(net: &Network, i: usize) -> Result<f64, CompileError> {
    let t = &net.gens;
    let element = ElementRef::new(Kind::Gen, t.index[i]);
    let cos_phi = finite(t.cos_phi[i], element, "cos_phi")?;
    if !(0.0..=1.0).contains(&cos_phi) {
        return Err(CompileError::BadValue {
            element,
            column: "cos_phi",
            problem: "has to be between 0 and 1",
        });
    }
    Ok((1.0 - cos_phi * cos_phi).sqrt())
}

/// The range `p_G` of the voltage regulation of the generator at table
/// position `i`; none where it is not given.
pub(crate) fn regulation(net: &Network, i: usize) -> Result<f64, CompileError> {
    let t = &net.gens;
    if t.pg_percent[i].is_nan() {
        return Ok(0.0);
    }
    let regulation = t.pg_percent[i] / 100.0;
    if !(regulation.is_finite() && regulation > -1.0) {
        return Err(CompileError::BadValue {
            element: ElementRef::new(Kind::Gen, t.index[i]),
            column: "pg_percent",
            problem: "has to be a range of the voltage regulation, above -100",
        });
    }
    Ok(regulation)
}

/// The impedance of the motor at table position `i`, per unit, at a bus of
/// `vn_kv`: `Z_M = Un^2 / (I_LR/I_r S_r)` (IEC 60909-0, equation 26).
pub(crate) fn motor(net: &Network, i: usize, vn_kv: f64) -> Result<Complex64, CompileError> {
    let t = &net.motors;
    let element = ElementRef::new(Kind::Motor, t.index[i]);
    let (rated_mva, rated_kv) = rating_of_motor(net, i)?;
    let locked = positive(t.lrc_pu[i], element, "lrc_pu")?;
    let r_over_x = not_negative(t.rx[i], element, "rx")?;
    let z_ohm = rated_kv * rated_kv / (locked * rated_mva);
    Ok(with_ratio(z_ohm * net.sn_mva / (vn_kv * vn_kv), r_over_x))
}

/// The rated apparent power in MVA and the rated voltage in kV of the motor
/// at table position `i`.
fn rating_of_motor(net: &Network, i: usize) -> Result<(f64, f64), CompileError> {
    let t = &net.motors;
    let element = ElementRef::new(Kind::Motor, t.index[i]);
    let rated_kv = positive(t.vn_kv[i], element, "vn_kv")?;
    let efficiency = positive(t.efficiency_n_percent[i], element, "efficiency_n_percent")?;
    let cos_phi = positive(t.cos_phi_n[i], element, "cos_phi_n")?;
    let mechanical = positive(t.pn_mech_mw[i], element, "pn_mech_mw")?;
    Ok((mechanical / (efficiency / 100.0 * cos_phi), rated_kv))
}

/// The rated power per pair of poles in MW of the motor at table position
/// `i`. One pair where the number is not given: the current decays the
/// slowest then.
fn mw_per_pole_pair(net: &Network, i: usize) -> Result<f64, CompileError> {
    let t = &net.motors;
    let pairs = t.pole_pairs[i];
    if pairs.is_nan() {
        return Ok(t.pn_mech_mw[i]);
    }
    if !(pairs.is_finite() && pairs >= 1.0) {
        return Err(CompileError::BadValue {
            element: ElementRef::new(Kind::Motor, t.index[i]),
            column: "pole_pairs",
            problem: "has to be a number of pairs of poles, 1 or more",
        });
    }
    Ok(t.pn_mech_mw[i] / pairs)
}

/// What a static generator is, by its `generator_type`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum StaticGenerator {
    Asynchronous,
    DoublyFed,
    /// Joined to the network by a full-size converter.
    Converter,
}

/// What the static generator at table position `i` is.
pub(crate) fn static_generator(net: &Network, i: usize) -> Result<StaticGenerator, CompileError> {
    match net.sgens.generator_type[i].as_deref() {
        Some("async") => Ok(StaticGenerator::Asynchronous),
        Some("async_doubly_fed") => Ok(StaticGenerator::DoublyFed),
        None | Some("" | "current_source") => Ok(StaticGenerator::Converter),
        Some(_) => Err(CompileError::BadValue {
            element: ElementRef::new(Kind::Sgen, net.sgens.index[i]),
            column: "generator_type",
            problem: "has to be \"current_source\", \"async\" or \"async_doubly_fed\"",
        }),
    }
}

/// The impedance of the asynchronous or doubly-fed generator at table
/// position `i` of the static generators, per unit, at a bus of `vn_kv`.
pub(crate) fn asynchronous(net: &Network, i: usize, vn_kv: f64) -> Result<Complex64, CompileError> {
    let t = &net.sgens;
    let element = ElementRef::new(Kind::Sgen, t.index[i]);
    if static_generator(net, i)? == StaticGenerator::Asynchronous {
        let rated_mva = positive(t.sn_mva[i], element, "sn_mva")?;
        let locked = positive(t.lrc_pu[i], element, "lrc_pu")?;
        let r_over_x = not_negative(t.rx[i], element, "rx")?;
        return Ok(with_ratio(net.sn_mva / (locked * rated_mva), r_over_x));
    }
    // Z_WD = sqrt(2) kappa_WD Un / (sqrt(3) i_WDmax) (equation 28). kappa_WD
    // turns the highest instantaneous current of the unit into its impedance
    // and has no other use: the peak current of a fault is that of
    // everything that feeds it.
    let kappa = positive(t.kappa[i], element, "kappa")?;
    if !(1.0..=2.0).contains(&kappa) {
        return Err(CompileError::BadValue {
            element,
            column: "kappa",
            problem: "has to be a factor of the peak current, between 1 and 2",
        });
    }
    let highest = positive(t.max_ik_ka[i], element, "max_ik_ka")?;
    let r_over_x = not_negative(t.rx[i], element, "rx")?;
    let z_ohm = 2.0_f64.sqrt() * kappa * vn_kv / (3.0_f64.sqrt() * highest);
    Ok(with_ratio(z_ohm * net.sn_mva / (vn_kv * vn_kv), r_over_x))
}

/// Compiles `net` for three-phase faults by IEC 60909-0:2016.
///
/// Network feeders and synchronous generators feed a fault through their
/// impedances; asynchronous machines and doubly-fed generators too, but for
/// the highest currents only; full-size converters as sources of current,
/// also for the highest currents only. The correction factors `K_G` and
/// `K_T` are those of the highest currents, and 1 for the lowest (`K_T`
/// unless asked for); a generator and a transformer that form a power station
/// unit (`gen.power_station_trafo`) have `K_S` or `K_SO` instead. Loads,
/// shunts, the capacitances of lines, the magnetising
/// branches of transformers and ward equivalents are left out: the standard
/// neglects them in the positive-sequence system. Every generator supplies
/// the part of the network it is in.
///
/// # Errors
///
/// Data that is missing for a source in service, named; a power station unit
/// whose generator and transformer do not belong together; whatever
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
        } else if topology.unsupplied.contains_key(&bus) {
            provenance
                .dropped
                .push((element, crate::Dropped::Unsupplied));
        }
    }
    let n = provenance.bus_of_row.len();
    if n == 0 {
        return Err(no_source(net));
    }
    provenance.at_row = vec![Vec::new(); n];
    let vn_kv: Vec<f64> = provenance
        .bus_of_row
        .iter()
        .map(|bus| net.buses.vn_kv[position_of_bus[bus]])
        .collect();
    // The transformer of a power station unit is corrected with its generator,
    // and not at all where that is not in operation.
    let units = units::units(net, &topology, &fault)?;
    let at_rest = units::at_rest(net, &topology, &units);
    let of_a_unit = units::unit_transformers(net);
    let mut trafo_factors: Vec<Option<f64>> = of_a_unit
        .iter()
        .map(|&it_is| it_is.then_some(1.0))
        .collect();
    let mut generator_factors = vec![None; net.gens.len()];
    for unit in &units {
        trafo_factors[unit.trafo] = Some(unit.whole);
        for &(generator, _) in &unit.generators {
            generator_factors[generator] = Some(unit.whole);
        }
    }
    // tap changers and shunts are not read for a fault
    let mut rows = elements::Rows {
        net,
        trafo_steps: Default::default(),
        shunt_steps: Default::default(),
        position_of_bus: &position_of_bus,
        provenance: &mut provenance,
        unsupplied: &topology.unsupplied,
        shares_at_row: vec![None; n],
        no_load_current: crate::NoLoadCurrent::default(),
        load_shares: crate::LoadShares::default(),
        enforce_q_limits: false,
        fault: Some(fault),
        trafo_factors,
        notes: Vec::new(),
        hanging: Vec::new(),
    };
    let assembled = assemble(net, &topology, &mut rows)?;
    let mut notes = std::mem::take(&mut rows.notes);
    let hanging = std::mem::take(&mut rows.hanging);
    let trafo_factors = std::mem::take(&mut rows.trafo_factors);
    if fault.maximum {
        let not_named = units::not_named(net, &topology);
        notes.extend(not_named.into_iter().map(|k| {
            let element = ElementRef::new(Kind::Trafo, net.trafos.index[k]);
            (element, elements::Note::UnitNotNamed)
        }));
    }
    let trafo3w_parts: Vec<_> = assembled
        .trafo3w_parts
        .iter()
        .map(|parts| parts.map(|(positions, _)| positions))
        .collect();
    let mut branches = assembled.branches;
    let left_out = leave_out_vector_groups(net, &trafo3w_parts, &mut branches, n);

    // What feeds a fault.
    let mut feeds: Vec<Feed> = Vec::new();
    let mut current_sources: Vec<CurrentSource> = Vec::new();
    let mut converters: Vec<(Kind, usize)> = Vec::new();
    let mut feeders = vec![None; net.ext_grids.len()];
    let mut generators = vec![None; net.gens.len()];
    // Network feeders.
    for i in 0..net.ext_grids.len() {
        let t = &net.ext_grids;
        let element = ElementRef::new(Kind::ExtGrid, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        let z = feeder(net, i, vn, &fault).map_err(|error| or_a_converter(net, error))?;
        rows.provenance.at_row[row].push(element);
        feeders[i] = Some((row, z));
        feeds.push(Feed {
            element,
            position: i,
            row,
            z,
            for_peak: None,
            machine: None,
        });
    }

    // Synchronous generators: Z_GK = K_G (R_G + j X"d) (equations 17, 18), or
    // with the factor of their power station unit.
    for i in 0..net.gens.len() {
        let t = &net.gens;
        let element = ElementRef::new(Kind::Gen, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(&mut rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        let machine = synchronous(net, i).map_err(|error| or_a_converter(net, error))?;
        // K_G is for the highest currents; for the lowest it is 1.
        let factor = match generator_factors[i] {
            Some(of_the_unit) => of_the_unit,
            None if fault.maximum => {
                let (sin_phi, regulation) = (sin_phi(net, i)?, regulation(net, i)?);
                vn / (machine.rated_kv * (1.0 + regulation)) * fault.c_max(vn)
                    / (1.0 + machine.xdss_pu * sin_phi)
            }
            None => 1.0,
        };
        // The fictitious resistance for the peak current (6.6.1).
        let x_ohm = machine.z_ohm.im;
        let fictitious = if is_low_voltage(machine.rated_kv) {
            0.15
        } else if machine.rated_mva < 100.0 {
            0.07
        } else {
            0.05
        } * x_ohm;
        let per_unit = factor * sn / (vn * vn);
        generators[i] = Some((row, factor));
        rows.provenance.at_row[row].push(element);
        feeds.push(Feed {
            element,
            position: i,
            row,
            z: machine.z_ohm * per_unit,
            for_peak: Some(Complex64::new(fictitious, x_ohm) * per_unit),
            machine: Some(Machine {
                rated: machine.rated_mva / sn * vn / machine.rated_kv,
                mw_per_pole_pair: None,
            }),
        });
    }

    // Asynchronous motors, for the highest currents.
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
        let z = motor(net, i, vn)?;
        let (rated_mva, rated_kv) = rating_of_motor(net, i)?;
        // the number of its poles matters for the decay only
        let mw_per_pole_pair = match options.currents.breaking {
            Some(_) => Some(mw_per_pole_pair(net, i)?),
            None => None,
        };
        rows.provenance.at_row[row].push(element);
        feeds.push(Feed {
            element,
            position: i,
            row,
            z,
            for_peak: None,
            machine: Some(Machine {
                rated: rated_mva / sn * vn / rated_kv,
                mw_per_pole_pair,
            }),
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
        match static_generator(net, i)? {
            // A wind farm may stand still: like motors, asynchronous
            // generators count for the highest currents only.
            StaticGenerator::Asynchronous | StaticGenerator::DoublyFed if !fault.maximum => {}
            kind @ (StaticGenerator::Asynchronous | StaticGenerator::DoublyFed) => {
                let z = asynchronous(net, i, vn)?;
                rows.provenance.at_row[row].push(element);
                feeds.push(Feed {
                    element,
                    position: i,
                    row,
                    z,
                    for_peak: None,
                    // The current of an asynchronous generator decays like
                    // that of a motor; its rated active power is not above
                    // the apparent one, and one pair of poles is the slowest
                    // decay. Of a doubly-fed one only its maker knows.
                    machine: (kind == StaticGenerator::Asynchronous).then(|| Machine {
                        rated: t.sn_mva[i] / sn,
                        mw_per_pole_pair: Some(t.sn_mva[i]),
                    }),
                });
            }
            // A full-size converter: a source of the current k I_r, counted
            // for the highest currents only, as in pandapower.
            StaticGenerator::Converter => {
                if !(t.current_source[i] && fault.maximum) {
                    continue;
                }
                let rated_mva = positive(t.sn_mva[i], element, "sn_mva")?;
                let k = not_negative(t.k[i], element, "k")?;
                if t.current_angle_degree[i].is_infinite() {
                    return Err(CompileError::BadValue {
                        element,
                        column: "current_angle_degree",
                        problem: "has to be a number, or empty for the angle of the impedance it feeds into",
                    });
                }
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
                converters.push((Kind::Sgen, i));
                current_sources.push(CurrentSource {
                    row,
                    magnitude: rated_mva / sn * k,
                    angle: (!t.current_angle_degree[i].is_nan())
                        .then(|| t.current_angle_degree[i].to_radians()),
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

    for feed in &feeds {
        // values so large or so small that the impedance is none
        let usable = |z: Complex64| z.re.is_finite() && z.im.is_finite() && z != Complex64::ZERO;
        let both = [feed.z, feed.z_for_peak()];
        if !both.iter().all(|&z| usable(z) && usable(z.inv())) {
            return Err(CompileError::BadValue {
                element: feed.element,
                column: "bus",
                problem: "has a source whose short-circuit data give no usable impedance: check its rated values",
            });
        }
    }
    let (ybus, other_frequencies, places) = matrices(&branches, &feeds, n, options, net.f_hz);
    // what the sources feed in: for the breaking current at every fault, and
    // how it decays where their currents are written
    let mut of_sources: Vec<usize> = feeds.iter().map(|feed| feed.row).collect();
    of_sources.sort_unstable();
    of_sources.dedup();
    let observed_at_other_frequencies = match options.flows && !other_frequencies.is_empty() {
        true => of_sources.clone(),
        false => Vec::new(),
    };
    let observed = match (options.flows, options.currents.breaking) {
        (true, _) => (0..n).collect(),
        (false, Some(_)) => of_sources,
        (false, None) => Vec::new(),
    };
    let fault_z = Complex64::new(options.r_fault_ohm, options.x_fault_ohm);
    // The equivalent voltage source is c Un / sqrt(3), and at the voltage of a
    // unit's generator c UrG / sqrt(3).
    let mut voltage_factor: Vec<f64> = vn_kv.iter().map(|&vn| fault.c(vn)).collect();
    for unit in &units {
        for &row in &unit.rows {
            voltage_factor[row] *= unit.rated_kv / vn_kv[row];
        }
    }
    let fault_impedance: Vec<_> = (vn_kv.iter()).map(|&vn| fault_z * sn / (vn * vn)).collect();
    let growth = Growth::of(&branches, &feeds, &fault_impedance, &options.currents);
    let problem = FaultProblem {
        base_mva: sn,
        ybus,
        other_frequencies,
        voltage_factor,
        fault_impedance,
        current_sources,
        observed,
        observed_at_other_frequencies,
    };
    Ok(ShortCircuit {
        problem,
        places,
        growth,
        provenance,
        branches,
        left_out,
        options: *options,
        vn_kv,
        trafo3w_parts,
        feeds,
        converters,
        feeders,
        generators,
        trafo_factors: (trafo_factors.into_iter())
            .map(|factor| factor.unwrap_or(1.0))
            .collect(),
        units,
        at_rest,
        inside: None,
        notes,
        hanging,
        unsupplied: topology.unsupplied,
    })
}

/// `fc / f` of method C for the peak current: 20 Hz at 50 Hz, 24 Hz at 60 Hz
/// (IEC 60909-0, 8.1.2).
pub(crate) const PEAK_FREQUENCY_RATIO: f64 = 0.4;

/// The admittance matrix of `n` rows, those at the other frequencies that the
/// currents asked for need, and which of them is for what.
fn matrices(
    branches: &[Branch],
    feeds: &[Feed],
    n: usize,
    options: &ShortCircuitOptions,
    f_hz: f64,
) -> (CscMatrix<Complex64>, Vec<OtherFrequency>, Places) {
    let currents = &options.currents;
    let mut frequencies = Vec::new();
    let mut places = Places::default();
    // Both give the place of the first. For the peak current a generator has
    // the resistance of the standard, which makes up for what its current
    // loses within a period; the d.c. component goes by that of its armature.
    let mut add = |ratios: Vec<Complex64>, of: fn(&Feed) -> Complex64| {
        let place = frequencies.len();
        frequencies.extend(ratios.into_iter().map(|ratio| OtherFrequency {
            ratio,
            ybus: matrix_at(branches, feeds, of, n, ratio),
        }));
        Some(place)
    };
    // What a source feeds in is at the conjugate frequency the conjugate,
    // unless something turns the phases on its way to the fault.
    let both = options.flows && branches.iter().any(|branch| branch.shift != 0.0);
    places.both = both;
    if currents.need_peak_factor() {
        places.peak = add(vec![PEAK_FREQUENCY_RATIO.into()], Feed::z_for_peak);
    }
    if let Some(breaking) = currents.breaking {
        if breaking.ways == Ways::Common {
            let ratio = dc_frequency_ratio(f_hz * breaking.delay_s);
            places.method_c = add(vec![ratio.into()], |feed| feed.z);
        }
        let ratios = decay_frequencies(breaking.angle(f_hz), both);
        places.opening = add(ratios, |feed| feed.z);
    }
    if currents.need_peak_factor() && options.flows {
        let mut ratios = vec![Complex64::ONE];
        ratios.extend(OneLoop::of(currents, f_hz).frequencies(both));
        places.one_loop = add(ratios, Feed::z_for_peak);
    }
    (matrix(branches, feeds, n), frequencies, places)
}

/// The admittance matrix of `n` rows.
fn matrix(branches: &[Branch], feeds: &[Feed], n: usize) -> CscMatrix<Complex64> {
    let mut triplets = Vec::with_capacity(4 * branches.len() + feeds.len() + n);
    // a diagonal entry for every row
    triplets.extend((0..n).map(|row| (row, row, Complex64::ZERO)));
    for branch in branches {
        let (f, t) = (branch.from, branch.to);
        triplets.extend([
            (f, f, branch.y[0]),
            (f, t, branch.y[1]),
            (t, f, branch.y[2]),
            (t, t, branch.y[3]),
        ]);
    }
    triplets.extend(feeds.iter().map(|feed| (feed.row, feed.row, feed.z.inv())));
    CscMatrix::from_triplets(n, n, &triplets)
}

/// The same at `ratio` times the frequency of the network: every reactance is
/// scaled. `of` a source gives its impedance at the frequency of the network.
fn matrix_at(
    branches: &[Branch],
    feeds: &[Feed],
    of: impl Fn(&Feed) -> Complex64,
    n: usize,
    ratio: Complex64,
) -> CscMatrix<Complex64> {
    let scaled = |z: Complex64| at_frequency(z, ratio).inv();
    let mut triplets = Vec::with_capacity(4 * branches.len() + feeds.len() + n);
    triplets.extend((0..n).map(|row| (row, row, Complex64::ZERO)));
    for branch in branches {
        let (f, t) = (branch.from, branch.to);
        // nothing goes to earth in the branches of a fault
        let tap = branch.tap();
        let series = branch.series_and_earth().0.map(|y| scaled(y.inv()));
        triplets.extend([
            (f, f, series[0] / tap.norm_sqr()),
            (f, t, -series[0] / tap.conj()),
            (t, f, -series[1] / tap),
            (t, t, series[1]),
        ]);
    }
    triplets.extend(
        feeds
            .iter()
            .map(|feed| (feed.row, feed.row, scaled(of(feed)))),
    );
    CscMatrix::from_triplets(n, n, &triplets)
}

impl ShortCircuit {
    /// What a row of the problem is called in a message: `bus 7`, or, for
    /// one that is not a bus, `the star point of trafo3w[0]`.
    pub fn name_of_row(&self, row: usize) -> String {
        self.provenance.name_of_row(row, &self.branches)
    }

    /// The rows to fault for results at `buses`, each once, in ascending
    /// order. Buses without a row (out of service, not supplied) have none,
    /// and neither have those whose faults are for another of the networks
    /// that [`inside_units`](Self::inside_units) speaks of.
    pub fn rows_of(&self, buses: &[i64]) -> Vec<usize> {
        let mut rows = self.provenance.rows_of(buses);
        rows.retain(|&row| self.unit_at(row) == self.inside);
        rows
    }

    /// The power station unit that a fault at `row` is inside of, if the
    /// network for it is not that for faults elsewhere. For the lowest
    /// currents it is: every factor is 1.
    fn unit_at(&self, row: usize) -> Option<usize> {
        let mut units = self.units.iter();
        let maximum = self.options.fault.maximum;
        units.position(|unit| maximum && unit.rows.contains(&row))
    }

    /// The networks for faults at those of `buses` that are inside of a power
    /// station unit, at the voltage of its generator: one for every such
    /// unit, in which the generator has the factor `K_G,S` or `K_G,SO` and
    /// the transformer none. Empty for the lowest currents, whose factors are
    /// 1 wherever the fault is.
    pub fn inside_units(&self, net: &Network, buses: &[i64]) -> Vec<ShortCircuit> {
        let rows = self.provenance.rows_of(buses);
        let mut units: Vec<usize> = rows.iter().filter_map(|&row| self.unit_at(row)).collect();
        units.sort_unstable();
        units.dedup();
        units.into_iter().map(|u| self.inside_of(net, u)).collect()
    }

    /// The network for faults inside of the unit `u`, from the one for faults
    /// elsewhere.
    fn inside_of(&self, net: &Network, u: usize) -> ShortCircuit {
        let unit = &self.units[u];
        let mut out = self.clone();
        out.inside = Some(u);
        for &(i, inside) in &unit.generators {
            let ratio = inside / unit.whole;
            let own = |feed: &&mut Feed| feed.element.kind == Kind::Gen && feed.position == i;
            for feed in out.feeds.iter_mut().filter(own) {
                feed.z *= ratio;
                feed.for_peak = feed.for_peak.map(|z| z * ratio);
                out.generators[i] = Some((feed.row, inside));
            }
        }
        let transformer = ElementRef::new(Kind::Trafo, net.trafos.index[unit.trafo]);
        let own = |branch: &&mut Branch| branch.element == transformer;
        for branch in out.branches.iter_mut().filter(own) {
            branch.y = branch.y.map(|y| y * unit.whole);
            branch.x /= unit.whole;
        }
        out.trafo_factors[unit.trafo] = 1.0;
        (out.problem.ybus, out.problem.other_frequencies, out.places) = matrices(
            &out.branches,
            &out.feeds,
            out.vn_kv.len(),
            &self.options,
            net.f_hz,
        );
        let through = &out.problem.fault_impedance;
        out.growth = Growth::of(&out.branches, &out.feeds, through, &self.options.currents);
        out
    }

    /// `res_bus_sc`, pandapower's table of fault currents, for `buses`:
    /// `ikss_ka`, `skss_mw`, `ip_ka` and `ith_ka` if asked for, `rk_ohm`,
    /// `xk_ohm`; and of perunit's own `ib_ka`, the symmetrical breaking
    /// current, and `idc_ka`, the d.c. component at the same moment, if they
    /// are asked for. A bus that has no row, or whose row is not among the
    /// faults of `study`, holds NaN.
    ///
    /// What current sources add is added by magnitude, source by source, as
    /// IEC 60909-0 writes the sum with the absolute values of the
    /// impedances; and it adds to the peak current without the peak factor,
    /// to the breaking current without a decay and to the d.c. component not
    /// at all.
    pub fn bus_results(
        &self,
        net: &Network,
        buses: &[i64],
        study: &FaultStudy,
    ) -> crate::ResultTable {
        let currents = &self.options.currents;
        let at_row: HashMap<_, _> = study
            .faults
            .iter()
            .map(|fault| (fault.row, fault))
            .collect();
        let mut columns = vec!["ikss_ka", "skss_mw"];
        columns.extend(currents.columns());
        columns.extend(["rk_ohm", "xk_ohm"]);
        let opening = Opening::of(self, net.f_hz);
        let mut table = crate::ResultTable::with_columns("res_bus_sc", buses, &columns);
        let sn = net.sn_mva;
        let sqrt3 = 3.0_f64.sqrt();
        for (k, &bus) in buses.iter().enumerate() {
            let Some(row) = self.provenance.row_of_bus(bus) else {
                continue;
            };
            let Some(fault) = at_row.get(&row) else {
                continue;
            };
            let vn = self.vn_kv[row];
            let base_ka = sn / (sqrt3 * vn);
            let first = fault.from_voltage_source.norm() * base_ka;
            let second = fault.from_current_sources_by_magnitude * base_ka;
            let initial = first + second;
            let (z, seen) = (fault.impedance, Seen::from(*fault));
            let factors = self.factors_at(seen, currents, net.f_hz);
            let mut values = vec![initial, sqrt3 * initial * vn];
            if currents.peak {
                values.push(2.0_f64.sqrt() * (factors.peak * first + second));
            }
            if let Some(m) = factors.m {
                values.push(initial * (m + 1.0).sqrt());
            }
            if let Some(opening) = &opening {
                let Left { symmetrical, dc } = opening.left(seen);
                values.extend([symmetrical * first + second, 2.0_f64.sqrt() * dc * first]);
            }
            let base_z = vn * vn / sn;
            values.extend([z.re * base_z, z.im * base_z]);
            table.set(k, &values);
        }
        table
    }
}

/// The larger of two values, and NaN if either is: the largest of some
/// currents is not known if one of them is not. `f64::max` passes over NaN.
pub(crate) fn larger(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() {
        f64::NAN
    } else {
        a.max(b)
    }
}

/// The factor of the peak current from `R/X` (IEC 60909-0, 8.1).
pub(crate) fn kappa(r_over_x: f64) -> f64 {
    1.02 + 0.98 * (-3.0 * r_over_x).exp()
}

/// The factor `m` for the heat of the decaying component of the current
/// (IEC 60909-0, clause 14), from the factor of the peak current, the
/// frequency and the duration of the fault. `n` is 1 far from generators.
///
/// The factor of the peak current stands for a time constant,
/// `T = -1 / (2 f ln(kappa - 1))`, and `m = T/Tk (1 - exp(-2 Tk/T))`. Without
/// resistance nothing decays: `kappa` is 2 and so is `m`.
pub(crate) fn thermal_m(peak_factor: f64, f_hz: f64, duration_s: f64) -> f64 {
    let x = 4.0 * f_hz * duration_s * (peak_factor - 1.0).ln();
    if x == 0.0 { 2.0 } else { 2.0 * x.exp_m1() / x }
}

/// The thermal equivalent of the current `whole` of a line, of which only
/// `driven`, without what converters feed in, has a d.c. component.
///
/// The standard writes `whole * sqrt(m + n)`, as if all of it had one. Where
/// converters add to the current that is on the safe side, and is kept. Where
/// they take away from it, or turn it round, the d.c. component is still that
/// of `driven`, and so is its heat.
pub(crate) fn thermal_of_a_line(m: f64, whole: f64, driven: f64) -> f64 {
    whole.hypot(m.sqrt() * larger(whole, driven))
}

/// The factors that turn the initial current of a fault into the others.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Factors {
    /// `kappa`, of the peak current.
    pub peak: f64,
    /// `m`, of the thermal equivalent current, if it is asked for.
    pub m: Option<f64>,
}

impl Factors {
    /// The peak of a current of which only a part has a d.c. component.
    /// `with(x)` is the current if that part counts `x` times.
    ///
    /// What converters feed in, which has none, can turn the current of a
    /// branch or a source round. The d.c. component is then against what
    /// alternates, and adds to the other half-wave: the peak is that of the
    /// higher one, and never below that of the alternating current.
    pub(crate) fn peak_of(&self, with: impl Fn(f64) -> f64) -> f64 {
        2.0_f64.sqrt() * larger(with(self.peak), with(2.0 - self.peak))
    }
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
    columns.extend(currents.columns_of_a_line());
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

/// The columns of what a source feeds in.
fn source_columns(currents: &Currents) -> Vec<&'static str> {
    let mut columns = vec!["ikss_ka", "ikss_degree"];
    columns.extend(currents.columns());
    columns
}

/// What every source feeds in during one fault.
#[derive(Debug, Clone, PartialEq)]
pub struct SourceResults {
    /// `res_ext_grid_sc`: the external grids.
    pub ext_grids: crate::ResultTable,
    /// `res_gen_sc`: the synchronous generators.
    pub gens: crate::ResultTable,
    /// `res_motor_sc`: the asynchronous motors.
    pub motors: crate::ResultTable,
    /// `res_sgen_sc`: converters, asynchronous and doubly-fed generators.
    pub sgens: crate::ResultTable,
}

impl SourceResults {
    /// The tables with these columns, every row NaN.
    pub(crate) fn with_columns(net: &Network, columns: &[&'static str]) -> Self {
        let table = |name, index: &[i64]| crate::ResultTable::with_columns(name, index, columns);
        Self {
            ext_grids: table("res_ext_grid_sc", &net.ext_grids.index),
            gens: table("res_gen_sc", &net.gens.index),
            motors: table("res_motor_sc", &net.motors.index),
            sgens: table("res_sgen_sc", &net.sgens.index),
        }
    }

    /// Writes the row of the source at `position` of the table of its kind.
    pub(crate) fn set(&mut self, kind: Kind, position: usize, values: &[f64]) {
        let table = match kind {
            Kind::ExtGrid => &mut self.ext_grids,
            Kind::Gen => &mut self.gens,
            Kind::Motor => &mut self.motors,
            Kind::Sgen => &mut self.sgens,
            other => unreachable!("{other:?} feeds no fault"),
        };
        table.set(position, values);
    }

    /// The tables.
    pub fn into_tables(self) -> [crate::ResultTable; 4] {
        [self.ext_grids, self.gens, self.motors, self.sgens]
    }
}

/// What flows during one fault: `res_line_sc`, `res_trafo_sc` and
/// `res_trafo3w_sc`, and what the sources feed in.
#[derive(Debug, Clone, PartialEq)]
pub struct BranchResults {
    /// Currents, powers and voltages at both ends of every line.
    pub lines: crate::ResultTable,
    /// The same at both sides of every transformer.
    pub trafos: crate::ResultTable,
    /// The currents at the three sides of every three-winding transformer.
    pub trafo3ws: crate::ResultTable,
    /// The currents of the sources.
    pub sources: SourceResults,
}

impl ShortCircuit {
    /// The factors of the peak and of the thermal equivalent current for the
    /// fault that sees `seen`. NaN where `R/X` of the fault is not one of
    /// resistances and inductances, or where none of the `currents` needs a
    /// factor.
    pub(crate) fn factors_at(&self, seen: Seen<'_>, currents: &Currents, f_hz: f64) -> Factors {
        let of_the_impedance = kappa(r_over_x(seen.z));
        let by_method_c = self.places.peak.map_or(f64::NAN, |place| {
            kappa(PEAK_FREQUENCY_RATIO * r_over_x(seen.at[place].impedance))
        });
        // The 1.15 of method B is a margin on the peak, for branches whose
        // ratio R/X differs from that of the whole; the d.c. component does
        // not last longer for it. Its heat goes by method C.
        let (peak, of_the_heat) = match currents.method {
            PeakMethod::Radial => (of_the_impedance, of_the_impedance),
            PeakMethod::MeshedB => (self.by_method_b(seen.row, of_the_impedance), by_method_c),
            PeakMethod::EquivalentFrequency => (by_method_c, by_method_c),
        };
        Factors {
            peak,
            m: currents
                .thermal_s
                .map(|duration| thermal_m(of_the_heat, f_hz, duration)),
        }
    }

    /// The factor of the peak current by method B for a fault at `row`, from
    /// that for radial networks.
    pub(crate) fn by_method_b(&self, row: usize, factor: f64) -> f64 {
        let highest = if is_low_voltage(self.vn_kv[row]) {
            1.8
        } else {
            2.0
        };
        (1.15 * factor).clamp(1.0, highest)
    }

    /// How the branches hold the network together.
    pub(crate) fn joints(&self) -> Joints {
        let ends = self.branches.iter().map(|branch| (branch.from, branch.to));
        Joints::of(self.problem.n_bus(), ends)
    }

    /// The voltages before a fault at `row` in every row, as multiples of
    /// that at the fault.
    ///
    /// The method knows the voltage before the fault at the place of the
    /// fault only. The voltages elsewhere are those of the network without
    /// load ([`WithoutLoad`]). NaN where they are not known: behind unlike
    /// transformers in parallel, and in another part of the network whose
    /// transformers are off their nominal ratio.
    pub(crate) fn voltages_without_load(&self, row: usize) -> Vec<Complex64> {
        WithoutLoad::of(&self.joints(), &self.branches).as_multiples_of(row)
    }

    /// Whether the branches join each row to `row`.
    pub(crate) fn joined_to(&self, row: usize) -> Vec<bool> {
        let island = self.joints().island;
        island.iter().map(|part| *part == island[row]).collect()
    }

    /// What flows in the branches and out of the sources during the fault of
    /// `study`, the first if there are several; with none, for a fault at a
    /// bus that has no voltage, every row holds NaN.
    ///
    /// The currents are those the fault draws through the passive network,
    /// with what the current sources feed in superposed. In a part of the
    /// network that no branch joins to the fault nothing flows: what current
    /// sources feed there is a matter of that part, before the fault as
    /// during it. Before the fault
    /// the voltages are those of the network without load, with the voltage
    /// factor at the fault; where the ratios of the transformers do not
    /// allow one, voltages and powers hold NaN. pandapower leaves them out
    /// as soon as one transformer is off its nominal ratio.
    ///
    /// A branch that is not part of the network that was solved (out of
    /// service, open at both ends, in a part without supply) holds NaN.
    ///
    /// The current of a source is counted into the network, a converter's
    /// with the angle it was given or took. A source that the calculation
    /// leaves out holds NaN: one out of service or without supply, and
    /// motors, asynchronous generators and converters for the lowest
    /// currents.
    ///
    /// # Panics
    ///
    /// Panics if the network was not compiled for it, with
    /// [`flows`](ShortCircuitOptions::flows).
    pub fn branch_results(&self, net: &Network, study: &FaultStudy) -> BranchResults {
        let currents = &self.options.currents;
        let line_columns = line_columns(currents);
        let table = |name, index: &[i64], columns: &[&'static str]| {
            crate::ResultTable::with_columns(name, index, columns)
        };
        let mut lines = table("res_line_sc", &net.lines.index, &line_columns);
        let mut trafos = table("res_trafo_sc", &net.trafos.index, &TRAFO_COLUMNS);
        let mut trafo3ws = table("res_trafo3w_sc", &net.trafo3ws.index, &TRAFO3W_COLUMNS);
        let mut sources = SourceResults::with_columns(net, &source_columns(currents));
        let Some(fault) = study.faults.first() else {
            return BranchResults {
                lines,
                trafos,
                trafo3ws,
                sources,
            };
        };
        let n = self.problem.n_bus();
        assert_eq!(fault.transfer.len(), n, "every row is to be observed");
        let sn = net.sn_mva;
        let sqrt3 = 3.0_f64.sqrt();
        // What the equivalent voltage source drives, and what the current
        // sources add: the peak factor applies to the first only.
        let (first, second) = (fault.from_voltage_source, fault.from_current_sources);
        // What rounding leaves of a zero is cut where it is written, not in
        // the voltages that the currents come from: that of a very strong
        // feeder moves by less.
        let small = |v: Complex64| if v.norm() < 1e-10 { Complex64::ZERO } else { v };
        let v1: Vec<Complex64> = fault.transfer.iter().map(|&z| -z * first).collect();
        let joined = self.joined_to(fault.row);
        let v2: Vec<Complex64> = (0..n)
            .map(|row| match joined[row] {
                true => study.sources.voltages[row] - fault.transfer[row] * second,
                false => Complex64::ZERO,
            })
            .collect();
        let c = self.problem.voltage_factor[fault.row];
        let before = self.voltages_without_load(fault.row);
        let voltage = |row: usize| small(small(c * before[row] + v1[row]) + v2[row]);
        let seen = Seen::from(fault);
        let factors = self.factors_at(seen, currents, net.f_hz);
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

        // the largest peak current of a line at either end, and the largest
        // thermal equivalent one
        let peak = |branch: &Branch| {
            let (i1, i2, rows) = ends(branch);
            let at = |side: usize| {
                let with = |x: f64| (i1[side] * x + i2[side]).norm();
                factors.peak_of(with) * ka(rows[side])
            };
            larger(at(0), at(1))
        };
        let thermal = |branch: &Branch, m: f64| {
            let (i1, i2, rows) = ends(branch);
            let at = |side: usize| {
                let whole = (i1[side] + i2[side]).norm();
                thermal_of_a_line(m, whole, i1[side].norm()) * ka(rows[side])
            };
            larger(at(0), at(1))
        };

        // currents, then powers and voltages, of the two ends
        let two_ends = |branch: &Branch| {
            let (i1, i2, rows) = ends(branch);
            let mut values = Vec::with_capacity(12);
            let mut rest = Vec::with_capacity(8);
            for side in 0..2 {
                let current = i1[side] + i2[side];
                values.extend([current.norm() * ka(rows[side]), degrees(current)]);
                let v = voltage(rows[side]);
                let s = v * current.conj() * sn;
                rest.push([s.re, s.im, v.norm(), degrees(v)]);
            }
            values.extend([rest[0][0], rest[0][1], rest[1][0], rest[1][1]]);
            values.extend([rest[0][2], rest[0][3], rest[1][2], rest[1][3]]);
            values
        };

        for i in 0..net.lines.len() {
            let element = ElementRef::new(Kind::Line, net.lines.index[i]);
            let Some(&k) = position.get(&element) else {
                continue;
            };
            let branch = &self.branches[k];
            let ends = two_ends(branch);
            let mut values = vec![larger(ends[0], ends[2])];
            values.extend(ends);
            if currents.peak {
                values.push(peak(branch));
            }
            if let Some(m) = factors.m {
                values.push(thermal(branch, m));
            }
            lines.set(i, &values);
        }

        for i in 0..net.trafos.len() {
            let element = ElementRef::new(Kind::Trafo, net.trafos.index[i]);
            let Some(&k) = position.get(&element) else {
                continue;
            };
            trafos.set(i, &two_ends(&self.branches[k]));
        }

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

        // what a source feeds in, of each part, in per unit, its row, and
        // what becomes of the first
        let shares = Shares::of(self, seen, net.f_hz);
        let through_impedance = self.feeds.iter().map(|feed| {
            let current = |v: &[Complex64]| small(-v[feed.row] / feed.z);
            let place = (feed.element.kind, feed.position);
            let course = shares.course(feed, true);
            (place, feed.row, [current(&v1), current(&v2)], course)
        });
        let given = self.converters.iter().zip(&self.problem.current_sources);
        let given = given.zip(&study.sources.currents);
        let given = given.map(|((&place, source), &current)| {
            let feeds_in = if joined[source.row] {
                current
            } else {
                Complex64::ZERO
            };
            let course = Course::of_a_converter(currents);
            (place, source.row, [Complex64::ZERO, feeds_in], course)
        });
        for ((kind, position), row, [i1, i2], course) in through_impedance.chain(given) {
            let with = |times: f64| (i1 * times + i2).norm() * ka(row);
            let mut values = vec![with(1.0), degrees(i1 + i2)];
            let phase = [with(1.0), i1.norm() * ka(row)];
            values.extend(course.values(currents, with, &[phase]));
            sources.set(kind, position, &values);
        }
        BranchResults {
            lines,
            trafos,
            trafo3ws,
            sources,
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
    }

    #[test]
    fn m_is_the_heat_of_the_decaying_component() {
        // The square of the d.c. component sqrt(2) exp(-t/T), integrated over
        // the duration by the trapezoidal rule, T from kappa - 1 = exp(-1/(2 f T)).
        for (peak_factor, f_hz, duration) in [
            (1.8, 50.0, 1.0),
            (1.8, 60.0, 0.1),
            (1.2, 50.0, 0.05),
            (1.995, 50.0, 1.0),
            (1.9999, 50.0, 3.0),
        ] {
            let decay = 2.0 * f_hz * f64::ln(peak_factor - 1.0);
            let steps = 200_000;
            let step = duration / f64::from(steps);
            let square = |k: i32| 2.0 * (2.0 * decay * step * f64::from(k)).exp();
            let inside: f64 = (1..steps).map(square).sum();
            let heat = (inside + (square(0) + square(steps)) / 2.0) * step / duration;
            let m = thermal_m(peak_factor, f_hz, duration);
            assert!((m / heat - 1.0).abs() < 1e-6, "{peak_factor}: {m}, {heat}");
        }
        assert!((thermal_m(1.995, 50.0, 1.0) - 1.2629).abs() < 1e-4);
        // without resistance the d.c. component stays: its heat is twice that of the current
        assert_eq!(thermal_m(2.0, 50.0, 1.0), 2.0);
        assert!((thermal_m(2.0 - 1e-15, 50.0, 1.0) - 2.0).abs() < 1e-12);
        // without reactance there is none
        assert_eq!(thermal_m(1.0, 50.0, 1.0), 0.0);
        assert!(thermal_m(f64::NAN, 50.0, 1.0).is_nan());
    }
}

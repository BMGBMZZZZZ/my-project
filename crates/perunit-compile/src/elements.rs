//! Element models in per-unit, aligned with pandapower's conventions.
//!
//! Per-unit base: the network's `sn_mva` and, for every bus, its `vn_kv`.
//! A branch is referred to the base of its to-side (the low-voltage side of
//! a transformer); the ratio between rated and nominal voltages sits at the
//! from-side as an off-nominal tap.

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{BusType, Complex64};
use std::collections::HashMap;
use std::f64::consts::TAU;

use crate::lookup::{self, ByStep};
use crate::models::{
    self, ImpedanceParameters, LineParameters, LineSetting, ShuntParameters, ShuntSetting, Tap,
    TapKind, TapParameters, TapSide, Trafo3wParameters, Trafo3wSetting, TrafoModel,
    TrafoParameters, TrafoSetting, Winding,
};
use crate::scalar::Cx;
use crate::topology::{Ends, nominal_voltage};
use crate::{CompileError, Dropped, Provenance};

/// A line or a transformer as a two-port between two rows of the problem.
#[derive(Debug, Clone, PartialEq)]
pub struct Branch {
    /// The line or transformer.
    pub element: ElementRef,
    /// Row of the from-side: the from-bus of a line, the high-voltage bus of a transformer.
    pub from: usize,
    /// Row of the to-side.
    pub to: usize,
    /// The admittances `[Yff, Yft, Ytf, Ytt]` in per unit: the current into
    /// the branch at the from-side is `Yff Vf + Yft Vt`, at the to-side
    /// `Ytf Vf + Ytt Vt`.
    pub y: [Complex64; 4],
    /// Series reactance of the pi equivalent in per unit.
    pub x: f64,
    /// Off-nominal ratio at the from-side; 1 for a line.
    pub ratio: f64,
    /// Phase shift from the from-side to the to-side in radians; 0 for a
    /// line. In a loop it can differ from the angle of the table by full
    /// turns, so that a vector group written as 330 degrees in one
    /// transformer and as -30 in another is one. In a fault it is what is left
    /// without the vector groups.
    pub shift: f64,
    /// What tap changers make of `shift`, in radians; the rest is that of
    /// the vector group.
    pub tap_shift: f64,
    /// What tap changers make of the rated voltages of the windings at its
    /// two ends, as factors; 1 for all but the elements of the two
    /// transformer tables.
    pub windings: [f64; 2],
    /// What goes to earth at its two ends where all voltages are one, `Yff +
    /// Yft` and `Ytt + Ytf`, as the data have it: those sums hold it to 1e-16
    /// of the admittance between the ends. `None` where they are all that is
    /// known: for transformers, and for an impedance element that stands for
    /// one or has another impedance either way.
    pub to_earth: Option<[Complex64; 2]>,
}

impl Branch {
    /// The ratio and the angle of its ideal transformer, at the from-side:
    /// the voltage there against that at the to-side if no current flows.
    pub(crate) fn tap(&self) -> Complex64 {
        Complex64::from_polar(self.ratio, self.shift)
    }

    /// The currents that flow into it at its two ends at these voltages, per
    /// unit.
    pub(crate) fn currents(&self, voltages: &[Complex64]) -> [Complex64; 2] {
        let (from, to) = (voltages[self.from], voltages[self.to]);
        let [ff, ft, tf, tt] = self.y;
        [ff * from + ft * to, tf * from + tt * to]
    }

    /// The voltage at its first end as seen from the second one, whatever its
    /// vector group turns: with a negative real part they are more than a
    /// quarter of a turn apart.
    pub(crate) fn turned_across(&self, voltages: &[Complex64]) -> Complex64 {
        let turned = Complex64::from_polar(1.0, -self.shift);
        voltages[self.from] * voltages[self.to].conj() * turned
    }

    /// It in the negative sequence. What consists of impedances that are the
    /// same in both sequences and of transformers has the transposed two-port
    /// there: an ideal transformer turns the other way, and joining such parts
    /// keeps it so.
    pub(crate) fn negative_sequence(&self) -> Self {
        let [ff, ft, tf, tt] = self.y;
        Self {
            y: [ff, tf, ft, tt],
            shift: -self.shift,
            tap_shift: -self.tap_shift,
            ..self.clone()
        }
    }

    /// What `to_earth` is where the data have it, given what the pi section
    /// of an element has.
    pub(crate) fn if_a_pi_section(&self, legs: [Complex64; 2]) -> Option<[Complex64; 2]> {
        let same = self.y[1] == self.y[2];
        (same && self.tap() == Complex64::ONE).then_some(legs)
    }

    /// Its series admittances as seen from the two ends and its admittances
    /// to earth at them, behind its ideal transformer.
    pub(crate) fn series_and_earth(&self) -> ([Complex64; 2], [Complex64; 2]) {
        let tap = self.tap();
        let series = [-self.y[1] * tap.conj(), -self.y[2] * tap];
        let earth = [
            self.y[0] * self.ratio * self.ratio - series[0],
            self.y[3] - series[1],
        ];
        (series, earth)
    }

    /// The admittance between its two ends, behind its ideal transformer; the
    /// mean where an impedance element has another one either way.
    pub(crate) fn series_admittance(&self) -> Complex64 {
        let ([there, back], _) = self.series_and_earth();
        (there + back) / 2.0
    }

    /// Takes `angle`, in radians, out of what it turns the voltages by from its
    /// from-side to its to-side.
    pub(crate) fn turn_back(&mut self, angle: f64) {
        let turn = Complex64::from_polar(1.0, angle);
        let [there, back] = [self.y[1] * turn.conj(), self.y[2] * turn];
        (self.y[1], self.y[2]) = (there, back);
        let left = self.shift - angle;
        self.shift = left - TAU * (left / TAU).round();
        if self.shift.abs() <= SAME {
            self.shift = 0.0;
            let mean = (there + back) / 2.0;
            (self.y[1], self.y[2]) = (mean, mean);
        }
    }
}

/// What the two-port of an impedance element stands for.
#[derive(Debug, Clone, Copy, PartialEq)]
struct Reading {
    /// The ratio and the angle in radians, at the from-side, of a
    /// transformer; `None` for a line.
    tap: Option<(f64, f64)>,
    /// Whether it could as well be the other of the two, with a ratio that
    /// would change a result by a thousandth.
    unclear: bool,
}

/// An angle in radians up to which the two directions of an impedance element
/// are taken for equal.
const NO_ANGLE: f64 = 1e-6;

/// The share of the resistance in an impedance up to which it is taken for
/// none.
const NO_RESISTANCE: f64 = 1e-10;

/// Reads the two-port `y` of an impedance element: whether it stands for a
/// transformer, and for which one.
///
/// A transformer of the ratio `t` and the angle `s` before an admittance `ys`
/// with an admittance `l` to earth at either end is
/// `(ys + l) / t^2`, `-ys e^(js) / t`, `-ys e^(-js) / t`, `ys + l`: that is how a
/// branch of a MATPOWER case is written. `t^2` is the last over the first
/// whatever `l` is. The values come from tables, often with few digits, so that
/// nothing here asks for equality:
///
/// - It is a transformer only if that leaves less to earth at its ends than a
///   plain impedance does. What differs by direction and has nothing to earth,
///   as in a reduced network, stays as it is given.
/// - The angle is in the two admittances between the ends. An element with
///   one is no line, and has the ratio that `t^2` gives.
/// - Without an angle, a line whose admittances to earth differ has a `t` that
///   is not 1 as well. Its admittances are susceptances, whereas a ratio changes
///   the conductances to earth too, and makes one of them negative: as a
///   multiple of the difference that the ratio alone makes between the two
///   ends, theirs is 1 for a transformer and 0 for a line. Of conductances of
///   which none is negative, as a line with losses at its ends has them and a
///   transformer whose core takes more than its ratio gives, only just this
///   difference is a ratio.
/// - Without resistance nothing tells the two apart but the signs: legs of the
///   same kind are then those of a line, legs of which one is inductive and one
///   capacitive those of a transformer.
fn read_two_port(y: [Complex64; 4]) -> Reading {
    const LINE: Reading = Reading {
        tap: None,
        unclear: false,
    };
    let [ff, ft, tf, tt] = y;
    let square = tt / ff;
    if !(square.re > 0.0 && square.norm().is_finite()) {
        return LINE;
    }
    let ratio = square.norm().sqrt();
    // the square root that lies on the side of the last entry
    let root = (ft * tf).sqrt();
    let series = if (root * tt.conj()).re >= 0.0 {
        root
    } else {
        -root
    };
    let shift = (-ft / series).arg();
    let turns = shift.abs() > NO_ANGLE;
    let off = (ratio - 1.0).abs();
    if off <= SAME && !turns {
        return LINE;
    }
    let to_earth = |ratio: f64, shift: f64| {
        let tap = Complex64::from_polar(ratio, shift);
        [ff + ft * tap.conj() / (ratio * ratio), tt + tf * tap]
    };
    let size = |legs: [Complex64; 2]| legs[0].norm_sqr() + legs[1].norm_sqr();
    let legs = to_earth(1.0, 0.0);
    let (as_given, left) = (size(legs), size(to_earth(ratio, shift)));
    // by how much its two directions differ in size, which no transformer does
    let unlike = (ft.norm() / tf.norm()).ln().abs();
    if !(left < as_given && (unlike <= 0.02 * ratio.ln().hypot(shift) || left < as_given / 4.0)) {
        return LINE;
    }
    if turns {
        return Reading {
            tap: Some((ratio, shift)),
            unclear: false,
        };
    }
    let (is_ratio, unclear) = if series.re.abs() <= NO_RESISTANCE * series.norm() {
        let is_ratio = legs[0].im * legs[1].im < 0.0;
        (is_ratio, !is_ratio)
    } else {
        let square = ratio * ratio;
        let of_a_ratio = (legs[1] - legs[0] * square).re / (series.re * (square - 1.0));
        let from_one = (of_a_ratio - 1.0).abs();
        if legs.iter().any(|leg| leg.re < 0.0) {
            let clear = of_a_ratio <= 0.1 || from_one <= 0.1 || from_one >= 1.0;
            (from_one <= 0.5, !clear)
        } else {
            (from_one <= 0.02, false)
        }
    };
    Reading {
        tap: is_ratio.then_some((ratio, 0.0)),
        unclear: unclear && off > 1e-3,
    }
}

/// The ratio and the angle in radians, at the from-side, of the transformer
/// that the two-port `y` of an impedance element stands for, if it does
/// ([`read_two_port`]).
pub(crate) fn transformer_of(y: [Complex64; 4]) -> Option<(f64, f64)> {
    read_two_port(y).tap
}

/// Whether nothing tells if the two-port `y` of an impedance element is that of
/// a line or that of a transformer off its nominal ratio, where the ratio
/// would change a result by a thousandth. The charging of a transformer in a
/// MATPOWER case can outweigh what its ratio makes of the legs.
pub(crate) fn line_or_transformer(y: [Complex64; 4]) -> bool {
    read_two_port(y).unclear
}

/// What is less than this in an impedance element is rounding.
const SAME: f64 = 1e-9;

/// The network and where its buses went.
pub(crate) struct Rows<'a> {
    pub net: &'a Network,
    pub position_of_bus: &'a HashMap<i64, usize>,
    pub provenance: &'a mut Provenance,
    pub unsupplied: &'a HashMap<i64, usize>,
    pub no_load_current: crate::NoLoadCurrent,
    pub load_shares: crate::LoadShares,
    pub enforce_q_limits: bool,
    /// Set when the network is compiled for a fault: branches are then the
    /// impedances IEC 60909 prescribes.
    pub fault: Option<crate::short_circuit::Fault>,
    /// For a fault, the correction factor of every transformer by table
    /// position: from the beginning for those of power station units, and
    /// `K_T` for the others once they are compiled.
    pub trafo_factors: Vec<Option<f64>>,
    /// With [`LoadShares::PerBus`](crate::LoadShares::PerBus): for every row
    /// with loads, the sum of their shares (constant current of P and of Q,
    /// constant impedance of P and of Q) and their number.
    pub shares_at_row: Vec<Option<([f64; 4], usize)>>,
    /// What is worth a word about single elements.
    pub notes: Vec<(ElementRef, Note)>,
    /// The two-winding transformers with one bus out of service.
    pub hanging: Vec<Hanging>,
    /// The rows of the characteristic tables of transformers and of shunts.
    pub trafo_steps: ByStep,
    pub shunt_steps: ByStep,
}

/// A two-winding transformer in service of which one bus is out of service. It
/// is not part of the network, as in pandapower, and has a branch in no
/// sequence. An earthed star at its other bus joins that bus to earth all the
/// same: a delta is closed in itself, and the core is where it was.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Hanging {
    /// Its position in the table.
    pub position: usize,
    /// The winding at the bus in service: 0 for high, 1 for low voltage.
    pub side: usize,
    /// The row of that bus.
    pub row: usize,
    /// What tap changers make of the rated voltages of its two windings, as
    /// factors; or what is wrong with its data, which matters only to who
    /// asks for that way to earth.
    pub windings: Result<[f64; 2], CompileError>,
}

/// The rows of the characteristic table of transformers.
pub(crate) fn trafo_steps(net: &Network) -> ByStep {
    let table = &net.trafo_characteristics;
    ByStep::new(&table.id_characteristic, &table.step)
}

/// The rows of the characteristic table of shunts.
pub(crate) fn shunt_steps(net: &Network) -> ByStep {
    let table = &net.shunt_characteristics;
    ByStep::new(&table.id_characteristic, &table.step)
}

/// Something about an element that is modelled as pandapower does and that
/// whoever reads the results should know.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Note {
    /// A line or a switch between two buses of slightly different nominal
    /// voltage.
    StepOfNominalVoltage,
    /// A transformer whose rated voltages fit its buses better with two of
    /// them exchanged.
    BusesExchanged,
    /// An impedance element whose legs a fault leaves out, and that could be
    /// a line as well as a transformer.
    LineOrTransformer,
    /// A transformer that is marked as that of a power station unit, but that
    /// the generator at its low-voltage side does not name.
    UnitNotNamed,
    /// A tap changer that is away from its neutral position and changes
    /// nothing, for want of a value.
    TapWithoutEffect {
        /// The column without a value.
        missing: &'static str,
    },
    /// A characteristic table that gives a ratio or an angle to a tap changer
    /// at no side: they change nothing, and its short-circuit voltages do.
    TableWithoutSide,
    /// A tap position outside of the range given for it.
    TapOutOfRange {
        /// The column of the position.
        column: &'static str,
    },
}

/// The names of the columns of one tap changer.
struct TapNames {
    side: &'static str,
    kind: &'static str,
    pos: &'static str,
    neutral: &'static str,
    step_percent: &'static str,
    step_degree: &'static str,
}

const FIRST_TAP: TapNames = TapNames {
    side: "tap_side",
    kind: "tap_changer_type",
    pos: "tap_pos",
    neutral: "tap_neutral",
    step_percent: "tap_step_percent",
    step_degree: "tap_step_degree",
};

const SECOND_TAP: TapNames = TapNames {
    side: "tap2_side",
    kind: "tap2_changer_type",
    pos: "tap2_pos",
    neutral: "tap2_neutral",
    step_percent: "tap2_step_percent",
    step_degree: "tap2_step_degree",
};

impl Rows<'_> {
    /// Nominal voltage and row of the bus an element refers to; `None` for
    /// the row if that bus is out of service.
    pub(crate) fn bus(
        &self,
        element: ElementRef,
        column: &'static str,
        bus: i64,
    ) -> Result<(f64, Option<usize>), CompileError> {
        let position = *self
            .position_of_bus
            .get(&bus)
            .ok_or(CompileError::MissingBus {
                element,
                column,
                bus,
            })?;
        let vn_kv = nominal_voltage(&self.net.buses, position)?;
        Ok((vn_kv, self.provenance.row_of_bus(bus)))
    }

    /// Why a bus has no row.
    fn without_row(&self, bus: i64) -> Dropped {
        if self.unsupplied.contains_key(&bus) {
            Dropped::Unsupplied
        } else {
            Dropped::BusOutOfService
        }
    }

    /// Checks that both buses of a line or of a switch have one nominal
    /// voltage. A larger step is a transformer that is missing or a wrong
    /// bus, and per unit would carry the current across it without a word;
    /// a smaller one is worth one ([`Note::StepOfNominalVoltage`]).
    /// The pair is the column of the second bus and what is wrong with it.
    fn one_nominal_voltage(
        &mut self,
        element: ElementRef,
        buses: [i64; 2],
        (column, problem): (&'static str, &'static str),
    ) -> Result<(), CompileError> {
        let ends = buses.map(|bus| self.position_of_bus[&bus]);
        if !ends.iter().all(|&at| self.net.buses.in_service[at]) {
            return Ok(());
        }
        let [a, b] = ends.map(|at| self.net.buses.vn_kv[at]);
        if a.min(b) < 0.9 * a.max(b) {
            return Err(CompileError::BadValue {
                element,
                column,
                problem,
            });
        }
        if a != b {
            self.notes.push((element, Note::StepOfNominalVoltage));
        }
        Ok(())
    }

    /// A value that a power flow needs and a fault does not read: for a
    /// fault it is zero, whatever the table holds.
    fn for_power_flow(
        &self,
        value: f64,
        element: ElementRef,
        column: &'static str,
    ) -> Result<f64, CompileError> {
        if self.fault.is_some() {
            Ok(0.0)
        } else {
            finite(value, element, column)
        }
    }

    fn drop(&mut self, element: ElementRef, why: Dropped) {
        self.provenance.dropped.push((element, why));
    }
}

/// What is wrong with a transformer whose `vkr_percent` is above its
/// `vk_percent`.
pub(crate) const RESISTANCE_ABOVE_IMPEDANCE: &str =
    "exceeds vk_percent: the resistive part of an impedance cannot exceed the impedance";

pub(crate) fn finite(
    value: f64,
    element: ElementRef,
    column: &'static str,
) -> Result<f64, CompileError> {
    if value.is_finite() {
        Ok(value)
    } else {
        Err(CompileError::MissingValue { element, column })
    }
}

/// A line as a pi section.
pub(crate) fn line(
    rows: &mut Rows<'_>,
    i: usize,
    ends: &Ends,
) -> Result<Option<Branch>, CompileError> {
    let lines = &rows.net.lines;
    let element = ElementRef::new(Kind::Line, lines.index[i]);
    let ([Some(from), Some(to)], true) = (ends.rows, ends.kept) else {
        rows.drop(element, ends.dropped.unwrap_or(Dropped::Unsupplied));
        return Ok(None);
    };
    let (vn_from, _) = rows.bus(element, "from_bus", lines.from_bus[i])?;
    rows.bus(element, "to_bus", lines.to_bus[i])?;
    let parallel = lines.parallel[i];
    if parallel < 1 {
        return Err(CompileError::BadValue {
            element,
            column: "parallel",
            problem: "has to be at least 1",
        });
    }
    // Negative resistances and reactances occur in equivalents; a negative
    // length or rating is a mistake. For a fault the rating is not read.
    let quantities = [
        (lines.length_km[i], "length_km"),
        (lines.max_i_ka[i], "max_i_ka"),
        (lines.df[i], "df"),
    ];
    let read = if rows.fault.is_some() { 1 } else { 3 };
    for &(value, column) in &quantities[..read] {
        if value < 0.0 {
            return Err(CompileError::BadValue {
                element,
                column,
                problem: "has to be zero or positive",
            });
        }
    }
    rows.one_nominal_voltage(
        element,
        [lines.from_bus[i], lines.to_bus[i]],
        (
            "to_bus",
            "is a bus of another nominal voltage than from_bus, by more than 10 percent",
        ),
    )?;
    let mut parameters = LineParameters {
        length_km: finite(lines.length_km[i], element, "length_km")?,
        r_ohm_per_km: finite(lines.r_ohm_per_km[i], element, "r_ohm_per_km")?,
        x_ohm_per_km: finite(lines.x_ohm_per_km[i], element, "x_ohm_per_km")?,
        // for a fault a line is its series impedance
        c_nf_per_km: rows.for_power_flow(lines.c_nf_per_km[i], element, "c_nf_per_km")?,
        g_us_per_km: rows.for_power_flow(lines.g_us_per_km[i], element, "g_us_per_km")?,
    };
    if rows.fault.is_some_and(|fault| !fault.maximum) {
        // For the lowest currents the resistance is that at the temperature
        // the conductor reaches (IEC 60909-0, 5.3.3: 0.004 per kelvin from
        // 20 degrees).
        let end = finite(lines.endtemp_degree[i], element, "endtemp_degree")?;
        let factor = 1.0 + 0.004 * (end - 20.0);
        if !(factor.is_finite() && factor > 0.0) {
            return Err(CompileError::BadValue {
                element,
                column: "endtemp_degree",
                problem: "is not a temperature a conductor can have",
            });
        }
        parameters.r_ohm_per_km *= factor;
    }
    let setting = LineSetting {
        vn_from_kv: vn_from,
        parallel: parallel as f64,
        sn_mva: rows.net.sn_mva,
        f_hz: rows.net.f_hz,
    };
    let section = models::line(&parameters, &setting);
    if section.z.value() == Complex64::ZERO {
        return Err(CompileError::ZeroImpedance { element });
    }
    Ok(Some(Branch {
        element,
        from,
        to,
        y: section.y.map(Cx::value),
        x: section.z.im,
        ratio: 1.0,
        shift: 0.0,
        tap_shift: 0.0,
        windings: [1.0; 2],
        to_earth: Some(section.to_earth.map(Cx::value)),
    }))
}

/// A two-winding transformer: a T equivalent turned into a pi section, with
/// the tap changer and the vector group as a complex ratio at the
/// high-voltage side.
pub(crate) fn trafo(
    rows: &mut Rows<'_>,
    i: usize,
    ends: &Ends,
) -> Result<Option<Branch>, CompileError> {
    let element = ElementRef::new(Kind::Trafo, rows.net.trafos.index[i]);
    let ([Some(from), Some(to)], true) = (ends.rows, ends.kept) else {
        let reason = ends.dropped.unwrap_or(Dropped::Unsupplied);
        if reason == Dropped::BusOutOfService
            && let [Some(row), None] | [None, Some(row)] = ends.rows
        {
            // what is worth a word is so of what takes part only
            let notes = rows.notes.len();
            let windings = trafo_model(rows, i).map(|(model, _)| model.windings);
            rows.notes.truncate(notes);
            rows.hanging.push(Hanging {
                position: i,
                side: usize::from(ends.rows[0].is_none()),
                row,
                windings,
            });
        }
        rows.drop(element, reason);
        return Ok(None);
    };
    let (model, shift_degree) = trafo_model(rows, i)?;
    Ok(Some(Branch {
        element,
        from,
        to,
        y: model.y.map(Cx::value),
        x: model.z_pi.im,
        ratio: model.ratio,
        shift: model.shift_degree.to_radians(),
        tap_shift: (model.shift_degree - shift_degree).to_radians(),
        windings: model.windings,
        to_earth: None,
    }))
}

/// The model of the two-winding transformer at table position `i`, and the
/// phase shift of its vector group in degrees.
fn trafo_model(rows: &mut Rows<'_>, i: usize) -> Result<(TrafoModel<f64>, f64), CompileError> {
    let t = &rows.net.trafos;
    let element = ElementRef::new(Kind::Trafo, t.index[i]);
    let (vn_hv_bus, _) = rows.bus(element, "hv_bus", t.hv_bus[i])?;
    let (vn_lv_bus, _) = rows.bus(element, "lv_bus", t.lv_bus[i])?;
    let sn = finite(t.sn_mva[i], element, "sn_mva")?;
    let vn_hv_rated = finite(t.vn_hv_kv[i], element, "vn_hv_kv")?;
    let vn_lv_rated = finite(t.vn_lv_kv[i], element, "vn_lv_kv")?;
    for (value, column) in [
        (sn, "sn_mva"),
        (vn_hv_rated, "vn_hv_kv"),
        (vn_lv_rated, "vn_lv_kv"),
    ] {
        if value <= 0.0 {
            return Err(CompileError::BadValue {
                element,
                column,
                problem: "has to be positive",
            });
        }
    }
    if exchanged(&[vn_hv_rated, vn_lv_rated], &[vn_hv_bus, vn_lv_bus]) {
        rows.notes.push((element, Note::BusesExchanged));
    }
    let parallel = t.parallel[i];
    if parallel < 1 {
        return Err(CompileError::BadValue {
            element,
            column: "parallel",
            problem: "has to be at least 1",
        });
    }
    let parallel = parallel as f64;
    if rows.fault.is_none() && (t.df[i].is_nan() || t.df[i] <= 0.0) {
        return Err(CompileError::BadValue {
            element,
            column: "df",
            problem: "has to be positive",
        });
    }
    // The characteristic table, where one applies, gives ratio and angle of
    // the first tap changer and the short-circuit voltages at its position.
    // For a fault the tap changers are not read at all: the transformer is at
    // its principal tap, and its impedance is the rated one.
    let tabulated = if t.tap_dependency_table[i] && rows.fault.is_none() {
        Some(characteristic(
            rows,
            element,
            t.id_characteristic_table[i],
            t.tap_pos[i],
        )?)
    } else {
        None
    };
    let (first, first_values) = if rows.fault.is_some() {
        (None, TapParameters::none())
    } else {
        tap_changer(
            &mut rows.notes,
            element,
            &FIRST_TAP,
            TapColumns {
                kind: t.tap_changer_type[i].as_deref(),
                side: t.tap_side[i].as_deref(),
                pos: t.tap_pos[i],
                neutral: t.tap_neutral[i],
                range: [t.tap_min[i], t.tap_max[i]],
                step_percent: t.tap_step_percent[i],
                step_degree: t.tap_step_degree[i],
            },
            tabulated.map(|row| {
                (
                    rows.net.trafo_characteristics.voltage_ratio[row],
                    rows.net.trafo_characteristics.angle_deg[row],
                )
            }),
        )?
    };
    let (second, second_values) = if rows.fault.is_some() {
        (None, TapParameters::none())
    } else {
        tap_changer(
            &mut rows.notes,
            element,
            &SECOND_TAP,
            TapColumns {
                kind: t.tap2_changer_type[i].as_deref(),
                side: t.tap2_side[i].as_deref(),
                pos: t.tap2_pos[i],
                neutral: t.tap2_neutral[i],
                range: [t.tap2_min[i], t.tap2_max[i]],
                step_percent: t.tap2_step_percent[i],
                step_degree: t.tap2_step_degree[i],
            },
            None,
        )?
    };
    let from_table = |own: f64, column: &[f64]| from_row(element, tabulated, own, column);
    let vk = from_table(
        finite(t.vk_percent[i], element, "vk_percent")?,
        &rows.net.trafo_characteristics.vk_percent,
    )?;
    let vkr = from_table(
        finite(t.vkr_percent[i], element, "vkr_percent")?,
        &rows.net.trafo_characteristics.vkr_percent,
    )?;
    if vkr.abs() > vk.abs() {
        return Err(CompileError::BadValue {
            element,
            column: "vkr_percent",
            problem: RESISTANCE_ABOVE_IMPEDANCE,
        });
    }
    let mut parameters = TrafoParameters {
        sn_mva: sn,
        vn_hv_kv: vn_hv_rated,
        vn_lv_kv: vn_lv_rated,
        vk_percent: vk,
        vkr_percent: vkr,
        // for a fault there is no vector group and no magnetising branch, so
        // that it does not matter where between the windings one would be
        pfe_kw: rows.for_power_flow(t.pfe_kw[i], element, "pfe_kw")?,
        i0_percent: rows.for_power_flow(t.i0_percent[i], element, "i0_percent")?,
        shift_degree: rows.for_power_flow(t.shift_degree[i], element, "shift_degree")?,
        taps: [first_values, second_values],
        leakage_resistance_ratio_hv: rows.for_power_flow(
            t.leakage_resistance_ratio_hv[i],
            element,
            "leakage_resistance_ratio_hv",
        )?,
        leakage_reactance_ratio_hv: rows.for_power_flow(
            t.leakage_reactance_ratio_hv[i],
            element,
            "leakage_reactance_ratio_hv",
        )?,
    };
    let setting = TrafoSetting {
        vn_hv_bus_kv: vn_hv_bus,
        vn_lv_bus_kv: vn_lv_bus,
        parallel,
        sn_mva: rows.net.sn_mva,
        taps: [first, second],
        no_load_current: rows.no_load_current,
    };
    if let Some(fault) = rows.fault {
        let k_t = || fault.transformer_correction(vk, vkr, vn_lv_bus.min(vn_hv_bus));
        let factor = *rows.trafo_factors[i].get_or_insert_with(k_t);
        parameters.vk_percent *= factor;
        parameters.vkr_percent *= factor;
    }
    let model = models::trafo(&parameters, &setting);
    if !(model.ratio.is_finite() && model.ratio > 0.0) {
        return Err(CompileError::BadValue {
            element,
            column: "tap_pos",
            problem: "moves the winding voltage to zero or below",
        });
    }
    if model.z.value() == Complex64::ZERO {
        return Err(CompileError::ZeroImpedance { element });
    }
    Ok((model, parameters.shift_degree))
}

/// Whether the rated voltages of a transformer's windings fit the nominal
/// voltages of its buses better with two of the buses exchanged, by more than
/// 5 %. Voltages alone do not always show it: 345/138 kV entered the wrong way
/// round in a meshed network leaves them between 0.94 and 1.05 p.u.
fn exchanged(rated_kv: &[f64], nominal_kv: &[f64]) -> bool {
    let misfit = |winding: usize, bus: usize| (rated_kv[winding] / nominal_kv[bus]).ln().abs();
    let gain = |a, b| misfit(a, a) + misfit(b, b) - misfit(a, b) - misfit(b, a);
    (1..rated_kv.len()).any(|a| (0..a).any(|b| gain(a, b) > 1.05f64.ln()))
}

/// The columns of one tap changer.
struct TapColumns<'a> {
    kind: Option<&'a str>,
    side: Option<&'a str>,
    pos: f64,
    neutral: f64,
    /// Lowest and highest position.
    range: [f64; 2],
    step_percent: f64,
    step_degree: f64,
}

impl TapColumns<'_> {
    /// The column whose missing value keeps the tap changer from having an
    /// effect, if there is a tap changer and it is away from neutral.
    fn missing(&self, names: &TapNames) -> Option<&'static str> {
        let given = |text: Option<&str>| text.is_some_and(|text| !text.is_empty());
        let steps = |step: f64| step.is_finite() && step != 0.0;
        let described = given(self.kind) || steps(self.step_percent) || steps(self.step_degree);
        let neutral = if self.neutral.is_nan() {
            0.0
        } else {
            self.neutral
        };
        if !(described && self.pos.is_finite() && self.pos != neutral) {
            return None;
        }
        if !given(self.side) {
            Some(names.side)
        } else if !given(self.kind) {
            Some(names.kind)
        } else if self.kind == Some("Tabular") {
            Some("tap_dependency_table")
        } else if self.neutral.is_nan() {
            Some(names.neutral)
        } else if self.kind == Some("Ideal") {
            let none = self.step_percent.is_nan() && self.step_degree.is_nan();
            none.then_some(names.step_degree)
        } else {
            self.step_percent.is_nan().then_some(names.step_percent)
        }
    }

    fn out_of_range(&self) -> bool {
        self.pos < self.range[0] || self.pos > self.range[1]
    }
}

/// How a tap changer acts, and its values, from its columns; `names` are
/// theirs. `tabulated` is ratio and angle from a characteristic table, which
/// takes the place of the steps. What is worth a word goes to `notes`.
///
/// As in pandapower: a tap changer without a kind does nothing; `"Ratio"`
/// and `"Symmetrical"` add a voltage per step, at the angle `step_degree`;
/// `"Ideal"` turns the angle only.
fn tap_changer(
    notes: &mut Vec<(ElementRef, Note)>,
    element: ElementRef,
    names: &TapNames,
    columns: TapColumns<'_>,
    tabulated: Option<(f64, f64)>,
) -> Result<(Option<Tap>, TapParameters<f64>), CompileError> {
    let without_side = columns.side.is_none_or(str::is_empty);
    if let Some(values) = tabulated.filter(|_| without_side) {
        if values != (1.0, 0.0) {
            notes.push((element, Note::TableWithoutSide));
        }
    } else if let Some(missing) = columns.missing(names).filter(|_| tabulated.is_none()) {
        notes.push((element, Note::TapWithoutEffect { missing }));
    } else if columns.out_of_range() {
        notes.push((element, Note::TapOutOfRange { column: names.pos }));
    }
    let none = Ok((None, TapParameters::none()));
    let side = match columns.side {
        Some("hv") => TapSide::Hv,
        Some("lv") => TapSide::Lv,
        None | Some("") => return none,
        Some(_) => {
            return Err(CompileError::BadValue {
                element,
                column: names.side,
                problem: "has to be \"hv\" or \"lv\"",
            });
        }
    };
    let or_zero = |value: f64| if value.is_finite() { value } else { 0.0 };
    if let Some((ratio, degree)) = tabulated {
        let tap = Tap {
            side,
            neutral: 0.0,
            kind: TapKind::Tabulated { ratio, degree },
        };
        return Ok((Some(tap), TapParameters::none()));
    }
    // not given is one thing, infinite is a mistake
    if [
        columns.pos,
        columns.neutral,
        columns.step_percent,
        columns.step_degree,
    ]
    .iter()
    .any(|value| value.is_infinite())
    {
        return Err(CompileError::BadValue {
            element,
            column: names.kind,
            problem: "belongs to a tap changer with an infinite position, neutral position or step",
        });
    }
    if !(columns.pos.is_finite() && columns.neutral.is_finite()) {
        return none;
    }
    let values = TapParameters {
        pos: columns.pos,
        step_percent: or_zero(columns.step_percent),
        step_degree: or_zero(columns.step_degree),
    };
    let kind = match columns.kind {
        // "Tabular" without its table does nothing, as in pandapower
        None | Some("" | "Tabular") => return none,
        Some("Ratio" | "Symmetrical") => {
            // What is added along the winding must leave some of it. Beyond
            // that the ratio would be positive again and turned by 180
            // degrees: 12.5 percent per step where 1.25 was meant.
            let along = (values.pos - columns.neutral)
                * values.step_percent
                * values.step_degree.to_radians().cos()
                / 100.0;
            if along <= -1.0 {
                return Err(CompileError::BadValue {
                    element,
                    column: names.pos,
                    problem: "moves the winding voltage to zero or below",
                });
            }
            TapKind::Added
        }
        Some("Ideal") => {
            if values.step_percent != 0.0 && values.step_degree != 0.0 {
                return Err(CompileError::BadValue {
                    element,
                    column: names.kind,
                    problem: "is \"Ideal\", which takes a step in percent or in degrees, not both",
                });
            }
            // By steps of the voltage between two positions: a chord of the
            // circle on which the voltage turns, and that is at most twice
            // the voltage long.
            if ((values.pos - columns.neutral) * values.step_percent).abs() > 200.0 {
                return Err(CompileError::BadValue {
                    element,
                    column: names.pos,
                    problem: "turns the voltage by more than half a turn: the steps of an \"Ideal\" tap changer add up to more than 200 percent",
                });
            }
            TapKind::Ideal {
                in_degrees: values.step_degree != 0.0,
            }
        }
        Some(_) => {
            return Err(CompileError::BadValue {
                element,
                column: names.kind,
                problem: "has to be \"Ratio\", \"Symmetrical\", \"Ideal\" or \"Tabular\"",
            });
        }
    };
    let tap = Tap {
        side,
        neutral: columns.neutral,
        kind,
    };
    Ok((Some(tap), values))
}

/// The row of the transformer characteristic table for a characteristic and
/// a tap position.
fn characteristic(
    rows: &Rows<'_>,
    element: ElementRef,
    id: f64,
    step: f64,
) -> Result<usize, CompileError> {
    let table = &rows.net.trafo_characteristics;
    let bad = |problem| CompileError::BadValue {
        element,
        column: "id_characteristic_table",
        problem,
    };
    let row = match rows.trafo_steps.rows(id, step) {
        lookup::Rows::One(row) => row,
        lookup::Rows::None => {
            return Err(bad("and tap_pos have no row in trafo_characteristic_table"));
        }
        lookup::Rows::Several => {
            return Err(bad(
                "and tap_pos have more than one row in trafo_characteristic_table",
            ));
        }
    };
    if !(table.voltage_ratio[row].is_finite() && table.angle_deg[row].is_finite()) {
        return Err(bad(
            "and tap_pos lead to a row of trafo_characteristic_table without a voltage_ratio or an angle_deg",
        ));
    }
    Ok(row)
}

/// A short-circuit voltage: that of the row of the characteristic table, if
/// there is one and it holds a value, or the transformer's own.
fn from_row(
    element: ElementRef,
    row: Option<usize>,
    own: f64,
    column: &[f64],
) -> Result<f64, CompileError> {
    match row.map(|row| column[row]) {
        None => Ok(own),
        Some(value) if value.is_nan() => Ok(own),
        Some(value) if value.is_finite() => Ok(value),
        Some(_) => Err(CompileError::BadValue {
            element,
            column: "id_characteristic_table",
            problem: "and tap_pos lead to a row of trafo_characteristic_table with an infinite short-circuit voltage",
        }),
    }
}

/// A shunt as an admittance to earth: its row and its admittance in per unit.
pub(crate) fn shunt(
    rows: &mut Rows<'_>,
    i: usize,
) -> Result<Option<(usize, Complex64)>, CompileError> {
    let shunts = &rows.net.shunts;
    let element = ElementRef::new(Kind::Shunt, shunts.index[i]);
    let (vn_bus, row) = rows.bus(element, "bus", shunts.bus[i])?;
    if !shunts.in_service[i] {
        rows.drop(element, Dropped::OutOfService);
        return Ok(None);
    }
    let Some(row) = row else {
        let why = rows.without_row(shunts.bus[i]);
        rows.drop(element, why);
        return Ok(None);
    };
    // The powers are given at vn_kv of the shunt; without one, at the bus's.
    let vn = if shunts.vn_kv[i].is_nan() {
        vn_bus
    } else {
        shunts.vn_kv[i]
    };
    if vn <= 0.0 || vn.is_infinite() {
        return Err(CompileError::BadValue {
            element,
            column: "vn_kv",
            problem: "has to be positive",
        });
    }
    let parameters = shunt_parameters(rows.net, &rows.shunt_steps, i, element)?;
    let setting = ShuntSetting {
        vn_bus_kv: vn_bus,
        vn_kv: vn,
        sn_mva: rows.net.sn_mva,
    };
    rows.provenance.at_row[row].push(element);
    Ok(Some((row, models::shunt(&parameters, &setting).value())))
}

/// Adds loads, static generators, storages and motors to the scheduled
/// injections: the constant power to `s_sched`, the constant-current share
/// of loads to `i_sched`, their constant-impedance share, as an admittance
/// at its row, to `to_earth`.
pub(crate) fn injections(
    rows: &mut Rows<'_>,
    s_sched: &mut [Complex64],
    i_sched: &mut [Complex64],
    to_earth: &mut Vec<(usize, Complex64)>,
) -> Result<(), CompileError> {
    let net = rows.net;
    for i in 0..net.loads.len() {
        let loads = &net.loads;
        let element = ElementRef::new(Kind::Load, loads.index[i]);
        let (_, row) = rows.bus(element, "bus", loads.bus[i])?;
        let Some(row) = active(rows, element, loads.in_service[i], row, loads.bus[i]) else {
            continue;
        };
        // The shares of the load that follow the voltage: a constant
        // current grows with its magnitude, a constant impedance with its
        // square. The rest is constant power.
        let share = |value: f64, column: &'static str| Ok(finite(value, element, column)? / 100.0);
        let z = (
            share(loads.const_z_p_percent[i], "const_z_p_percent")?,
            share(loads.const_z_q_percent[i], "const_z_q_percent")?,
        );
        let c = (
            share(loads.const_i_p_percent[i], "const_i_p_percent")?,
            share(loads.const_i_q_percent[i], "const_i_q_percent")?,
        );
        let scale = finite(loads.scaling[i], element, "scaling")? / net.sn_mva;
        let p = finite(loads.p_mw[i], element, "p_mw")? * scale;
        let q = finite(loads.q_mvar[i], element, "q_mvar")? * scale;
        if c.0 + z.0 > 1.0 || c.1 + z.1 > 1.0 {
            return Err(CompileError::BadValue {
                element,
                column: "const_z_p_percent",
                problem: "and the constant-current share add up to more than 100 percent",
            });
        }
        match rows.load_shares {
            crate::LoadShares::PerLoad => {
                s_sched[row] -= Complex64::new(p * (1.0 - z.0 - c.0), q * (1.0 - z.1 - c.1));
                if c != (0.0, 0.0) {
                    i_sched[row] -= Complex64::new(p * c.0, q * c.1);
                }
                if z != (0.0, 0.0) {
                    to_earth.push((row, Complex64::new(p * z.0, -q * z.1)));
                }
            }
            // The whole load counts as constant power here; the shares are
            // applied per row once everything at the row is known.
            crate::LoadShares::PerBus => {
                s_sched[row] -= Complex64::new(p, q);
                let (sum, count) = rows.shares_at_row[row].get_or_insert(([0.0; 4], 0));
                for (total, share) in sum.iter_mut().zip([c.0, c.1, z.0, z.1]) {
                    *total += share;
                }
                *count += 1;
            }
        }
    }
    for i in 0..net.sgens.len() {
        let sgens = &net.sgens;
        let element = ElementRef::new(Kind::Sgen, sgens.index[i]);
        let (_, row) = rows.bus(element, "bus", sgens.bus[i])?;
        let Some(row) = active(rows, element, sgens.in_service[i], row, sgens.bus[i]) else {
            continue;
        };
        let scaling = finite(sgens.scaling[i], element, "scaling")?;
        let s = Complex64::new(
            finite(sgens.p_mw[i], element, "p_mw")?,
            sgen_q(net, i, rows.enforce_q_limits, element)?,
        );
        s_sched[row] += s * (scaling / net.sn_mva);
    }
    for i in 0..net.storages.len() {
        let t = &net.storages;
        let element = ElementRef::new(Kind::Storage, t.index[i]);
        let (_, row) = rows.bus(element, "bus", t.bus[i])?;
        let Some(row) = active(rows, element, t.in_service[i], row, t.bus[i]) else {
            continue;
        };
        let s = Complex64::new(
            finite(t.p_mw[i], element, "p_mw")?,
            finite(t.q_mvar[i], element, "q_mvar")?,
        ) * finite(t.scaling[i], element, "scaling")?;
        s_sched[row] -= s / net.sn_mva;
    }
    for i in 0..net.motors.len() {
        let element = ElementRef::new(Kind::Motor, net.motors.index[i]);
        let (_, row) = rows.bus(element, "bus", net.motors.bus[i])?;
        let in_service = net.motors.in_service[i];
        let Some(row) = active(rows, element, in_service, row, net.motors.bus[i]) else {
            continue;
        };
        s_sched[row] -= motor_power(net, i, element)? / net.sn_mva;
    }
    Ok(())
}

/// Refuses reactive limits that exclude everything: a lowest value above the
/// highest, or infinite on the wrong side. `NaN`, and infinite on its own
/// side, is no limit.
fn check_reactive_range(
    element: ElementRef,
    [low_column, high_column]: [&'static str; 2],
    [low, high]: [f64; 2],
) -> Result<(), CompileError> {
    let bad = |column, problem| {
        Err(CompileError::BadValue {
            element,
            column,
            problem,
        })
    };
    if low == f64::INFINITY {
        bad(
            low_column,
            "is infinite, which no reactive power reaches; no limit is -inf or no value",
        )
    } else if high == f64::NEG_INFINITY {
        bad(
            high_column,
            "is -infinite, below which no reactive power lies; no limit is inf or no value",
        )
    } else if low > high {
        bad(
            low_column,
            "is above the highest value; generation counts as positive",
        )
    } else {
        Ok(())
    }
}

/// The reactive power of a static generator in Mvar, before scaling: within
/// its limits if limits are enforced.
pub(crate) fn sgen_q(
    net: &Network,
    i: usize,
    enforce_q_limits: bool,
    element: ElementRef,
) -> Result<f64, CompileError> {
    let t = &net.sgens;
    let mut q = finite(t.q_mvar[i], element, "q_mvar")?;
    if enforce_q_limits {
        check_reactive_range(
            element,
            ["min_q_mvar", "max_q_mvar"],
            [t.min_q_mvar[i], t.max_q_mvar[i]],
        )?;
        // a limit that is not given does not bind
        if t.min_q_mvar[i].is_finite() {
            q = q.max(t.min_q_mvar[i]);
        }
        if t.max_q_mvar[i].is_finite() {
            q = q.min(t.max_q_mvar[i]);
        }
    }
    Ok(q)
}

/// What a motor takes in MVA: its mechanical power over its efficiency, at
/// its power factor.
pub(crate) fn motor_power(
    net: &Network,
    i: usize,
    element: ElementRef,
) -> Result<Complex64, CompileError> {
    let t = &net.motors;
    let efficiency = finite(t.efficiency_percent[i], element, "efficiency_percent")?;
    let cos_phi = finite(t.cos_phi[i], element, "cos_phi")?;
    if efficiency <= 0.0 {
        return Err(CompileError::BadValue {
            element,
            column: "efficiency_percent",
            problem: "has to be positive",
        });
    }
    if !(cos_phi > 0.0 && cos_phi <= 1.0) {
        return Err(CompileError::BadValue {
            element,
            column: "cos_phi",
            problem: "has to be above 0 and at most 1",
        });
    }
    let p = finite(t.pn_mech_mw[i], element, "pn_mech_mw")? / efficiency
        * finite(t.loading_percent[i], element, "loading_percent")?
        * finite(t.scaling[i], element, "scaling")?;
    let apparent = p / cos_phi;
    Ok(Complex64::new(p, (apparent * apparent - p * p).sqrt()))
}

/// What the two ends of a DC line feed in, in MW: at the from-side and at
/// the to-side. The receiving end gets the power less the losses.
pub(crate) fn dcline_powers(
    net: &Network,
    i: usize,
    element: ElementRef,
) -> Result<[f64; 2], CompileError> {
    let t = &net.dclines;
    let p = finite(t.p_mw[i], element, "p_mw")?;
    let delivered = p.abs() * (1.0 - finite(t.loss_percent[i], element, "loss_percent")? / 100.0)
        - finite(t.loss_mw[i], element, "loss_mw")?;
    Ok(if p > 0.0 {
        [-p.abs(), delivered]
    } else {
        [delivered, -p.abs()]
    })
}

/// The row of an element that takes part, recorded; `None`, with the reason
/// recorded, for one that does not.
pub(crate) fn active(
    rows: &mut Rows<'_>,
    element: ElementRef,
    in_service: bool,
    row: Option<usize>,
    bus: i64,
) -> Option<usize> {
    if !in_service {
        rows.drop(element, Dropped::OutOfService);
        return None;
    }
    let Some(row) = row else {
        let why = rows.without_row(bus);
        rows.drop(element, why);
        return None;
    };
    rows.provenance.at_row[row].push(element);
    Some(row)
}

/// Bus types and the flat start vector from external grids and generators;
/// adds the active power of the generators to the scheduled injections.
pub(crate) fn setpoints(
    rows: &mut Rows<'_>,
    s_sched: &mut [Complex64],
) -> Result<(Vec<BusType>, Vec<Complex64>), CompileError> {
    let net = rows.net;
    let n = s_sched.len();
    let mut bus_types = vec![BusType::Pq; n];
    let mut v_start = vec![Complex64::ONE; n];
    // Who set the voltage of a row, and to what.
    let mut set_by: Vec<Option<(ElementRef, f64)>> = vec![None; n];
    // Which external grid set the angle of a row, and to what, in degrees.
    let mut angle_by: Vec<Option<(ElementRef, f64)>> = vec![None; n];
    // 0.42 kV / 0.4 kV and 1.05 are the same setpoint.
    let differ = |a: f64, b: f64| (a - b).abs() > 1e-9;
    // and so are 0 and 360 degrees
    let turned = |a: f64, b: f64| {
        let left = a - b;
        (left - 360.0 * (left / 360.0).round()).abs() > 1e-9
    };

    let mut control = |rows: &Rows<'_>,
                       row: usize,
                       element: ElementRef,
                       (column, vm): (&'static str, f64),
                       angle: Option<f64>,
                       bus_types: &mut [BusType],
                       v_start: &mut [Complex64]| {
        if !(vm.is_finite() && vm > 0.0) {
            return Err(CompileError::BadValue {
                element,
                column,
                problem: "has to be a positive voltage",
            });
        }
        if let Some((first, first_vm)) = set_by[row] {
            if differ(first_vm, vm) {
                return Err(CompileError::ConflictingSetpoints {
                    bus: rows.provenance.bus_of_row[row],
                    first: (first, first_vm),
                    second: (element, vm),
                });
            }
        } else {
            set_by[row] = Some((element, vm));
        }
        match angle {
            Some(angle) => {
                bus_types[row] = BusType::Ref;
                v_start[row] = Complex64::from_polar(vm, angle);
            }
            None if bus_types[row] != BusType::Ref => {
                bus_types[row] = BusType::Pv;
                v_start[row] = Complex64::from_polar(vm, 0.0);
            }
            None => {}
        }
        Ok(())
    };

    for i in 0..net.ext_grids.len() {
        let grids = &net.ext_grids;
        let element = ElementRef::new(Kind::ExtGrid, grids.index[i]);
        let (_, row) = rows.bus(element, "bus", grids.bus[i])?;
        let Some(row) = active(rows, element, grids.in_service[i], row, grids.bus[i]) else {
            continue;
        };
        let degrees = finite(grids.va_degree[i], element, "va_degree")?;
        match angle_by[row] {
            Some((first, first_degrees)) if turned(first_degrees, degrees) => {
                return Err(CompileError::ConflictingAngles {
                    bus: rows.provenance.bus_of_row[row],
                    first: (first, first_degrees),
                    second: (element, degrees),
                });
            }
            Some(_) => {}
            None => angle_by[row] = Some((element, degrees)),
        }
        let angle = degrees.to_radians();
        control(
            rows,
            row,
            element,
            ("vm_pu", grids.vm_pu[i]),
            Some(angle),
            &mut bus_types,
            &mut v_start,
        )?;
    }
    for i in 0..net.gens.len() {
        let gens = &net.gens;
        let element = ElementRef::new(Kind::Gen, gens.index[i]);
        let (_, row) = rows.bus(element, "bus", gens.bus[i])?;
        let Some(row) = active(rows, element, gens.in_service[i], row, gens.bus[i]) else {
            continue;
        };
        // the ranges count even where limits are not enforced: they decide
        // what each of several machines at a bus feeds in
        check_reactive_range(
            element,
            ["min_q_mvar", "max_q_mvar"],
            [gens.min_q_mvar[i], gens.max_q_mvar[i]],
        )?;
        let p =
            finite(gens.p_mw[i], element, "p_mw")? * finite(gens.scaling[i], element, "scaling")?;
        s_sched[row] += Complex64::new(p / net.sn_mva, 0.0);
        // A slack generator holds the angle 0, unless an external grid at
        // its bus has set one already.
        let angle = gens.slack[i].then(|| match angle_by[row] {
            Some((_, degrees)) => degrees.to_radians(),
            None => 0.0,
        });
        control(
            rows,
            row,
            element,
            ("vm_pu", gens.vm_pu[i]),
            angle,
            &mut bus_types,
            &mut v_start,
        )?;
    }
    // A DC line holds the voltage at both of its ends, like two generators.
    for i in 0..net.dclines.len() {
        let t = &net.dclines;
        let element = ElementRef::new(Kind::Dcline, t.index[i]);
        let powers = if t.in_service[i] {
            check_reactive_range(
                element,
                ["min_q_from_mvar", "max_q_from_mvar"],
                [t.min_q_from_mvar[i], t.max_q_from_mvar[i]],
            )?;
            check_reactive_range(
                element,
                ["min_q_to_mvar", "max_q_to_mvar"],
                [t.min_q_to_mvar[i], t.max_q_to_mvar[i]],
            )?;
            dcline_powers(net, i, element)?
        } else {
            [0.0; 2]
        };
        let ends = [
            ("from_bus", t.from_bus[i], ("vm_from_pu", t.vm_from_pu[i])),
            ("to_bus", t.to_bus[i], ("vm_to_pu", t.vm_to_pu[i])),
        ];
        for (side, (column, bus, vm)) in ends.into_iter().enumerate() {
            let (_, row) = rows.bus(element, column, bus)?;
            let Some(row) = active(rows, element, t.in_service[i], row, bus) else {
                continue;
            };
            s_sched[row] += Complex64::new(powers[side] / net.sn_mva, 0.0);
            control(rows, row, element, vm, None, &mut bus_types, &mut v_start)?;
        }
    }
    Ok((bus_types, v_start))
}

/// An impedance.
pub(crate) fn impedance(
    rows: &mut Rows<'_>,
    i: usize,
    ends: &Ends,
) -> Result<Option<Branch>, CompileError> {
    let t = &rows.net.impedances;
    let element = ElementRef::new(Kind::Impedance, t.index[i]);
    let ([Some(from), Some(to)], true) = (ends.rows, ends.kept) else {
        rows.drop(element, ends.dropped.unwrap_or(Dropped::Unsupplied));
        return Ok(None);
    };
    // the currents of the results are in kA
    rows.bus(element, "from_bus", t.from_bus[i])?;
    rows.bus(element, "to_bus", t.to_bus[i])?;
    let parameters = impedance_parameters(rows.net, i)?;
    let section = models::impedance(&parameters, rows.net.sn_mva);
    let mut legs = section.to_earth.map(Cx::value);
    let mut branch = Branch {
        element,
        from,
        to,
        y: section.y.map(Cx::value),
        x: section.z.im,
        ratio: 1.0,
        shift: 0.0,
        tap_shift: 0.0,
        windings: [1.0; 2],
        to_earth: None,
    };
    if let Some((ratio, shift)) = transformer_of(branch.y) {
        (branch.ratio, branch.shift) = (ratio, shift);
        branch.x = branch.series_and_earth().0[0].inv().im;
    }
    if rows.fault.is_some() {
        if line_or_transformer(branch.y) {
            rows.notes.push((element, Note::LineOrTransformer));
        }
        // What it has to earth is left out for a fault, as shunts and the
        // charging of lines are.
        let ([from, to], _) = branch.series_and_earth();
        branch.y[0] = from / (branch.ratio * branch.ratio);
        branch.y[3] = to;
        legs = [Complex64::ZERO; 2];
    }
    branch.to_earth = branch.if_a_pi_section(legs);
    Ok(Some(branch))
}

/// The values of the impedance element at table position `i`.
fn impedance_parameters(net: &Network, i: usize) -> Result<ImpedanceParameters<f64>, CompileError> {
    let t = &net.impedances;
    let element = ElementRef::new(Kind::Impedance, t.index[i]);
    let sn = finite(t.sn_mva[i], element, "sn_mva")?;
    if sn <= 0.0 {
        return Err(CompileError::BadValue {
            element,
            column: "sn_mva",
            problem: "has to be positive",
        });
    }
    let parameters = ImpedanceParameters {
        rft_pu: finite(t.rft_pu[i], element, "rft_pu")?,
        xft_pu: finite(t.xft_pu[i], element, "xft_pu")?,
        rtf_pu: finite(t.rtf_pu[i], element, "rtf_pu")?,
        xtf_pu: finite(t.xtf_pu[i], element, "xtf_pu")?,
        gf_pu: finite(t.gf_pu[i], element, "gf_pu")?,
        bf_pu: finite(t.bf_pu[i], element, "bf_pu")?,
        gt_pu: finite(t.gt_pu[i], element, "gt_pu")?,
        bt_pu: finite(t.bt_pu[i], element, "bt_pu")?,
        sn_mva: sn,
    };
    if (parameters.rft_pu == 0.0 && parameters.xft_pu == 0.0)
        || (parameters.rtf_pu == 0.0 && parameters.xtf_pu == 0.0)
    {
        return Err(CompileError::ZeroImpedance { element });
    }
    Ok(parameters)
}

/// Whether the impedance element at table position `i` stands for a
/// transformer: it has a ratio, turns the phases, or lies between two nominal
/// voltages. One whose values are unusable is taken for none; what is wrong
/// with it is said where it is compiled.
pub(crate) fn impedance_is_a_transformer(net: &Network, i: usize, nominal_kv: [f64; 2]) -> bool {
    let [from, to] = nominal_kv;
    from != to
        || impedance_parameters(net, i).is_ok_and(|parameters| {
            let y = models::impedance(&parameters, net.sn_mva).y;
            transformer_of(y.map(Cx::value)).is_some()
        })
}

/// The branches of a three-winding transformer to the sides that take part,
/// and the row of its star point.
pub(crate) type Trafo3wParts = ([Option<Branch>; 3], usize);

/// A three-winding transformer: its three branches (high voltage to star
/// point, star point to medium voltage, star point to low voltage) and the
/// row of its star point.
pub(crate) fn trafo3w(
    rows: &mut Rows<'_>,
    i: usize,
    placed: &Result<crate::topology::Star, Dropped>,
) -> Result<Option<Trafo3wParts>, CompileError> {
    let t = &rows.net.trafo3ws;
    let element = ElementRef::new(Kind::Trafo3w, t.index[i]);
    let (sides, star) = match placed {
        Ok(placed) => *placed,
        Err(why) => {
            rows.drop(element, *why);
            return Ok(None);
        }
    };
    let (vn_hv, _) = rows.bus(element, "hv_bus", t.hv_bus[i])?;
    let (vn_mv, _) = rows.bus(element, "mv_bus", t.mv_bus[i])?;
    let (vn_lv, _) = rows.bus(element, "lv_bus", t.lv_bus[i])?;
    let positive = |value: f64, column: &'static str| {
        let value = finite(value, element, column)?;
        if value > 0.0 {
            Ok(value)
        } else {
            Err(CompileError::BadValue {
                element,
                column,
                problem: "has to be positive",
            })
        }
    };
    let winding = match t.tap_side[i].as_deref() {
        Some("hv") => Some(Winding::Hv),
        Some("mv") => Some(Winding::Mv),
        Some("lv") => Some(Winding::Lv),
        None | Some("") => None,
        Some(_) => {
            return Err(CompileError::BadValue {
                element,
                column: "tap_side",
                problem: "has to be \"hv\", \"mv\" or \"lv\"",
            });
        }
    };
    // for a fault the tap changer is not read, as for two windings
    let tabulated = if t.tap_dependency_table[i] && rows.fault.is_none() {
        Some(characteristic(
            rows,
            element,
            t.id_characteristic_table[i],
            t.tap_pos[i],
        )?)
    } else {
        None
    };
    let away = t.tap_pos[i].is_finite() && t.tap_pos[i] != t.tap_neutral[i];
    if rows.fault.is_none()
        && t.tap_at_star_point[i]
        && winding.is_some()
        && (away || tabulated.is_some())
    {
        return Err(CompileError::Unsupported {
            element,
            what: "a tap changer at the star point (tap_at_star_point)",
        });
    }
    // At the terminal: towards the high-voltage bus on the first branch,
    // towards the other bus on the second and third.
    let (tap, tap_values) = if rows.fault.is_some() {
        (None, TapParameters::none())
    } else {
        tap_changer(
            &mut rows.notes,
            element,
            &FIRST_TAP,
            TapColumns {
                kind: t.tap_changer_type[i].as_deref(),
                side: winding.map(|winding| if winding == Winding::Hv { "hv" } else { "lv" }),
                pos: t.tap_pos[i],
                neutral: t.tap_neutral[i],
                range: [t.tap_min[i], t.tap_max[i]],
                step_percent: t.tap_step_percent[i],
                step_degree: t.tap_step_degree[i],
            },
            tabulated.map(|row| {
                (
                    rows.net.trafo_characteristics.voltage_ratio[row],
                    rows.net.trafo_characteristics.angle_deg[row],
                )
            }),
        )?
    };
    let tap = winding.zip(tap);
    let from_table = |own: f64, column: &[f64]| from_row(element, tabulated, own, column);
    let table = &rows.net.trafo_characteristics;
    let loss_side = match t.loss_side[i].as_deref() {
        None | Some("hv") => Winding::Hv,
        Some("mv") => Winding::Mv,
        Some("lv") => Winding::Lv,
        Some(_) => {
            return Err(CompileError::BadValue {
                element,
                column: "loss_side",
                problem: "has to be \"hv\", \"mv\" or \"lv\"",
            });
        }
    };
    let mut parameters = Trafo3wParameters {
        sn_mva: [
            positive(t.sn_hv_mva[i], "sn_hv_mva")?,
            positive(t.sn_mv_mva[i], "sn_mv_mva")?,
            positive(t.sn_lv_mva[i], "sn_lv_mva")?,
        ],
        vn_kv: [
            positive(t.vn_hv_kv[i], "vn_hv_kv")?,
            positive(t.vn_mv_kv[i], "vn_mv_kv")?,
            positive(t.vn_lv_kv[i], "vn_lv_kv")?,
        ],
        vk_percent: [
            from_table(
                finite(t.vk_hv_percent[i], element, "vk_hv_percent")?,
                &table.vk_hv_percent,
            )?,
            from_table(
                finite(t.vk_mv_percent[i], element, "vk_mv_percent")?,
                &table.vk_mv_percent,
            )?,
            from_table(
                finite(t.vk_lv_percent[i], element, "vk_lv_percent")?,
                &table.vk_lv_percent,
            )?,
        ],
        vkr_percent: [
            from_table(
                finite(t.vkr_hv_percent[i], element, "vkr_hv_percent")?,
                &table.vkr_hv_percent,
            )?,
            from_table(
                finite(t.vkr_mv_percent[i], element, "vkr_mv_percent")?,
                &table.vkr_mv_percent,
            )?,
            from_table(
                finite(t.vkr_lv_percent[i], element, "vkr_lv_percent")?,
                &table.vkr_lv_percent,
            )?,
        ],
        pfe_kw: rows.for_power_flow(t.pfe_kw[i], element, "pfe_kw")?,
        i0_percent: rows.for_power_flow(t.i0_percent[i], element, "i0_percent")?,
        shift_degree: [
            rows.for_power_flow(t.shift_mv_degree[i], element, "shift_mv_degree")?,
            rows.for_power_flow(t.shift_lv_degree[i], element, "shift_lv_degree")?,
        ],
        tap: tap_values,
    };
    if exchanged(&parameters.vn_kv, &[vn_hv, vn_mv, vn_lv]) {
        rows.notes.push((element, Note::BusesExchanged));
    }
    if let Some(fault) = rows.fault {
        // A factor K_T for every pair of windings, with the voltage factor
        // of the lower voltage of the pair: high to medium, medium to low,
        // high to low.
        let lower_kv = [vn_hv.min(vn_mv), vn_mv.min(vn_lv), vn_hv.min(vn_lv)];
        for (k, vn_kv) in lower_kv.into_iter().enumerate() {
            let factor = fault.transformer_correction(
                parameters.vk_percent[k],
                parameters.vkr_percent[k],
                vn_kv,
            );
            parameters.vk_percent[k] *= factor;
            parameters.vkr_percent[k] *= factor;
        }
    }
    for (k, column) in ["vkr_hv_percent", "vkr_mv_percent", "vkr_lv_percent"]
        .into_iter()
        .enumerate()
    {
        if parameters.vkr_percent[k].abs() > parameters.vk_percent[k].abs() {
            return Err(CompileError::BadValue {
                element,
                column,
                problem: "exceeds the short-circuit voltage of its side: the resistive part of an impedance cannot exceed the impedance",
            });
        }
    }
    let setting = Trafo3wSetting {
        vn_bus_kv: [vn_hv, vn_mv, vn_lv],
        sn_mva: rows.net.sn_mva,
        tap,
        loss_side,
        no_load_current: rows.no_load_current,
    };
    let models = models::trafo3w(&parameters, &setting);
    let mut parts = [None, None, None];
    for (k, model) in models.iter().enumerate() {
        // A side at a bus out of service is left out, as in pandapower.
        let Some(side) = sides[k] else { continue };
        let (from, to) = if k == 0 { (side, star) } else { (star, side) };
        if model.z.value() == Complex64::ZERO {
            return Err(CompileError::ZeroImpedance { element });
        }
        if !(model.ratio.is_finite() && model.ratio > 0.0) {
            return Err(CompileError::BadValue {
                element,
                column: "tap_pos",
                problem: "moves the winding voltage to zero or below",
            });
        }
        let vector_group = [0.0, parameters.shift_degree[0], parameters.shift_degree[1]][k];
        parts[k] = Some(Branch {
            element,
            from,
            to,
            y: model.y.map(Cx::value),
            x: model.z_pi.im,
            ratio: model.ratio,
            shift: model.shift_degree.to_radians(),
            tap_shift: (model.shift_degree - vector_group).to_radians(),
            windings: model.windings,
            to_earth: None,
        });
    }
    Ok(Some((parts, star)))
}

/// The branch of an extended ward from its bus to its voltage source, and
/// the voltage the source holds. A fault leaves the ward out: the branch
/// ends blind then, and what stands for its values changes no current.
pub(crate) fn xward_branch(
    rows: &mut Rows<'_>,
    i: usize,
    placed: &Result<[usize; 2], Dropped>,
) -> Result<Option<(Branch, f64)>, CompileError> {
    let t = &rows.net.xwards;
    let element = ElementRef::new(Kind::Xward, t.index[i]);
    let (vn_bus, _) = rows.bus(element, "bus", t.bus[i])?;
    let Ok([bus, source]) = *placed else {
        return Ok(None); // recorded with its ward part
    };
    let (z, vm) = if rows.fault.is_some() {
        (Complex64::I, 1.0)
    } else {
        let base_z = vn_bus * vn_bus / rows.net.sn_mva;
        let z = Complex64::new(
            finite(t.r_ohm[i], element, "r_ohm")?,
            finite(t.x_ohm[i], element, "x_ohm")?,
        ) / base_z;
        (z, t.vm_pu[i])
    };
    if z == Complex64::ZERO {
        return Err(CompileError::ZeroImpedance { element });
    }
    if !(vm.is_finite() && vm > 0.0) {
        return Err(CompileError::BadValue {
            element,
            column: "vm_pu",
            problem: "has to be a positive voltage",
        });
    }
    let ys = z.inv();
    Ok(Some((
        Branch {
            element,
            from: bus,
            to: source,
            y: [ys, -ys, -ys, ys],
            x: z.im,
            ratio: 1.0,
            shift: 0.0,
            tap_shift: 0.0,
            windings: [1.0; 2],
            to_earth: Some([Complex64::ZERO; 2]),
        },
        vm,
    )))
}

/// The ward part of wards and extended wards: for each that takes part its
/// row, its admittance to earth and its constant power, per unit.
pub(crate) fn wards(
    rows: &mut Rows<'_>,
) -> Result<Vec<(usize, Complex64, Complex64)>, CompileError> {
    let net = rows.net;
    let sn = net.sn_mva;
    let mut out = Vec::new();
    let mut ward = |rows: &mut Rows<'_>,
                    element: ElementRef,
                    bus: i64,
                    in_service: bool,
                    values: [f64; 4]|
     -> Result<(), CompileError> {
        let (_, row) = rows.bus(element, "bus", bus)?;
        let Some(row) = active(rows, element, in_service, row, bus) else {
            return Ok(());
        };
        let [ps, qs, pz, qz] = values;
        out.push((
            row,
            Complex64::new(
                finite(pz, element, "pz_mw")?,
                -finite(qz, element, "qz_mvar")?,
            ) / sn,
            Complex64::new(
                finite(ps, element, "ps_mw")?,
                finite(qs, element, "qs_mvar")?,
            ) / sn,
        ));
        Ok(())
    };
    for i in 0..net.wards.len() {
        let t = &net.wards;
        ward(
            rows,
            ElementRef::new(Kind::Ward, t.index[i]),
            t.bus[i],
            t.in_service[i],
            [t.ps_mw[i], t.qs_mvar[i], t.pz_mw[i], t.qz_mvar[i]],
        )?;
    }
    for i in 0..net.xwards.len() {
        let t = &net.xwards;
        ward(
            rows,
            ElementRef::new(Kind::Xward, t.index[i]),
            t.bus[i],
            t.in_service[i],
            [t.ps_mw[i], t.qs_mvar[i], t.pz_mw[i], t.qz_mvar[i]],
        )?;
    }
    Ok(out)
}

/// The powers and the step of a shunt. With a characteristic table: what the
/// table gives for the step the shunt is at, as one step.
pub(crate) fn shunt_parameters(
    net: &Network,
    steps: &ByStep,
    i: usize,
    element: ElementRef,
) -> Result<ShuntParameters<f64>, CompileError> {
    let t = &net.shunts;
    let step = finite(t.step[i], element, "step")?;
    if !t.step_dependency_table[i] {
        return Ok(ShuntParameters {
            p_mw: finite(t.p_mw[i], element, "p_mw")?,
            q_mvar: finite(t.q_mvar[i], element, "q_mvar")?,
            step,
        });
    }
    let id = t.id_characteristic_table[i];
    if !id.is_finite() {
        return Err(CompileError::MissingValue {
            element,
            column: "id_characteristic_table",
        });
    }
    let table = &net.shunt_characteristics;
    let bad = |problem| CompileError::BadValue {
        element,
        column: "id_characteristic_table",
        problem,
    };
    let row = match steps.rows(id, step) {
        lookup::Rows::One(row) => row,
        lookup::Rows::None => {
            return Err(bad("and step have no row in shunt_characteristic_table"));
        }
        lookup::Rows::Several => {
            return Err(bad(
                "and step have more than one row in shunt_characteristic_table",
            ));
        }
    };
    if !table.q_mvar[row].is_finite() {
        return Err(bad(
            "and step lead to a row of shunt_characteristic_table without a q_mvar",
        ));
    }
    if table.p_mw[row].is_infinite() {
        return Err(bad(
            "and step lead to a row of shunt_characteristic_table with an infinite p_mw",
        ));
    }
    Ok(ShuntParameters {
        // losses that are not given are none
        p_mw: if table.p_mw[row].is_nan() {
            0.0
        } else {
            table.p_mw[row]
        },
        q_mvar: table.q_mvar[row],
        step: 1.0,
    })
}

/// How pandapower splits the impedance of a switch: twice as much
/// resistance as reactance (its option `switch_rx_ratio`, at its default).
const SWITCH_R_OVER_X: f64 = 2.0;

/// A closed switch with an impedance between two buses, as a branch.
pub(crate) fn switch(
    rows: &mut Rows<'_>,
    i: usize,
    (from, to): (usize, usize),
) -> Result<Branch, CompileError> {
    let t = &rows.net.switches;
    let element = ElementRef::new(Kind::Switch, t.index[i]);
    let (vn, _) = rows.bus(element, "bus", t.bus[i])?;
    rows.bus(element, "element", t.element[i])?;
    rows.one_nominal_voltage(
        element,
        [t.bus[i], t.element[i]],
        (
            "element",
            "is a bus of another nominal voltage than bus, by more than 10 percent",
        ),
    )?;
    let z = finite(t.z_ohm[i], element, "z_ohm")? / (vn * vn / rows.net.sn_mva);
    let length = (1.0 + SWITCH_R_OVER_X * SWITCH_R_OVER_X).sqrt();
    let z = Complex64::new(z * SWITCH_R_OVER_X / length, z / length);
    let ys = z.inv();
    Ok(Branch {
        element,
        from,
        to,
        y: [ys, -ys, -ys, ys],
        x: z.im,
        ratio: 1.0,
        shift: 0.0,
        tap_shift: 0.0,
        windings: [1.0; 2],
        to_earth: Some([Complex64::ZERO; 2]),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A transformer of `ratio` and `degrees` before the admittance `ys`,
    /// with `leg` to earth at either end of that.
    fn pi(ys: Complex64, leg: Complex64, ratio: f64, degrees: f64) -> [Complex64; 4] {
        let turn = Complex64::from_polar(1.0, degrees.to_radians());
        let both = ys + leg;
        [
            both / (ratio * ratio),
            -ys * turn / ratio,
            -ys / turn / ratio,
            both,
        ]
    }

    /// A series admittance with one leg to earth at either end.
    fn legs(y: Complex64, from: Complex64, to: Complex64) -> [Complex64; 4] {
        [y + from, -y, -y, y + to]
    }

    fn c(re: f64, im: f64) -> Complex64 {
        Complex64::new(re, im)
    }

    /// The two-port `y` as an impedance element has it: each impedance and each
    /// leg with as many digits as `round` leaves it.
    fn as_in_a_table(y: [Complex64; 4], round: impl Fn(f64) -> f64) -> [Complex64; 4] {
        let round = |value: Complex64| c(round(value.re), round(value.im));
        let series = [y[1], y[2]].map(|between| round(-between.inv()).inv());
        let legs = [round(y[0] + y[1]), round(y[3] + y[2])];
        [
            series[0] + legs[0],
            -series[0],
            -series[1],
            series[1] + legs[1],
        ]
    }

    #[test]
    fn few_digits_make_a_transformer_no_line() {
        let digits =
            |n: usize| move |value: f64| -> f64 { format!("{value:.*e}", n - 1).parse().unwrap() };
        let decimals = |n: i32| move |value: f64| (value * 10f64.powi(n)).round() / 10f64.powi(n);
        // little resistance, much of it, none; with nothing to earth, the
        // charging of a cable, and the core of a transformer
        for z in [c(0.002, 0.08), c(0.1, 0.12), c(0.0, 0.05), c(0.004, 0.3)] {
            for leg in [Complex64::ZERO, c(0.0, 0.002), c(0.001, -0.004)] {
                for ratio in [0.9, 0.975, 1.0, 1.0125, 1.1] {
                    for degrees in [0.0, 30.0, -5.0, 150.0, 180.0] {
                        if ratio == 1.0 && degrees == 0.0 {
                            continue;
                        }
                        let y = pi(z.inv(), leg, ratio, degrees);
                        let close = |y: [Complex64; 4], within: f64| {
                            let (t, s) = transformer_of(y)
                                .unwrap_or_else(|| panic!("{z} {leg} {ratio} {degrees} {within}"));
                            let turn = Complex64::from_polar(t / ratio, s - degrees.to_radians());
                            assert!((turn - 1.0).norm() < within, "{ratio} {degrees}: {t} {s}");
                            assert!(!line_or_transformer(y));
                        };
                        close(as_in_a_table(y, |value| value), 1e-14);
                        close(as_in_a_table(y, |value| f64::from(value as f32)), 1e-6);
                        for (n, within) in [(9, 1e-7), (7, 1e-5), (6, 1e-4), (5, 1e-3), (4, 1e-2)] {
                            close(as_in_a_table(y, digits(n)), within);
                        }
                        close(as_in_a_table(y, decimals(5)), 2e-3);
                    }
                }
            }
        }
    }

    #[test]
    fn little_resistance_makes_a_line_no_transformer() {
        // a cable with a reactor at one end, and one with the same charging at
        // both: whatever the resistance, as long as there is one
        for r in [1e-9, 3e-9, 1e-6, 1e-3, 0.05] {
            for (from, to) in [(0.3, -0.2), (0.5, 0.0), (0.3, 0.1), (-0.1, -0.2)] {
                let y = legs(c(r, 0.1).inv(), c(0.0, from), c(0.0, to));
                assert_eq!(transformer_of(y), None, "{r} {from} {to}");
                assert!(!line_or_transformer(y), "{r} {from} {to}");
            }
        }
    }

    #[test]
    fn a_transformer_between_two_cables_is_one() {
        // what is left of the three without the buses between them: its ratio
        // moves by what the charging lifts the voltage, 1e-4 here
        let cable = |z: Complex64, half: f64| legs(z.inv(), c(0.0, half), c(0.0, half));
        let join = |a: [Complex64; 4], b: [Complex64; 4]| {
            let between = (a[3] + b[0]).inv();
            [
                a[0] - a[1] * between * a[2],
                -a[1] * between * b[1],
                -b[2] * between * a[2],
                b[3] - b[2] * between * b[1],
            ]
        };
        for (ratio, degrees) in [(1.05, 0.0), (0.95, 0.0), (1.0, 150.0), (1.025, -30.0)] {
            let transformer = pi(c(0.004, 0.1).inv(), c(0.001, -0.002), ratio, degrees);
            let first = join(cable(c(0.01, 0.02), 0.002), transformer);
            let y = join(first, cable(c(0.03, 0.04), 0.003));
            let (t, s) = transformer_of(y).unwrap();
            assert!((t - ratio).abs() < 1e-3, "{ratio}: {t}");
            assert!(
                (s - f64::to_radians(degrees)).abs() < 1e-3,
                "{degrees}: {s}"
            );
        }
    }

    #[test]
    fn what_is_between_a_line_and_a_transformer_is_told() {
        // half of what a ratio of 1.05 does to the conductances of the legs
        let y = c(1.0, -9.0);
        let ratio = |t: f64| [y * (1.0 / t - 1.0), y * (t - 1.0)];
        let [from, to] = ratio(1.05);
        let half = |part: f64| {
            let leg = |leg: Complex64| c(part * leg.re, leg.im);
            legs(y, leg(from), leg(to))
        };
        assert!(transformer_of(half(1.0)).is_some() && !line_or_transformer(half(1.0)));
        assert!(transformer_of(half(0.7)).is_some() && line_or_transformer(half(0.7)));
        assert!(transformer_of(half(0.3)).is_none() && line_or_transformer(half(0.3)));
        assert!(transformer_of(half(0.0)).is_none() && !line_or_transformer(half(0.0)));
    }

    #[test]
    fn ratio_and_angle_are_read_from_a_pi_section() {
        for ys in [c(1.0, -9.0), c(0.0, -10.0), c(-0.2, 12.0), c(30.0, -20.0)] {
            for leg in [Complex64::ZERO, c(0.0, 0.05), c(0.01, 0.2)] {
                for ratio in [0.9, 1.0, 1.0375, 1.1] {
                    for degrees in [0.0, 5.0, 30.0, -150.0, 180.0] {
                        let y = pi(ys, leg, ratio, degrees);
                        let found = transformer_of(y);
                        if ratio == 1.0 && degrees == 0.0 {
                            assert_eq!(found, None);
                            continue;
                        }
                        let (t, s) =
                            found.unwrap_or_else(|| panic!("{ys} {leg} {ratio} {degrees}"));
                        assert!((t - ratio).abs() < 1e-14);
                        // half a turn has two names
                        let turn = Complex64::from_polar(1.0, s - degrees.to_radians());
                        assert!((turn - 1.0).norm() < 1e-14);
                    }
                }
            }
        }
    }

    #[test]
    fn what_a_line_or_a_reactor_has_to_earth_is_no_ratio() {
        let y = c(1.0, -9.0);
        for (from, to) in [
            (c(0.0, 0.05), c(0.0, 0.05)),
            (c(0.0, -0.05), c(0.0, -0.03)),
            (c(0.0, 0.05), c(0.0, -0.03)),
            (c(0.0, 0.0), c(0.0, -0.03)),
            (c(0.01, 0.05), c(0.02, -0.03)),
        ] {
            assert_eq!(transformer_of(legs(y, from, to)), None);
            assert!(!line_or_transformer(legs(y, from, to)));
        }
        // without resistance only the sign tells the two apart
        let y = c(0.0, -10.0);
        assert_eq!(transformer_of(legs(y, c(0.0, 0.05), c(0.0, 0.02))), None);
        assert_eq!(transformer_of(legs(y, c(0.0, 0.05), c(0.0, 0.0))), None);
        assert!(transformer_of(legs(y, c(0.0, 0.05), c(0.0, -0.04))).is_some());
        // unlike in the two directions, or in resonance with its leg
        assert_eq!(transformer_of([y, -y, -y * 1.1, y * 1.1]), None);
        assert_eq!(transformer_of(legs(y, -y, Complex64::ZERO)), None);
        assert_eq!(transformer_of([Complex64::ZERO; 4]), None);
    }

    #[test]
    fn what_can_be_a_line_or_a_transformer_is_told() {
        // a ratio of 0.98 before 0.05 p.u.: its charging hides it from 0.41 p.u. on
        let ys = c(0.0, -20.0);
        let with = |half: f64| pi(ys, c(0.0, half), 0.98, 0.0);
        assert!(transformer_of(with(0.40)).is_some() && !line_or_transformer(with(0.40)));
        assert!(transformer_of(with(0.42)).is_none() && line_or_transformer(with(0.42)));
        // with a resistance it is seen, and a line is one
        let lossy = c(1.0, -20.0);
        assert!(!line_or_transformer(pi(lossy, c(0.0, 0.42), 0.98, 0.0)));
        assert!(!line_or_transformer(legs(lossy, c(0.0, 0.5), c(0.0, 0.1))));
        // as a ratio the difference of these legs would be 0.03 %
        assert!(!line_or_transformer(legs(ys, c(0.0, 0.05), c(0.0, 0.04))));
        // equal legs, no legs, unlike in the two directions
        assert!(!line_or_transformer(legs(ys, c(0.0, 0.5), c(0.0, 0.5))));
        assert!(!line_or_transformer(legs(ys, c(0.0, 0.0), c(0.0, 0.0))));
        assert!(!line_or_transformer([ys, -ys, -ys * 1.1, ys * 1.1]));
        assert!(!line_or_transformer([Complex64::ZERO; 4]));
    }
}

//! The element models themselves: admittances in per unit as functions of
//! an element's parameters, written once over any [`Real`].
//!
//! What is a parameter (a field of type `T`) can be differentiated. What is
//! not (where the element sits, how many run in parallel, the kind of tap
//! changer) is fixed data. Checks of the data and error messages are not
//! here: they belong to the caller, which sees plain numbers.

use std::f64::consts::PI;

use crate::NoLoadCurrent;
use crate::scalar::{Cx, Real};

/// The admittances `[Yff, Yft, Ytf, Ytt]` of a two-port: the current into it
/// at the from-side is `Yff Vf + Yft Vt`, at the to-side `Ytf Vf + Ytt Vt`.
pub type TwoPort<T> = [Cx<T>; 4];

/// The parameters of a line, in pandapower's units.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LineParameters<T> {
    /// `length_km`
    pub length_km: T,
    /// `r_ohm_per_km`
    pub r_ohm_per_km: T,
    /// `x_ohm_per_km`
    pub x_ohm_per_km: T,
    /// `c_nf_per_km`
    pub c_nf_per_km: T,
    /// `g_us_per_km`
    pub g_us_per_km: T,
}

impl<T> LineParameters<T> {
    /// The names of the parameters, in the order of [`Self::from_array`].
    pub const NAMES: [&'static str; 5] = [
        "length_km",
        "r_ohm_per_km",
        "x_ohm_per_km",
        "c_nf_per_km",
        "g_us_per_km",
    ];

    /// The parameters from their values in the order of [`Self::NAMES`].
    pub fn from_array(
        [
            length_km,
            r_ohm_per_km,
            x_ohm_per_km,
            c_nf_per_km,
            g_us_per_km,
        ]: [T; 5],
    ) -> Self {
        Self {
            length_km,
            r_ohm_per_km,
            x_ohm_per_km,
            c_nf_per_km,
            g_us_per_km,
        }
    }
}

/// What a line's model needs besides its parameters.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LineSetting {
    /// Nominal voltage of the from-bus in kV: the base of the line.
    pub vn_from_kv: f64,
    /// Number of parallel systems.
    pub parallel: f64,
    /// Reference power of the network in MVA.
    pub sn_mva: f64,
    /// Nominal frequency in Hz.
    pub f_hz: f64,
}

/// A pi section: an impedance with an admittance to earth at either end.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PiSection<T> {
    /// The two-port between its ends.
    pub y: TwoPort<T>,
    /// The series impedance in per unit, from the from-side.
    pub z: Cx<T>,
    /// The admittances to earth. In `y` they are added to the one between the
    /// ends, and beside a large one little is left of them.
    pub to_earth: [Cx<T>; 2],
}

/// A line as a pi section.
pub fn line<T: Real>(p: &LineParameters<T>, at: &LineSetting) -> PiSection<T> {
    let c = T::constant;
    let base_z = at.vn_from_kv * at.vn_from_kv / at.sn_mva;
    let z = Cx::new(p.r_ohm_per_km, p.x_ohm_per_km).scale(p.length_km / c(at.parallel * base_z));
    let ys = z.inv();
    let half = Cx::new(
        p.g_us_per_km * c(1e-6),
        p.c_nf_per_km * c(2.0 * PI * at.f_hz * 1e-9),
    )
    .scale(p.length_km * c(at.parallel * base_z / 2.0));
    PiSection {
        y: [ys + half, -ys, -ys, ys + half],
        z,
        to_earth: [half; 2],
    }
}

/// The parameters of a two-winding transformer, in pandapower's units.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TrafoParameters<T> {
    /// `sn_mva`
    pub sn_mva: T,
    /// `vn_hv_kv`
    pub vn_hv_kv: T,
    /// `vn_lv_kv`
    pub vn_lv_kv: T,
    /// `vk_percent`
    pub vk_percent: T,
    /// `vkr_percent`
    pub vkr_percent: T,
    /// `pfe_kw`
    pub pfe_kw: T,
    /// `i0_percent`
    pub i0_percent: T,
    /// `shift_degree`
    pub shift_degree: T,
    /// Position, step in percent and step in degrees of the first and of
    /// the second tap changer (`tap_pos`, `tap_step_percent`,
    /// `tap_step_degree`, and the same with `tap2_`); read only for a tap
    /// changer the setting says acts.
    pub taps: [TapParameters<T>; 2],
    /// `leakage_resistance_ratio_hv`
    pub leakage_resistance_ratio_hv: T,
    /// `leakage_reactance_ratio_hv`
    pub leakage_reactance_ratio_hv: T,
}

/// What can be differentiated of a tap changer.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TapParameters<T> {
    /// The position.
    pub pos: T,
    /// The change of the voltage magnitude per step in percent.
    pub step_percent: T,
    /// The angle of the voltage added per step in degrees.
    pub step_degree: T,
}

impl<T: Real> TapParameters<T> {
    /// A tap changer that is not read.
    pub fn none() -> Self {
        let zero = T::constant(0.0);
        Self {
            pos: zero,
            step_percent: zero,
            step_degree: zero,
        }
    }
}

impl<T> TrafoParameters<T> {
    /// The names of the parameters, in the order of [`Self::from_array`].
    pub const NAMES: [&'static str; 16] = [
        "sn_mva",
        "vn_hv_kv",
        "vn_lv_kv",
        "vk_percent",
        "vkr_percent",
        "pfe_kw",
        "i0_percent",
        "shift_degree",
        "tap_pos",
        "tap_step_percent",
        "tap_step_degree",
        "tap2_pos",
        "tap2_step_percent",
        "tap2_step_degree",
        "leakage_resistance_ratio_hv",
        "leakage_reactance_ratio_hv",
    ];

    /// The parameters from their values in the order of [`Self::NAMES`].
    pub fn from_array(values: [T; 16]) -> Self {
        let [
            sn_mva,
            vn_hv_kv,
            vn_lv_kv,
            vk_percent,
            vkr_percent,
            pfe_kw,
            i0_percent,
            shift_degree,
            tap_pos,
            tap_step_percent,
            tap_step_degree,
            tap2_pos,
            tap2_step_percent,
            tap2_step_degree,
            leakage_resistance_ratio_hv,
            leakage_reactance_ratio_hv,
        ] = values;
        Self {
            sn_mva,
            vn_hv_kv,
            vn_lv_kv,
            vk_percent,
            vkr_percent,
            pfe_kw,
            i0_percent,
            shift_degree,
            taps: [
                TapParameters {
                    pos: tap_pos,
                    step_percent: tap_step_percent,
                    step_degree: tap_step_degree,
                },
                TapParameters {
                    pos: tap2_pos,
                    step_percent: tap2_step_percent,
                    step_degree: tap2_step_degree,
                },
            ],
            leakage_resistance_ratio_hv,
            leakage_reactance_ratio_hv,
        }
    }
}

/// The winding a ratio tap changer acts on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TapSide {
    /// The high-voltage winding.
    Hv,
    /// The low-voltage winding.
    Lv,
}

/// How a tap changer acts.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum TapKind {
    /// Every step adds a voltage of `step_percent` of the winding's, at an
    /// angle of `step_degree` to it: a ratio tap changer at 0 degrees, a
    /// phase shifter that also changes the magnitude otherwise
    /// (pandapower's `"Ratio"` and `"Symmetrical"`).
    Added,
    /// The angle turns and the magnitude stays (`"Ideal"`): by
    /// `step_degree` per step where that is given, otherwise by the angle a
    /// step of `step_percent` across the winding's voltage makes.
    Ideal {
        /// Whether the step is given in degrees.
        in_degrees: bool,
    },
    /// Ratio and angle as read from a characteristic table for the position
    /// the tap changer is at.
    Tabulated {
        /// The factor on the winding's voltage.
        ratio: f64,
        /// The angle in degrees.
        degree: f64,
    },
}

/// A tap changer that acts.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Tap {
    /// The winding it acts on.
    pub side: TapSide,
    /// Its neutral position.
    pub neutral: f64,
    /// How it acts.
    pub kind: TapKind,
}

/// What a transformer's model needs besides its parameters.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TrafoSetting {
    /// Nominal voltage of the bus on the high-voltage side in kV.
    pub vn_hv_bus_kv: f64,
    /// Nominal voltage of the bus on the low-voltage side in kV.
    pub vn_lv_bus_kv: f64,
    /// Number of parallel transformers.
    pub parallel: f64,
    /// Reference power of the network in MVA.
    pub sn_mva: f64,
    /// The tap changers that act, the first and the second.
    pub taps: [Option<Tap>; 2],
    /// How the sign of `i0_percent` is read.
    pub no_load_current: NoLoadCurrent,
}

/// What a transformer's model gives.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TrafoModel<T> {
    /// The two-port between the high-voltage and the low-voltage bus.
    pub y: TwoPort<T>,
    /// The short-circuit impedance in per unit of the low-voltage bus.
    pub z: Cx<T>,
    /// The series impedance of the pi equivalent.
    pub z_pi: Cx<T>,
    /// The off-nominal ratio at the high-voltage side.
    pub ratio: T,
    /// The phase shift from the high-voltage to the low-voltage side in
    /// degrees: the vector group and what the tap changers add.
    pub shift_degree: T,
    /// What the tap changers make of the rated voltage of the high- and of
    /// the low-voltage winding, as factors.
    pub windings: [T; 2],
}

/// A two-winding transformer: a T equivalent turned into a pi section, with
/// the tap changer and the vector group as a complex ratio at the
/// high-voltage side.
pub fn trafo<T: Real>(p: &TrafoParameters<T>, at: &TrafoSetting) -> TrafoModel<T> {
    let c = T::constant;
    // A tap changer moves the rated voltage of the winding it sits on, and
    // may turn it. Seen from the low-voltage side the turn counts the other
    // way.
    let (mut vn_hv, mut vn_lv) = (p.vn_hv_kv, p.vn_lv_kv);
    let mut shift_degree = p.shift_degree;
    let degrees = c(180.0 / PI);
    for (tap, own) in at.taps.iter().zip(&p.taps) {
        let Some(tap) = tap else { continue };
        let (winding, direction) = match tap.side {
            TapSide::Hv => (&mut vn_hv, c(1.0)),
            TapSide::Lv => (&mut vn_lv, c(-1.0)),
        };
        let steps = own.pos - c(tap.neutral);
        match tap.kind {
            TapKind::Added => {
                let added = *winding * steps * own.step_percent / c(100.0);
                let (sin, cos) = (own.step_degree / degrees).sin_cos();
                let (along, across) = (*winding + added * cos, added * sin);
                *winding = (along * along + across * across).sqrt();
                shift_degree = shift_degree + direction * across.atan2(along) * degrees;
            }
            TapKind::Ideal { in_degrees: true } => {
                shift_degree = shift_degree + direction * steps * own.step_degree;
            }
            TapKind::Ideal { in_degrees: false } => {
                let half = steps * own.step_percent / c(200.0);
                shift_degree = shift_degree + direction * c(2.0) * half.asin() * degrees;
            }
            TapKind::Tabulated { ratio, degree } => {
                *winding = *winding * c(ratio);
                shift_degree = shift_degree + direction * c(degree);
            }
        }
    }
    let ratio = (vn_hv / vn_lv) * c(at.vn_lv_bus_kv / at.vn_hv_bus_kv);

    // Short-circuit impedance, on the network base and the base of the low-voltage bus.
    let turns = vn_lv / c(at.vn_lv_bus_kv);
    let k = turns * turns * c(at.sn_mva) / p.sn_mva;
    let z_abs = p.vk_percent / c(100.0) * k;
    let r = p.vkr_percent / c(100.0) * k;
    let direction = if z_abs.value() < 0.0 { -1.0 } else { 1.0 };
    let x = (z_abs * z_abs - r * r).sqrt_or_zero() * c(direction);
    let z = Cx::new(r, x).scale(c(1.0 / at.parallel));

    // Magnetising branch from the no-load losses and the no-load current.
    let base_r = at.vn_lv_bus_kv * at.vn_lv_bus_kv / at.sn_mva;
    let pfe = p.pfe_kw * c(1e-3);
    let rated = p.vn_lv_kv * p.vn_lv_kv;
    let g = pfe / rated * c(base_r);
    let no_load = p.i0_percent / c(100.0) * p.sn_mva;
    let b = (no_load * no_load - pfe * pfe).sqrt_or_zero() * c(base_r) / rated;
    // pandapower does not apply the sign of i0_percent; see `NoLoadCurrent`.
    let inductive = match at.no_load_current {
        NoLoadCurrent::Magnitude => 1.0,
        NoLoadCurrent::Signed if p.i0_percent.value() < 0.0 => -1.0,
        NoLoadCurrent::Signed => 1.0,
    };
    let tapped = vn_lv / p.vn_lv_kv;
    let ym = Cx::new(g, -b * c(inductive)).scale(c(at.parallel) / (tapped * tapped));

    // T equivalent (the series impedance on both sides of the magnetising
    // branch) as a pi section, by a star-delta transformation written so
    // that no magnetising branch needs no special case.
    let za = Cx::new(
        z.re * p.leakage_resistance_ratio_hv,
        z.im * p.leakage_reactance_ratio_hv,
    );
    let zb = z - za;
    let z_pi = za + zb + za * zb * ym;
    let ys = z_pi.inv();
    let (y_from, y_to) = (zb * ym * ys, za * ym * ys);
    let tap = Cx::from_polar(ratio, shift_degree / degrees);
    TrafoModel {
        y: [
            (ys + y_from).scale(c(1.0) / (ratio * ratio)),
            -ys / tap.conj(),
            -ys / tap,
            ys + y_to,
        ],
        z,
        z_pi,
        ratio,
        shift_degree,
        windings: [vn_hv / p.vn_hv_kv, tapped],
    }
}

/// The parameters of a shunt, in pandapower's units.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ShuntParameters<T> {
    /// `p_mw`
    pub p_mw: T,
    /// `q_mvar`
    pub q_mvar: T,
    /// `step`
    pub step: T,
}

impl<T> ShuntParameters<T> {
    /// The names of the parameters, in the order of [`Self::from_array`].
    pub const NAMES: [&'static str; 3] = ["p_mw", "q_mvar", "step"];

    /// The parameters from their values in the order of [`Self::NAMES`].
    pub fn from_array([p_mw, q_mvar, step]: [T; 3]) -> Self {
        Self { p_mw, q_mvar, step }
    }
}

/// What a shunt's model needs besides its parameters.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ShuntSetting {
    /// Nominal voltage of the bus in kV.
    pub vn_bus_kv: f64,
    /// Voltage the powers refer to, in kV.
    pub vn_kv: f64,
    /// Reference power of the network in MVA.
    pub sn_mva: f64,
}

/// A shunt as an admittance to earth, in per unit.
pub fn shunt<T: Real>(p: &ShuntParameters<T>, at: &ShuntSetting) -> Cx<T> {
    let ratio = at.vn_bus_kv / at.vn_kv;
    Cx::new(p.p_mw, -p.q_mvar).scale(p.step * T::constant(ratio * ratio / at.sn_mva))
}

/// The parameters of an impedance, in pandapower's units.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ImpedanceParameters<T> {
    /// `rft_pu`
    pub rft_pu: T,
    /// `xft_pu`
    pub xft_pu: T,
    /// `rtf_pu`
    pub rtf_pu: T,
    /// `xtf_pu`
    pub xtf_pu: T,
    /// `gf_pu`
    pub gf_pu: T,
    /// `bf_pu`
    pub bf_pu: T,
    /// `gt_pu`
    pub gt_pu: T,
    /// `bt_pu`
    pub bt_pu: T,
    /// `sn_mva`
    pub sn_mva: T,
}

impl<T> ImpedanceParameters<T> {
    /// The names of the parameters, in the order of [`Self::from_array`].
    pub const NAMES: [&'static str; 9] = [
        "rft_pu", "xft_pu", "rtf_pu", "xtf_pu", "gf_pu", "bf_pu", "gt_pu", "bt_pu", "sn_mva",
    ];

    /// The parameters from their values in the order of [`Self::NAMES`].
    pub fn from_array(values: [T; 9]) -> Self {
        let [
            rft_pu,
            xft_pu,
            rtf_pu,
            xtf_pu,
            gf_pu,
            bf_pu,
            gt_pu,
            bt_pu,
            sn_mva,
        ] = values;
        Self {
            rft_pu,
            xft_pu,
            rtf_pu,
            xtf_pu,
            gf_pu,
            bf_pu,
            gt_pu,
            bt_pu,
            sn_mva,
        }
    }
}

/// An impedance: a branch whose series impedance may differ in the two
/// directions, with an admittance to earth at either end, per unit of the
/// network's reference power `sn_net_mva`.
pub fn impedance<T: Real>(p: &ImpedanceParameters<T>, sn_net_mva: f64) -> PiSection<T> {
    let k = T::constant(sn_net_mva) / p.sn_mva;
    let z_from = Cx::new(p.rft_pu, p.xft_pu).scale(k);
    let z_to = Cx::new(p.rtf_pu, p.xtf_pu).scale(k);
    let (y_from, y_to) = (z_from.inv(), z_to.inv());
    let one = T::constant(1.0);
    let earth_from = Cx::new(p.gf_pu, p.bf_pu).scale(one / k);
    let earth_to = Cx::new(p.gt_pu, p.bt_pu).scale(one / k);
    PiSection {
        y: [y_from + earth_from, -y_from, -y_to, y_to + earth_to],
        z: z_from,
        to_earth: [earth_from, earth_to],
    }
}

/// A winding of a three-winding transformer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Winding {
    /// High voltage.
    Hv = 0,
    /// Medium voltage.
    Mv = 1,
    /// Low voltage.
    Lv = 2,
}

/// The parameters of a three-winding transformer, in pandapower's units.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Trafo3wParameters<T> {
    /// `sn_hv_mva`, `sn_mv_mva`, `sn_lv_mva`
    pub sn_mva: [T; 3],
    /// `vn_hv_kv`, `vn_mv_kv`, `vn_lv_kv`
    pub vn_kv: [T; 3],
    /// `vk_hv_percent` (high to medium), `vk_mv_percent` (medium to low),
    /// `vk_lv_percent` (high to low)
    pub vk_percent: [T; 3],
    /// `vkr_hv_percent`, `vkr_mv_percent`, `vkr_lv_percent`
    pub vkr_percent: [T; 3],
    /// `pfe_kw`
    pub pfe_kw: T,
    /// `i0_percent`
    pub i0_percent: T,
    /// `shift_mv_degree`, `shift_lv_degree`
    pub shift_degree: [T; 2],
    /// `tap_pos`, `tap_step_percent`, `tap_step_degree`; read only if the
    /// setting says the tap changer acts.
    pub tap: TapParameters<T>,
}

impl<T: Copy> Trafo3wParameters<T> {
    /// The names of the parameters, in the order of [`Self::from_array`].
    pub const NAMES: [&'static str; 19] = [
        "sn_hv_mva",
        "sn_mv_mva",
        "sn_lv_mva",
        "vn_hv_kv",
        "vn_mv_kv",
        "vn_lv_kv",
        "vk_hv_percent",
        "vk_mv_percent",
        "vk_lv_percent",
        "vkr_hv_percent",
        "vkr_mv_percent",
        "vkr_lv_percent",
        "pfe_kw",
        "i0_percent",
        "shift_mv_degree",
        "shift_lv_degree",
        "tap_pos",
        "tap_step_percent",
        "tap_step_degree",
    ];

    /// The parameters from their values in the order of [`Self::NAMES`].
    pub fn from_array(x: [T; 19]) -> Self {
        Self {
            sn_mva: [x[0], x[1], x[2]],
            vn_kv: [x[3], x[4], x[5]],
            vk_percent: [x[6], x[7], x[8]],
            vkr_percent: [x[9], x[10], x[11]],
            pfe_kw: x[12],
            i0_percent: x[13],
            shift_degree: [x[14], x[15]],
            tap: TapParameters {
                pos: x[16],
                step_percent: x[17],
                step_degree: x[18],
            },
        }
    }
}

/// What a three-winding transformer's model needs besides its parameters.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Trafo3wSetting {
    /// Nominal voltages of the buses on the three sides in kV.
    pub vn_bus_kv: [f64; 3],
    /// Reference power of the network in MVA.
    pub sn_mva: f64,
    /// A tap changer that acts: the winding it belongs to and how it acts.
    /// Its `side` says where on that winding's branch it sits: `Hv` towards
    /// the high-voltage bus, `Lv` towards the other bus of the branch.
    pub tap: Option<(Winding, Tap)>,
    /// The winding that carries the magnetising branch.
    pub loss_side: Winding,
    /// How the sign of `i0_percent` is read.
    pub no_load_current: NoLoadCurrent,
}

/// A three-winding transformer as three two-winding transformers that meet
/// at a star point: high voltage to star, star to medium voltage, star to
/// low voltage. The star point has the nominal voltage of the high-voltage
/// bus.
///
/// The short-circuit voltages between the pairs of windings, each referred
/// to the smaller rated power of its pair, are brought to the rated power of
/// the high-voltage winding and split between the three branches.
pub fn trafo3w<T: Real>(p: &Trafo3wParameters<T>, at: &Trafo3wSetting) -> [TrafoModel<T>; 3] {
    let c = T::constant;
    let sn = p.sn_mva;
    let star = star_of_three(sn, p.vk_percent, p.vkr_percent);
    let star_kv = at.vn_bus_kv[0];
    [Winding::Hv, Winding::Mv, Winding::Lv].map(|winding| {
        let k = winding as usize;
        let carries_losses = at.loss_side == winding;
        let parameters = TrafoParameters {
            sn_mva: sn[k],
            vn_hv_kv: p.vn_kv[0],
            vn_lv_kv: p.vn_kv[k],
            vk_percent: star[k].0,
            vkr_percent: star[k].1,
            pfe_kw: if carries_losses { p.pfe_kw } else { c(0.0) },
            i0_percent: if carries_losses { p.i0_percent } else { c(0.0) },
            shift_degree: if k == 0 {
                c(0.0)
            } else {
                p.shift_degree[k - 1]
            },
            taps: [p.tap, TapParameters::none()],
            leakage_resistance_ratio_hv: c(0.5),
            leakage_reactance_ratio_hv: c(0.5),
        };
        let setting = TrafoSetting {
            vn_hv_bus_kv: if k == 0 { at.vn_bus_kv[0] } else { star_kv },
            vn_lv_bus_kv: if k == 0 { star_kv } else { at.vn_bus_kv[k] },
            parallel: 1.0,
            sn_mva: at.sn_mva,
            taps: [
                at.tap
                    .filter(|(tapped, _)| *tapped == winding)
                    .map(|(_, tap)| tap),
                None,
            ],
            no_load_current: at.no_load_current,
        };
        trafo(&parameters, &setting)
    })
}

/// The least short-circuit voltage of a branch of the star of three windings,
/// in percent, if its winding is rated `sn_mva`.
///
/// Where one winding lies between the two others the short-circuit voltages
/// of its pairs add up to that of the third, as 10.5 and 6.5 to 17 %: its
/// branch has no impedance, or what rounding leaves of the difference, and
/// the star point is at its terminal. With this reactance instead it stays a
/// point of its own. That is too small to matter: a millionth of what
/// 1000 MVA have between two windings, and less for a smaller transformer.
/// And it is large enough for the power that goes through it to be known,
/// for with a short-circuit power of 1e10 MVA rounding hides some 10 W of it;
/// with ten times that a power flow does not get to the 100 W that
/// `perunit_solve` leaves to rounding.
fn least_star_percent(sn_mva: f64) -> f64 {
    (sn_mva / 1e10 * 100.0).max(1e-6)
}

/// The star that three windings are, from the short-circuit voltages
/// between their pairs (high to medium, medium to low, high to low), each
/// referred to the smaller rated power of its pair: for every winding its
/// `vk_percent`, with the sign of its reactance, and its `vkr_percent`, both
/// referred to its own rated power. One of the three branches has at least
/// [`least_star_percent`]; two that have less are zero, for then there is
/// nothing between two windings.
fn star_of_three<T: Real>(sn: [T; 3], vk_percent: [T; 3], vkr_percent: [T; 3]) -> [(T, T); 3] {
    let c = T::constant;
    let smaller = |a: T, b: T| if a.value() <= b.value() { a } else { b };
    // the pairs: high-medium, medium-low, high-low
    let pair_power = [
        smaller(sn[0], sn[1]),
        smaller(sn[1], sn[2]),
        smaller(sn[0], sn[2]),
    ];
    let between = |values: [T; 3]| {
        [
            values[0] * sn[0] / pair_power[0],
            values[1] * sn[0] / pair_power[1],
            values[2] * sn[0] / pair_power[2],
        ]
    };
    let split = |d: [T; 3]| {
        let half = c(0.5);
        [
            half * (d[0] + d[2] - d[1]),
            half * sn[1] / sn[0] * (d[1] + d[0] - d[2]),
            half * sn[2] / sn[0] * (d[2] + d[1] - d[0]),
        ]
    };
    let vk = between(vk_percent);
    let vkr = between(vkr_percent);
    let vki = [0, 1, 2].map(|k| (vk[k] * vk[k] - vkr[k] * vkr[k]).sqrt_or_zero());
    let (vkr, vki) = (split(vkr), split(vki));
    let least = sn.map(|sn| least_star_percent(sn.value()));
    let nothing =
        [0, 1, 2].map(|k| vkr[k].value().abs() < least[k] && vki[k].value().abs() < least[k]);
    let alone = nothing.iter().filter(|&&nothing| nothing).count() == 1;
    [0, 1, 2].map(|k| {
        if nothing[k] {
            return (c(if alone { least[k] } else { 0.0 }), c(0.0));
        }
        // the sign of the reactance travels in the sign of vk
        let magnitude = (vki[k] * vki[k] + vkr[k] * vkr[k]).sqrt_or_zero();
        let vk_percent = if vki[k].value() < 0.0 {
            -magnitude
        } else {
            magnitude
        };
        (vk_percent, vkr[k])
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::scalar::Dual;

    #[test]
    fn a_winding_between_the_two_others_keeps_a_branch_of_its_own() {
        let star = |sn: [f64; 3], vk: [f64; 3], vkr: [f64; 3]| star_of_three(sn, vk, vkr);
        let none = [0.0; 3];
        // 10.5 and 6.5 make 17 %
        let [hv, mv, lv] = star([50.0; 3], [10.5, 6.5, 17.0], none);
        assert_eq!((hv, mv, lv), ((10.5, 0.0), (1e-6, 0.0), (6.5, 0.0)));
        // what rounding leaves of it, on the ratings of its pairs
        let [hv, mv, lv] = star([1000.0, 1000.0, 300.0], [14.0, 10.2, 14.4], none);
        assert!((mv.0 - 1e-5).abs() < 1e-18 && mv.1 == 0.0);
        assert!((hv.0 - 14.0).abs() < 1e-12 && (lv.0 - 10.2).abs() < 1e-12);
        // of either sign, and whatever small number a table has
        for off in [2e-7, -2e-7] {
            assert_eq!(
                star([50.0; 3], [10.5, 6.5 + off, 17.0], none)[1],
                (1e-6, 0.0)
            );
        }
        // what is there stays: a resistance alone, and a negative reactance
        let [_, mv, _] = star([50.0; 3], [10.5, 6.5, 17.0], [0.5, 0.5, 0.5]);
        assert!(mv.0 < 0.0 && (mv.1 - 0.25).abs() < 1e-15);
        assert!((star([50.0; 3], [10.5, 6.5, 17.5], none)[1].0 + 0.25).abs() < 1e-15);
        // without an impedance between two windings there is no star
        for vk in [[0.0, 6.5, 6.5], [0.0; 3]] {
            let star = star([50.0; 3], vk, none);
            assert_eq!((star[0], star[1]), ((0.0, 0.0), (0.0, 0.0)));
        }
    }

    /// Derivatives from dual numbers against central differences, for every
    /// output and every parameter of a model.
    fn check<const N: usize, const M: usize>(
        at: [f64; N],
        model: impl Fn([f64; N]) -> [f64; M],
        dual: impl Fn([Dual<N>; N]) -> [Dual<N>; M],
    ) {
        let mut variables = [Dual::<N>::constant(0.0); N];
        for (k, variable) in variables.iter_mut().enumerate() {
            *variable = Dual::variable(at[k], k);
        }
        let outputs = dual(variables);
        let values = model(at);
        for (output, value) in outputs.iter().zip(values) {
            assert_eq!(
                output.value, value,
                "the value does not depend on the number type"
            );
        }
        for k in 0..N {
            let h = if at[k] == 0.0 {
                1e-4
            } else {
                1e-4 * at[k].abs()
            };
            let (mut up, mut down) = (at, at);
            up[k] += h;
            down[k] -= h;
            let (up, down) = (model(up), model(down));
            for m in 0..M {
                let expected = (up[m] - down[m]) / (2.0 * h);
                let found = outputs[m].derivative[k];
                // relative, with a floor for derivatives that are zero
                let scale = expected.abs().max(found.abs());
                assert!(
                    (found - expected).abs() <= 1e-6 * scale + 1e-8,
                    "output {m}, parameter {k}: {found} against {expected}"
                );
            }
        }
    }

    fn flat<T: Real, const M: usize>(y: &[Cx<T>]) -> [T; M] {
        let mut out = [T::constant(0.0); M];
        for (k, value) in y.iter().enumerate() {
            out[2 * k] = value.re;
            out[2 * k + 1] = value.im;
        }
        out
    }

    #[test]
    fn a_line_is_differentiated_by_evaluating_it_on_dual_numbers() {
        let at = LineSetting {
            vn_from_kv: 20.0,
            parallel: 2.0,
            sn_mva: 100.0,
            f_hz: 50.0,
        };
        check(
            [10.0, 0.1, 0.4, 300.0, 2.0],
            |x| flat::<f64, 8>(&line(&LineParameters::from_array(x), &at).y),
            |x| flat::<Dual<5>, 8>(&line(&LineParameters::from_array(x), &at).y),
        );
    }

    #[test]
    fn a_transformer_is_differentiated_by_evaluating_it_on_dual_numbers() {
        let tap = |side, neutral, kind| {
            Some(Tap {
                side,
                neutral,
                kind,
            })
        };
        for (taps, no_load_current, i0) in [
            (
                [tap(TapSide::Hv, 0.0, TapKind::Added), None],
                NoLoadCurrent::Magnitude,
                0.4,
            ),
            (
                [
                    tap(TapSide::Lv, 1.0, TapKind::Added),
                    tap(TapSide::Hv, 0.0, TapKind::Ideal { in_degrees: true }),
                ],
                NoLoadCurrent::Signed,
                -0.4,
            ),
            (
                [
                    tap(TapSide::Lv, 0.0, TapKind::Ideal { in_degrees: false }),
                    tap(
                        TapSide::Hv,
                        0.0,
                        TapKind::Tabulated {
                            ratio: 1.02,
                            degree: 3.0,
                        },
                    ),
                ],
                NoLoadCurrent::Magnitude,
                0.4,
            ),
            ([None, None], NoLoadCurrent::Magnitude, 0.0),
        ] {
            let at = TrafoSetting {
                vn_hv_bus_kv: 110.0,
                vn_lv_bus_kv: 20.0,
                parallel: 2.0,
                sn_mva: 100.0,
                taps,
                no_load_current,
            };
            let pfe = if i0 == 0.0 { 0.0 } else { 25.0 };
            check(
                [
                    25.0, 112.0, 21.0, 12.0, 0.6, pfe, i0, 150.0, -2.0, 1.5, 20.0, 3.0, 0.8, 0.5,
                    0.4, 0.6,
                ],
                |x| flat::<f64, 8>(&trafo(&TrafoParameters::from_array(x), &at).y),
                |x| flat::<Dual<16>, 8>(&trafo(&TrafoParameters::from_array(x), &at).y),
            );
        }
    }

    #[test]
    fn a_shunt_is_differentiated_by_evaluating_it_on_dual_numbers() {
        let at = ShuntSetting {
            vn_bus_kv: 20.0,
            vn_kv: 10.0,
            sn_mva: 100.0,
        };
        check(
            [0.5, -2.0, 3.0],
            |x| flat::<f64, 2>(&[shunt(&ShuntParameters::from_array(x), &at)]),
            |x| flat::<Dual<3>, 2>(&[shunt(&ShuntParameters::from_array(x), &at)]),
        );
    }

    #[test]
    fn a_tap_changer_at_neutral_still_has_a_derivative() {
        let at = TrafoSetting {
            vn_hv_bus_kv: 110.0,
            vn_lv_bus_kv: 20.0,
            parallel: 1.0,
            sn_mva: 100.0,
            taps: [
                Some(Tap {
                    side: TapSide::Hv,
                    neutral: 0.0,
                    kind: TapKind::Added,
                }),
                None,
            ],
            no_load_current: NoLoadCurrent::Magnitude,
        };
        let mut x = [Dual::<16>::constant(0.0); 16];
        for (k, value) in [
            25.0, 110.0, 20.0, 12.0, 0.6, 0.0, 0.0, 0.0, 0.0, 1.5, 0.0, 0.0, 0.0, 0.0, 0.5, 0.5,
        ]
        .into_iter()
        .enumerate()
        {
            x[k] = Dual::variable(value, k);
        }
        let model = trafo(&TrafoParameters::from_array(x), &at);
        assert_eq!(model.ratio.value, 1.0);
        // 1.5 % per step
        assert!((model.ratio.derivative[8] - 0.015).abs() < 1e-15);
    }

    #[test]
    fn three_windings_in_the_zero_sequence_by_hand() {
        use Connection::{Delta, Isolated, StarEarthed};
        // 9, 6 and 16 % of 63 MVA: a star of 9.5, -0.5 and 6.5 %. On the
        // base of 100 MVA and buses of 110, 35 and 10 kV, with a 121 kV
        // winding at 110 kV.
        let p = ZeroTrafo3wParameters {
            sn_mva: [63.0; 3],
            vn_kv: [121.0, 35.0, 10.0],
            vk0_percent: [9.0, 6.0, 16.0],
            vkr0_percent: [0.0; 3],
            zn_ohm: [Cx::zero(); 3],
        };
        let mut at = ZeroTrafo3wSetting {
            vn_bus_kv: [110.0, 35.0, 10.0],
            sn_mva: 100.0,
            taps: [[1.0; 2]; 3],
            windings: [StarEarthed, StarEarthed, Delta],
            inverted: [false; 2],
        };
        let base = 1.1 * 1.1 * 100.0 / 63.0;
        let near = |a: Cx<f64>, re: f64, im: f64| {
            assert!(
                (a.re - re).abs() < 1e-12 * im.abs() && (a.im - im).abs() < 1e-12 * im.abs(),
                "{a:?} is not {re} + j {im}"
            );
        };
        let [hv, mv, lv] = zero_trafo3w(&p, &at);
        let ZeroWinding::Through(y) = hv else {
            panic!("{hv:?}")
        };
        // no ratio between the high-voltage winding and the star point
        for (y, sign) in y.into_iter().zip([1.0, -1.0, -1.0, 1.0]) {
            near(y, 0.0, -sign / (0.095 * base));
        }
        let ZeroWinding::Through(y) = mv else {
            panic!("{mv:?}")
        };
        // from the star point at 110 kV: a ratio of 1.1, and a negative reactance
        let own = 100.0 / 63.0 * -0.005;
        near(y[3], 0.0, -1.0 / own);
        near(y[0], 0.0, -1.0 / own / 1.21);
        near(y[1], 0.0, 1.0 / own / 1.1);
        let ZeroWinding::ToEarth(y) = lv else {
            panic!("{lv:?}")
        };
        near(y, 0.0, -1.0 / (0.065 * base));
        // wound the other way round: the transfer changes its sign, nothing else does
        at.inverted[0] = true;
        let [_, turned, _] = zero_trafo3w(&p, &at);
        let ZeroWinding::Through(y) = turned else {
            panic!("{turned:?}")
        };
        near(y[1], 0.0, -1.0 / own / 1.1);
        near(y[3], 0.0, -1.0 / own);
        at.windings = [Isolated, StarEarthed, Isolated];
        let [hv, _, lv] = zero_trafo3w(&p, &at);
        assert_eq!([hv, lv], [ZeroWinding::Open; 2]);
        // three times what lies between a neutral and earth, in ohm at the
        // terminals: 20 ohm of 35 kV, and with a tap changer there of the
        // voltage it makes, since the star point sees the ratio
        at.inverted[0] = false;
        let with_coil = ZeroTrafo3wParameters {
            zn_ohm: [Cx::zero(), Cx::new(0.0, 20.0), Cx::zero()],
            ..p
        };
        for tap in [1.0, 0.95] {
            at.taps[1][1] = tap;
            let [_, mv, _] = zero_trafo3w(&with_coil, &at);
            let ZeroWinding::Through(y) = mv else {
                panic!("{mv:?}")
            };
            let ohm = 35.0 * 35.0 / 100.0;
            near(y[3], 0.0, -1.0 / (own * tap * tap + 60.0 / ohm));
            near(y[1].scale(1.1), 0.0, -y[3].im * tap);
        }
    }

    #[test]
    fn an_impedance_and_a_three_winding_transformer_are_differentiated_too() {
        check(
            [0.02, 0.1, 0.03, 0.12, 0.001, -0.004, 0.002, 0.003, 40.0],
            |x| flat::<f64, 8>(&impedance(&ImpedanceParameters::from_array(x), 100.0).y),
            |x| flat::<Dual<9>, 8>(&impedance(&ImpedanceParameters::from_array(x), 100.0).y),
        );
        let at = Trafo3wSetting {
            vn_bus_kv: [110.0, 20.0, 10.0],
            sn_mva: 100.0,
            tap: Some((
                Winding::Mv,
                Tap {
                    side: TapSide::Lv,
                    neutral: 0.0,
                    kind: TapKind::Added,
                },
            )),
            loss_side: Winding::Hv,
            no_load_current: NoLoadCurrent::Magnitude,
        };
        let x = [
            63.0, 25.0, 38.0, 110.0, 20.0, 10.0, 10.4, 10.4, 10.4, 0.28, 0.32, 0.35, 35.0, 0.89,
            30.0, 150.0, 2.0, 1.2, 15.0,
        ];
        fn all<T: Real>(models: [TrafoModel<T>; 3]) -> [T; 24] {
            let mut out = [T::constant(0.0); 24];
            for (k, model) in models.iter().enumerate() {
                for (m, value) in flat::<T, 8>(&model.y).into_iter().enumerate() {
                    out[8 * k + m] = value;
                }
            }
            out
        }
        check(
            x,
            |x| all(trafo3w(&Trafo3wParameters::from_array(x), &at)),
            |x| all(trafo3w(&Trafo3wParameters::from_array(x), &at)),
        );
    }
}

/// How a winding of a transformer is connected, as far as the zero sequence
/// goes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Connection {
    /// Delta: zero-sequence current circulates in it and none leaves it.
    Delta,
    /// Star with an isolated neutral, or a zigzag with one: no
    /// zero-sequence current.
    Isolated,
    /// Star with the neutral earthed, directly or through an impedance.
    StarEarthed,
    /// Zigzag with the neutral earthed, directly or through an impedance.
    ZigzagEarthed,
}

/// The zero-sequence parameters of a two-winding transformer, in
/// pandapower's units.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ZeroTrafoParameters<T> {
    /// `sn_mva`
    pub sn_mva: T,
    /// `vn_hv_kv`
    pub vn_hv_kv: T,
    /// `vn_lv_kv`
    pub vn_lv_kv: T,
    /// `vk0_percent`, times a correction factor where one applies
    pub vk0_percent: T,
    /// `vkr0_percent`, times the same factor
    pub vkr0_percent: T,
    /// The magnetising impedance in percent of the transformer's base:
    /// `mag0_percent` of the uncorrected `vk0_percent`. Read only where a
    /// winding leaves the magnetising branch as the path.
    pub vm0_percent: T,
    /// `mag0_rx`
    pub mag0_rx: T,
    /// `si0_hv_partial`
    pub si0_hv_partial: T,
    /// `rn_ohm`: between the earthed neutral and earth.
    pub rn_ohm: T,
    /// `xn_ohm`
    pub xn_ohm: T,
}

/// What the zero-sequence model of a transformer needs besides its
/// parameters.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ZeroTrafoSetting {
    /// Nominal voltage of the high-voltage bus in kV.
    pub vn_hv_bus_kv: f64,
    /// Nominal voltage of the low-voltage bus in kV.
    pub vn_lv_bus_kv: f64,
    /// Number of parallel transformers.
    pub parallel: f64,
    /// Reference power of the network in MVA.
    pub sn_mva: f64,
    /// The high-voltage winding.
    pub hv: Connection,
    /// The low-voltage winding; a zigzag is not modelled there.
    pub lv: Connection,
    /// Of two earthed stars whether they are wound against each other, so
    /// that the zero-sequence voltage of one has the opposite sign of that
    /// of the other.
    pub inverted: bool,
}

/// A two-winding transformer in the zero-sequence network, as a two-port
/// between its buses. Without a path from one side to the other the two
/// off-diagonal admittances are zero, and a side that offers no path at
/// all has a zero on the diagonal.
///
/// The short-circuit impedance `Z0` is the one measured from the earthed
/// side, so a winding in delta on the other side is in it already:
///
/// | High, low | At the high-voltage bus | At the low-voltage bus |
/// |---|---|---|
/// | earthed star, delta | `Z0 + 3 ZN` to earth | nothing |
/// | delta, earthed star | nothing | `Z0 + 3 ZN` to earth |
/// | earthed star, isolated | `Z0 + Zm + 3 ZN` to earth | nothing |
/// | isolated, earthed star | nothing | `Z0 + Zm + 3 ZN` to earth |
/// | earthed star, earthed star | a T of `s Z0 + 3 ZN`, `Zm` and `(1 - s) Z0`, `ZN` at the high-voltage neutral |
/// | earthed zigzag, any | `s Z0 + 3 ZN` to earth | `(1 - s) Z0 + Zm` to earth if an earthed star, else nothing |
///
/// with `s` the share `si0_hv_partial`. Everything else is open.
pub fn zero_trafo<T: Real>(p: &ZeroTrafoParameters<T>, at: &ZeroTrafoSetting) -> TwoPort<T> {
    let c = T::constant;
    let zero = Cx::zero();
    // from the transformer's base to the base of either bus
    let to_hv = p.vn_hv_kv * p.vn_hv_kv / p.sn_mva
        * c(at.sn_mva / (at.vn_hv_bus_kv * at.vn_hv_bus_kv * at.parallel));
    let to_lv = p.vn_lv_kv * p.vn_lv_kv / p.sn_mva
        * c(at.sn_mva / (at.vn_lv_bus_kv * at.vn_lv_bus_kv * at.parallel));
    let x0 = (p.vk0_percent * p.vk0_percent - p.vkr0_percent * p.vkr0_percent).sqrt_or_zero();
    let zk = Cx::new(p.vkr0_percent, x0).scale(c(0.01));
    let xm = p.vm0_percent * c(0.01) / (p.mag0_rx * p.mag0_rx + c(1.0)).sqrt();
    let zm = Cx::new(xm * p.mag0_rx, xm);
    let zn = Cx::new(p.rn_ohm, p.xn_ohm).scale(c(3.0 * at.sn_mva));
    let zn_hv = zn.scale(c(1.0 / (at.vn_hv_bus_kv * at.vn_hv_bus_kv)));
    let zn_lv = zn.scale(c(1.0 / (at.vn_lv_bus_kv * at.vn_lv_bus_kv)));
    let s = p.si0_hv_partial;
    use Connection::{Delta, Isolated, StarEarthed, ZigzagEarthed};
    match (at.hv, at.lv) {
        (StarEarthed, Delta) => [(zk.scale(to_hv) + zn_hv).inv(), zero, zero, zero],
        (Delta, StarEarthed) => [zero, zero, zero, (zk.scale(to_lv) + zn_lv).inv()],
        (StarEarthed, Isolated) => [((zk + zm).scale(to_hv) + zn_hv).inv(), zero, zero, zero],
        (Isolated, StarEarthed) => [zero, zero, zero, ((zk + zm).scale(to_lv) + zn_lv).inv()],
        (StarEarthed, StarEarthed) => {
            // on the base of the low-voltage bus, behind an ideal ratio
            let ratio2 = to_hv / to_lv;
            let z1 = zk.scale(s * to_lv) + zn_hv.scale(c(1.0) / ratio2);
            let z2 = zk.scale((c(1.0) - s) * to_lv);
            let zm = zm.scale(to_lv);
            let det = z1 * z2 + z1 * zm + z2 * zm;
            let ratio = ratio2.sqrt() * c(if at.inverted { -1.0 } else { 1.0 });
            let transfer = -(zm / det).scale(c(1.0) / ratio);
            [
                ((z2 + zm) / det).scale(c(1.0) / ratio2),
                transfer,
                transfer,
                (z1 + zm) / det,
            ]
        }
        (ZigzagEarthed, lv) => [
            (zk.scale(s * to_hv) + zn_hv).inv(),
            zero,
            zero,
            if lv == StarEarthed {
                (zk.scale(c(1.0) - s) + zm).scale(to_lv).inv()
            } else {
                zero
            },
        ],
        _ => [zero; 4],
    }
}

/// The zero-sequence parameters of a three-winding transformer, in
/// pandapower's units.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ZeroTrafo3wParameters<T> {
    /// `sn_hv_mva`, `sn_mv_mva`, `sn_lv_mva`
    pub sn_mva: [T; 3],
    /// `vn_hv_kv`, `vn_mv_kv`, `vn_lv_kv`
    pub vn_kv: [T; 3],
    /// `vk0_hv_percent` (high to medium), `vk0_mv_percent` (medium to low),
    /// `vk0_lv_percent` (high to low), each times a correction factor where
    /// one applies
    pub vk0_percent: [T; 3],
    /// `vkr0_hv_percent`, `vkr0_mv_percent`, `vkr0_lv_percent`, times the
    /// same factors
    pub vkr0_percent: [T; 3],
    /// What lies between the neutral of every earthed star and earth in ohm.
    pub zn_ohm: [Cx<T>; 3],
}

/// What the zero-sequence model of a three-winding transformer needs
/// besides its parameters.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ZeroTrafo3wSetting {
    /// Nominal voltages of the buses on the three sides in kV.
    pub vn_bus_kv: [f64; 3],
    /// Reference power of the network in MVA.
    pub sn_mva: f64,
    /// For each of the three branches of the positive sequence what the tap
    /// changers make of the rated voltages at its two ends, as factors.
    pub taps: [[f64; 2]; 3],
    /// The three windings: high, medium, low voltage.
    pub windings: [Connection; 3],
    /// For the medium- and the low-voltage winding whether its zero-sequence
    /// voltage has the opposite sign of that at the star point: it is an
    /// earthed star wound against the first one.
    pub inverted: [bool; 2],
}

/// What a winding of a three-winding transformer is in the zero sequence.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum ZeroWinding<T> {
    /// It carries no zero-sequence current.
    Open,
    /// An earthed star: a branch between its bus and the star point, with
    /// the ends of the branch it is in the positive sequence.
    Through(TwoPort<T>),
    /// A delta: the current circulates in it, which joins the star point to
    /// earth through this admittance. Its bus sees nothing of it.
    ToEarth(Cx<T>),
}

/// A three-winding transformer in the zero-sequence network: the star of the
/// positive sequence ([`trafo3w`]) with the zero-sequence short-circuit
/// voltages, and at the end of every winding what its connection makes of
/// it; in an earthed star three times what lies between its neutral and
/// earth is in series. A magnetising branch is not part of it: where no
/// winding is a delta it is open at the star point.
pub fn zero_trafo3w<T: Real>(
    p: &ZeroTrafo3wParameters<T>,
    at: &ZeroTrafo3wSetting,
) -> [ZeroWinding<T>; 3] {
    let c = T::constant;
    // Per unit of the network's power at the rated voltage of the winding.
    let star = star_of_three(p.sn_mva, p.vk0_percent, p.vkr0_percent);
    let own = |k: usize| {
        let (vk, vkr) = star[k];
        let x = (vk * vk - vkr * vkr).sqrt_or_zero();
        let x = if vk.value() < 0.0 { -x } else { x };
        Cx::new(vkr, x).scale(c(0.01 * at.sn_mva) / p.sn_mva[k])
    };
    let star_kv = at.vn_bus_kv[0];
    [0, 1, 2].map(|k| match at.windings[k] {
        Connection::StarEarthed => {
            // The branch it is in the positive sequence: the impedance at
            // the end of the lower voltage, behind the ratio of its ends.
            let ends = [p.vn_kv[0] * c(at.taps[k][0]), p.vn_kv[k] * c(at.taps[k][1])];
            let terminal = if k == 0 { ends[0] } else { ends[1] };
            let zn = p.zn_ohm[k].scale(c(3.0 * at.sn_mva) / (terminal * terminal));
            let [hv, lv] = [ends[0] / c(star_kv), ends[1] / c(at.vn_bus_kv[k])];
            let y = (own(k) + zn).scale(lv * lv).inv();
            let turned = c(if k > 0 && at.inverted[k - 1] {
                -1.0
            } else {
                1.0
            });
            let by_ratio = turned * lv / hv;
            let transfer = -y.scale(by_ratio);
            ZeroWinding::Through([y.scale(by_ratio * by_ratio), transfer, transfer, y])
        }
        Connection::Delta => {
            // from the star point, whose voltage is that of the
            // high-voltage winding without its tap changer
            let ratio = p.vn_kv[0] / c(star_kv);
            ZeroWinding::ToEarth(own(k).scale(ratio * ratio).inv())
        }
        Connection::Isolated | Connection::ZigzagEarthed => ZeroWinding::Open,
    })
}

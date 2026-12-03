//! The zero-sequence network, for faults to earth (ADR-0009).
//!
//! As pandapower 3.5.6 builds it for `calc_sc(fault="1ph")`, found by
//! comparing its outputs with closed forms
//! (`experiments/unbalanced-conventions/`); or, for perunit's model of the
//! behaviour of a network in a fault, without those of pandapower's
//! conventions that are not physics.
//!
//! What is in it: external grids by `x0x` and `r0x0`; lines by `r0`, `x0`
//! and their capacitance to earth `c0` as a pi section; two-winding
//! transformers by vector group, with their neutral impedance; switches
//! with an impedance, as in the positive sequence; with pandapower's
//! conventions, synchronous generators as a large impedance to earth.
//! Machines, converters, loads, shunts and ward equivalents carry no
//! zero-sequence current. For the model of the behaviour, besides:
//! capacitances to earth at buses, and arc-suppression coils tuned to the
//! capacitance of the part of the network they are in.

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{Complex64, CscMatrix, ZeroSequence};

use crate::CompileError;
use crate::elements::{self, Rows, finite};
use crate::short_circuit::{Fault, with_ratio};
use crate::topology::{Topology, UnionFind};

/// How the zero-sequence network is built.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Conventions {
    /// The calculation the impedances are for: the voltage factor in the
    /// impedance of external grids, the temperature of lines, the
    /// correction factor `K_T` of transformers.
    pub fault: Fault,
    /// Whether `K_T` applies to the zero-sequence impedance of transformers
    /// as it does to their positive-sequence impedance.
    pub correct_transformers: bool,
    /// pandapower's conventions where they are its own: the leakage of a
    /// `ZNd` transformer on the base of the low-voltage side; the neutral
    /// impedance of a `YNyn` transformer counted `t^2` times; generators as
    /// `(1 + j) 1000 Un^2` ohm to earth. Without them: `ZNd` on the rating
    /// of its high-voltage side, the neutral impedance as it is, generators
    /// with their star points isolated.
    pub as_pandapower: bool,
    /// The voltage factor in the impedance of external grids, where it is
    /// not that of `fault`.
    pub voltage_factor: Option<f64>,
}

/// An arc-suppression coil at the neutral of a transformer that tracks the
/// capacitance of the part of the network it is in.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Coil {
    /// `v = (I_C - I_L) / I_C`: negative for a coil that overcompensates.
    pub detuning: f64,
    /// The current through its resistance, in units of the capacitive
    /// current `I_C`.
    pub damping: f64,
}

/// What the model of the behaviour adds to the zero-sequence network.
#[derive(Debug, Clone, Copy, Default)]
pub(crate) struct Extras<'a> {
    /// Capacitances to earth: row and susceptance, per unit.
    pub capacitance: &'a [(ElementRef, usize, f64)],
    /// Transformers whose neutral holds a tuned coil, by position in the
    /// table.
    pub coils: &'a [(usize, Coil)],
}

/// What an element puts into the zero-sequence network.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) enum Contribution {
    /// An admittance to earth at a row, per unit.
    Shunt { row: usize, y: Complex64 },
    /// A two-port `[Yff, Yft, Ytf, Ytt]` between two rows, per unit.
    TwoPort {
        from: usize,
        to: usize,
        y: [Complex64; 4],
    },
}

/// The zero-sequence network and how it came about.
#[derive(Debug, Clone)]
pub(crate) struct ZeroNetwork {
    pub sequence: ZeroSequence,
    /// Element by element.
    pub contributions: Vec<(ElementRef, Contribution)>,
    /// For every row, its part of the network: rows joined by two-ports
    /// share it.
    pub part: Vec<usize>,
    /// For every row, the capacitive susceptance to earth of its part, per
    /// unit.
    pub capacitance: Vec<f64>,
}

/// A two-winding transformer's vector group, as far as the zero sequence
/// is concerned.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Group {
    /// Star earthed at the high-voltage side, delta at the low-voltage side.
    YNd,
    /// Delta at the high-voltage side, star earthed at the low-voltage side.
    Dyn,
    /// Star earthed at the high-voltage side, star at the low-voltage side.
    YNy,
    /// Star at the high-voltage side, star earthed at the low-voltage side.
    Yyn,
    /// Both stars earthed.
    YNyn,
    /// Zigzag earthed at the high-voltage side, delta at the low-voltage side.
    ZNd,
    /// No zero-sequence current on either side: `Yy`, `Yd`, `Dy`, `Dd`.
    Blocks,
}

fn group(text: Option<&str>, element: ElementRef) -> Result<Group, CompileError> {
    match text {
        None | Some("") => Err(CompileError::MissingValue {
            element,
            column: "vector_group",
        }),
        Some("YNd") => Ok(Group::YNd),
        Some("Dyn") => Ok(Group::Dyn),
        Some("YNy") => Ok(Group::YNy),
        Some("Yyn") => Ok(Group::Yyn),
        Some("YNyn") => Ok(Group::YNyn),
        Some("ZNd") => Ok(Group::ZNd),
        Some("Yy" | "Yd" | "Dy" | "Dd") => Ok(Group::Blocks),
        Some("Yzn") => Err(CompileError::Unsupported {
            element,
            what: "the vector group Yzn in a fault to earth",
        }),
        Some(_) => Err(CompileError::BadValue {
            element,
            column: "vector_group",
            problem: "has to be one of Dyn, YNd, YNy, Yyn, YNyn, ZNd, Yy, Yd, Dy, Dd, without the clock number",
        }),
    }
}

/// Triplets of the matrix and what is known of its paths to earth.
struct Builder {
    triplets: Vec<(usize, usize, Complex64)>,
    joined: UnionFind,
    to_earth: Vec<bool>,
    contributions: Vec<(ElementRef, Contribution)>,
    capacitance: Vec<f64>,
}

impl Builder {
    fn new(n: usize) -> Self {
        Self {
            // a diagonal entry for every row
            triplets: (0..n).map(|row| (row, row, Complex64::ZERO)).collect(),
            joined: UnionFind((0..n).collect()),
            to_earth: vec![false; n],
            contributions: Vec::new(),
            capacitance: vec![0.0; n],
        }
    }

    /// An admittance to earth at `row`.
    fn shunt(&mut self, element: ElementRef, row: usize, y: Complex64) {
        self.triplets.push((row, row, y));
        self.to_earth[row] = true;
        self.contributions
            .push((element, Contribution::Shunt { row, y }));
    }

    /// A two-port `[Yff, Yft, Ytf, Ytt]`; `earthed` if it has a path to
    /// earth of its own.
    fn two_port(
        &mut self,
        element: ElementRef,
        from: usize,
        to: usize,
        y: [Complex64; 4],
        earthed: bool,
    ) {
        self.triplets.extend([
            (from, from, y[0]),
            (from, to, y[1]),
            (to, from, y[2]),
            (to, to, y[3]),
        ]);
        self.joined.union(from, to);
        if earthed {
            self.to_earth[from] = true;
            self.to_earth[to] = true;
        }
        self.contributions
            .push((element, Contribution::TwoPort { from, to, y }));
    }

    /// The capacitive susceptance of every row's part.
    fn capacitance_of_parts(&mut self) -> (Vec<usize>, Vec<f64>) {
        let n = self.to_earth.len();
        let part: Vec<usize> = (0..n).map(|row| self.joined.find(row)).collect();
        let mut sum = vec![0.0; n];
        for row in 0..n {
            sum[part[row]] += self.capacitance[row];
        }
        let capacitance = (0..n).map(|row| sum[part[row]]).collect();
        (part, capacitance)
    }

    fn finish(mut self) -> ZeroNetwork {
        let n = self.to_earth.len();
        let (part, capacitance) = self.capacitance_of_parts();
        let mut root_earthed = vec![false; n];
        for row in 0..n {
            if self.to_earth[row] {
                root_earthed[part[row]] = true;
            }
        }
        let earthed = (0..n).map(|row| root_earthed[part[row]]).collect();
        ZeroNetwork {
            sequence: ZeroSequence {
                ybus: CscMatrix::from_triplets(n, n, &self.triplets),
                earthed,
            },
            contributions: self.contributions,
            part,
            capacitance,
        }
    }
}

/// A value that has to be finite and positive.
fn positive(value: f64, element: ElementRef, column: &'static str) -> Result<f64, CompileError> {
    if value.is_nan() {
        Err(CompileError::MissingValue { element, column })
    } else if value.is_finite() && value > 0.0 {
        Ok(value)
    } else {
        Err(CompileError::BadValue {
            element,
            column,
            problem: "has to be positive",
        })
    }
}

/// A value that has to be finite and zero or positive.
fn not_negative(
    value: f64,
    element: ElementRef,
    column: &'static str,
) -> Result<f64, CompileError> {
    if value.is_nan() {
        Err(CompileError::MissingValue { element, column })
    } else if value.is_finite() && value >= 0.0 {
        Ok(value)
    } else {
        Err(CompileError::BadValue {
            element,
            column,
            problem: "has to be zero or positive",
        })
    }
}

/// The zero-sequence network of `net` between the rows of `topology`.
///
/// # Errors
///
/// Zero-sequence data missing for an element that takes part, named; an
/// element whose zero-sequence model is not established (a three-winding
/// transformer, an impedance element, the vector group `Yzn`).
pub(crate) fn zero_sequence(
    net: &Network,
    topology: &Topology,
    rows: &Rows<'_>,
    n: usize,
    conventions: &Conventions,
) -> Result<ZeroSequence, CompileError> {
    zero_network(net, topology, rows, n, conventions, &Extras::default())
        .map(|network| network.sequence)
}

/// The zero-sequence network of `net` between the rows of `topology`, with
/// the additions of the model of the behaviour, element by element.
///
/// # Errors
///
/// As [`zero_sequence`]; a coil at a transformer that is not earthed at
/// one side only.
pub(crate) fn zero_network(
    net: &Network,
    topology: &Topology,
    rows: &Rows<'_>,
    n: usize,
    conventions: &Conventions,
    extras: &Extras<'_>,
) -> Result<ZeroNetwork, CompileError> {
    let sn = net.sn_mva;
    let fault = conventions.fault;
    let mut builder = Builder::new(n);
    // (element, row) of the coils, put in once the capacitances are known
    let mut coils: Vec<(ElementRef, usize, Coil)> = Vec::new();

    // External grids: X0 = x0x X1, R0 = r0x0 X0; an infinite x0x is no path.
    for i in 0..net.ext_grids.len() {
        let t = &net.ext_grids;
        let element = ElementRef::new(Kind::ExtGrid, t.index[i]);
        let (vn, row) = rows.bus(element, "bus", t.bus[i])?;
        let (true, Some(row)) = (t.in_service[i], row) else {
            continue;
        };
        // the positive-sequence values have been checked by the caller
        let (power, r_over_x, x0x, r0x0, columns) = if fault.maximum {
            let columns = ["x0x_max", "r0x0_max"];
            (
                t.s_sc_max_mva[i],
                t.rx_max[i],
                t.x0x_max[i],
                t.r0x0_max[i],
                columns,
            )
        } else {
            let columns = ["x0x_min", "r0x0_min"];
            (
                t.s_sc_min_mva[i],
                t.rx_min[i],
                t.x0x_min[i],
                t.r0x0_min[i],
                columns,
            )
        };
        if x0x == f64::INFINITY {
            continue;
        }
        if x0x.is_nan() {
            return Err(CompileError::MissingValue {
                element,
                column: columns[0],
            });
        }
        if !(x0x.is_finite() && x0x > 0.0) {
            return Err(CompileError::BadValue {
                element,
                column: columns[0],
                problem: "has to be positive, or infinite for a feeder without a zero-sequence path",
            });
        }
        let r0x0 = not_negative(r0x0, element, columns[1])?;
        let c = conventions.voltage_factor.unwrap_or_else(|| fault.c(vn));
        let x1 = with_ratio(c * sn / power, r_over_x).im;
        let z0 = Complex64::new(r0x0 * x0x * x1, x0x * x1);
        builder.shunt(element, row, z0.inv());
    }

    // Synchronous generators: pandapower puts (1 + j) 1000 Un^2 ohm to
    // earth at their bus, whatever their rating; otherwise nothing.
    if conventions.as_pandapower {
        for i in 0..net.gens.len() {
            let t = &net.gens;
            let element = ElementRef::new(Kind::Gen, t.index[i]);
            let (_, row) = rows.bus(element, "bus", t.bus[i])?;
            if let (true, Some(row)) = (t.in_service[i], row) {
                builder.shunt(element, row, Complex64::new(1000.0 * sn, 1000.0 * sn).inv());
            }
        }
    }

    // Lines: (r0 + j x0) in series, c0 half at either end.
    for i in 0..net.lines.len() {
        let ends = &topology.lines[i];
        let ([Some(from), Some(to)], true) = (ends.rows, ends.kept) else {
            continue;
        };
        let t = &net.lines;
        let element = ElementRef::new(Kind::Line, t.index[i]);
        let (vn, _) = rows.bus(element, "from_bus", t.from_bus[i])?;
        let mut r0 = finite(t.r0_ohm_per_km[i], element, "r0_ohm_per_km")?;
        let x0 = finite(t.x0_ohm_per_km[i], element, "x0_ohm_per_km")?;
        let c0 = not_negative(t.c0_nf_per_km[i], element, "c0_nf_per_km")?;
        if !fault.maximum {
            // as the positive-sequence resistance: checked there
            r0 *= 1.0 + 0.004 * (t.endtemp_degree[i] - 20.0);
        }
        let (length, parallel) = (t.length_km[i], t.parallel[i] as f64);
        let base = vn * vn / sn;
        let z = Complex64::new(r0, x0) * (length / (parallel * base));
        if z == Complex64::ZERO {
            return Err(CompileError::ZeroImpedance { element });
        }
        let ys = z.inv();
        let half = Complex64::new(0.0, c0 * 2.0 * std::f64::consts::PI * net.f_hz * 1e-9)
            * (length * parallel * base / 2.0);
        builder.capacitance[from] += half.im;
        builder.capacitance[to] += half.im;
        builder.two_port(
            element,
            from,
            to,
            [ys + half, -ys, -ys, ys + half],
            half != Complex64::ZERO,
        );
    }

    // Two-winding transformers, by vector group.
    for i in 0..net.trafos.len() {
        let ends = &topology.trafos[i];
        let ([Some(from), Some(to)], true) = (ends.rows, ends.kept) else {
            continue;
        };
        let t = &net.trafos;
        let element = ElementRef::new(Kind::Trafo, t.index[i]);
        let group = group(t.vector_group[i].as_deref(), element)?;
        if group == Group::Blocks {
            if extras.coils.iter().any(|(position, _)| *position == i) {
                return Err(CompileError::BadValue {
                    element,
                    column: "vector_group",
                    problem: "has no earthed star point for a tuned coil",
                });
            }
            continue;
        }
        let (vn_hv, _) = rows.bus(element, "hv_bus", t.hv_bus[i])?;
        let (vn_lv, _) = rows.bus(element, "lv_bus", t.lv_bus[i])?;
        // checked by the positive sequence
        let (rated_mva, rated_hv, rated_lv) = (t.sn_mva[i], t.vn_hv_kv[i], t.vn_lv_kv[i]);
        let parallel = t.parallel[i] as f64;
        let vk0 = positive(t.vk0_percent[i], element, "vk0_percent")?;
        let vkr0 = not_negative(t.vkr0_percent[i], element, "vkr0_percent")?;
        if vkr0 > vk0 {
            return Err(CompileError::BadValue {
                element,
                column: "vkr0_percent",
                problem: "exceeds vk0_percent: the resistive part of an impedance cannot exceed the impedance",
            });
        }
        // per unit of the rating
        let z0 = Complex64::new(vkr0, (vk0 * vk0 - vkr0 * vkr0).sqrt()) / 100.0;
        let correction = if conventions.correct_transformers {
            fault.transformer_correction(t.vk_percent[i], t.vkr_percent[i], vn_lv)
        } else {
            1.0
        };
        let leakage = z0 * correction;
        let magnetising = || -> Result<Complex64, CompileError> {
            let mag0 = positive(t.mag0_percent[i], element, "mag0_percent")?;
            let r_over_x = not_negative(t.mag0_rx[i], element, "mag0_rx")?;
            Ok(Complex64::new(r_over_x, 1.0) * (mag0 / 100.0 * z0.norm() / r_over_x.hypot(1.0)))
        };
        let share = || -> Result<f64, CompileError> {
            let share = not_negative(t.si0_hv_partial[i], element, "si0_hv_partial")?;
            if share > 1.0 {
                return Err(CompileError::BadValue {
                    element,
                    column: "si0_hv_partial",
                    problem: "has to be a share, between 0 and 1",
                });
            }
            Ok(share)
        };
        let or_zero = |value: f64| if value.is_nan() { 0.0 } else { value };
        let neutral = Complex64::new(or_zero(t.rn_ohm[i]), or_zero(t.xn_ohm[i]));
        if !(neutral.re.is_finite() && neutral.im.is_finite()) {
            return Err(CompileError::BadValue {
                element,
                column: "xn_ohm",
                problem: "and rn_ohm have to be finite",
            });
        }
        // An impedance to earth at a side, in ohm: the windings' (on the
        // given base, shared by the transformers in parallel) and three
        // times the neutral's (one for all of them, as pandapower has it).
        let coil = extras
            .coils
            .iter()
            .find(|(position, _)| *position == i)
            .map(|(_, coil)| *coil);
        let mut to_earth = |row: usize, vn_bus: f64, windings: Complex64, base_kv2: f64| {
            if let Some(coil) = coil {
                // the coil takes the place of the transformer's path to earth
                coils.push((element, row, coil));
                return Ok(());
            }
            let ohm = windings * (base_kv2 / rated_mva / parallel) + neutral * 3.0;
            let z = ohm * (sn / (vn_bus * vn_bus));
            if z == Complex64::ZERO {
                return Err(CompileError::ZeroImpedance { element });
            }
            builder.shunt(element, row, z.inv());
            Ok(())
        };
        if coil.is_some() && group == Group::YNyn {
            return Err(CompileError::BadValue {
                element,
                column: "vector_group",
                problem: "has to be earthed at one side only for a tuned coil at its neutral",
            });
        }
        match group {
            Group::YNd => to_earth(from, vn_hv, leakage, rated_hv * rated_hv)?,
            Group::Dyn => to_earth(to, vn_lv, leakage, rated_lv * rated_lv)?,
            Group::YNy => to_earth(from, vn_hv, leakage + magnetising()?, rated_hv * rated_hv)?,
            Group::Yyn => to_earth(to, vn_lv, leakage + magnetising()?, rated_lv * rated_lv)?,
            Group::ZNd => {
                let base = if conventions.as_pandapower {
                    // the leakage in per unit of the network at the
                    // low-voltage side, put at the high-voltage bus as it is
                    let turns = rated_lv / vn_lv;
                    turns * turns * vn_hv * vn_hv
                } else {
                    rated_hv * rated_hv
                };
                to_earth(from, vn_hv, leakage * share()?, base)?;
            }
            Group::YNyn => {
                // A T in per unit of the network referred to the low-voltage
                // side, the leakage split by si0_hv_partial, the
                // magnetising branch in the middle; the ideal transformer
                // of the off-nominal ratio at the high-voltage side.
                let turns = rated_lv / vn_lv;
                let to_network = turns * turns * sn / rated_mva / parallel;
                let ratio = (rated_hv / vn_hv) / turns;
                let mut neutral = neutral * (3.0 * sn / (vn_hv * vn_hv));
                if !conventions.as_pandapower {
                    // inside the ideal transformer
                    neutral /= ratio * ratio;
                }
                let legs = leakage * to_network + neutral;
                let share = share()?;
                let (za, zb) = (legs * share, legs * (1.0 - share));
                let ym = (magnetising()? * to_network).inv();
                let z_pi = za + zb + za * zb * ym;
                if z_pi == Complex64::ZERO {
                    return Err(CompileError::ZeroImpedance { element });
                }
                let ys = z_pi.inv();
                let (y_from, y_to) = (zb * ym * ys, za * ym * ys);
                let y = [
                    (ys + y_from) / (ratio * ratio),
                    -ys / ratio,
                    -ys / ratio,
                    ys + y_to,
                ];
                builder.two_port(element, from, to, y, true);
            }
            Group::Blocks => unreachable!("skipped above"),
        }
    }

    // Switches with an impedance: as in the positive sequence.
    for i in 0..net.switches.len() {
        if let Some(rows_of_switch) = topology.switches[i] {
            let branch = elements::switch(rows, i, rows_of_switch)?;
            builder.two_port(branch.element, branch.from, branch.to, branch.y, false);
        }
    }

    // Capacitances to earth at buses.
    for &(element, row, susceptance) in extras.capacitance {
        if susceptance != 0.0 {
            builder.capacitance[row] += susceptance;
            builder.shunt(element, row, Complex64::new(0.0, susceptance));
        }
    }

    // Not established: refused rather than left out.
    for i in 0..net.impedances.len() {
        if let ([Some(_), Some(_)], true) =
            (topology.impedances[i].rows, topology.impedances[i].kept)
        {
            return Err(CompileError::Unsupported {
                element: ElementRef::new(Kind::Impedance, net.impedances.index[i]),
                what: "an impedance element in a fault to earth",
            });
        }
    }
    for (i, star) in topology.trafo3ws.iter().enumerate() {
        if star.is_ok() {
            return Err(CompileError::Unsupported {
                element: ElementRef::new(Kind::Trafo3w, net.trafo3ws.index[i]),
                what: "a three-winding transformer in a fault to earth",
            });
        }
    }
    // Coils, tuned to the capacitance of their part: I_L = (1 - v) I_C
    // through the inductance, d I_C through the resistance.
    let (part, capacitance) = builder.capacitance_of_parts();
    let mut compensated: Vec<usize> = Vec::new();
    for (element, row, coil) in coils {
        if compensated.contains(&part[row]) {
            return Err(CompileError::BadOption {
                option: "coils",
                problem: format!(
                    "puts a second tuned coil, at {element}, into a part of the zero-sequence network that one coil compensates"
                ),
            });
        }
        compensated.push(part[row]);
        let y = Complex64::new(coil.damping, -(1.0 - coil.detuning)) * capacitance[row];
        if y != Complex64::ZERO {
            builder.shunt(element, row, y);
        }
    }
    Ok(builder.finish())
}

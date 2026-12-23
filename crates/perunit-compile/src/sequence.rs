//! The network as three sequence networks, for unbalanced faults
//! (IEC 60909-0:2016; ADR-0005, amendment 4).
//!
//! * **Positive sequence**: the network of
//!   [`compile_short_circuit`], unchanged. Vector groups are left out of it,
//!   as the standard has it; [`SequenceNetworks::shift`] says by what angle
//!   the positive-sequence quantities of a row are turned against it, and
//!   those of the negative sequence the other way.
//! * **Negative sequence**: a matrix of its own. Today it holds the same
//!   numbers as the positive one, since the model has no negative-sequence
//!   reactance of machines.
//! * **Zero sequence**: lines with their zero-sequence impedance and
//!   capacitance, impedance elements with their zero-sequence values,
//!   transformers of two and of three windings by vector group, and what
//!   connects the network to earth: earthed neutrals of transformers,
//!   feeders, generators and earthing transformers (`net.earthing`,
//!   ADR-0010).
//!
//! Zero-sequence current needs a way back. A part of the network that is
//! joined to earth by nothing, not even by a capacitance, has no rows in
//! the zero-sequence matrix: its impedance is infinite, and the matrix is
//! not made regular with small numbers. A part in which no neutral is
//! earthed, and which reaches earth through the admittances to earth of its
//! lines and impedance elements only, has rows. With lines these are their
//! capacitances, and a line-to-earth fault there drives the capacitive
//! earth-fault current; an impedance element may have a conductance or an
//! inductive susceptance to earth, and counts in the same way.
//!
//! A three-winding transformer is the star of its three zero-sequence
//! impedances at the star point the positive sequence has too. Each winding
//! follows one rule ([`models::zero_trafo3w`]): an earthed star joins the
//! star point to its bus, with three times what `net.earthing` puts between
//! its neutral and earth in series; a delta joins the star point to earth;
//! an isolated star does nothing. A star point that nothing reaches has no
//! row. There is no magnetising branch.
//!
//! Open in the zero sequence, by assumption: loads, shunts, motors, static
//! generators, ward equivalents. Refused by name: a zigzag at the
//! low-voltage side of a two-winding transformer; a zigzag or an
//! auto-connected winding in the vector group of a three-winding
//! transformer.

use std::collections::HashMap;

use perunit_model::{ElementRef, Kind, Network};
use perunit_numeric::{Complex64, CscMatrix, FaultProblem, SequenceFaultProblem};

use crate::elements::{Branch, finite};
use crate::models::{
    self, Connection, ImpedanceParameters, LineParameters, LineSetting, ZeroTrafo3wParameters,
    ZeroTrafo3wSetting, ZeroTrafoParameters, ZeroTrafoSetting,
};
use crate::scalar::Cx;
use crate::short_circuit::{ShortCircuit, ShortCircuitOptions, compile_short_circuit};
use crate::{CompileError, earthing};

/// How zero-sequence current gets from a row back to the sources.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ZeroPath {
    /// Not at all: the row is not in the zero-sequence matrix.
    Open,
    /// Through the admittances to earth of lines and impedance elements
    /// only: no neutral is earthed. Of lines these are the capacitances
    /// (and `g0_us_per_km`), which give the kind its name; an impedance
    /// element may have a conductance or an inductive susceptance there.
    Capacitive,
    /// Through an earthed neutral, a feeder or an earthing transformer.
    Earthed,
}

/// A connection from a row to earth in the zero sequence.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EarthShunt {
    /// The transformer, feeder or generator, or the row of `net.earthing`.
    pub element: ElementRef,
    /// The row of the problem it is at.
    pub row: usize,
    /// Its admittance, per unit.
    pub y: Complex64,
}

/// The neutral of a winding of a three-winding transformer that a row of
/// `net.earthing` earths, with its disconnector closed.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EarthedNeutral {
    /// The row of `net.earthing`.
    pub element: ElementRef,
    /// The position in `zero_branches` of the branch of the winding; `None`
    /// if the transformer passes no zero-sequence current at all.
    pub branch: Option<usize>,
    /// Whether the bus of the winding is the to-side of that branch: so it
    /// is for the medium- and the low-voltage winding.
    pub bus_at_to: bool,
    /// What lies between the neutral and earth, in ohm.
    pub zn_ohm: Complex64,
}

/// A network compiled for unbalanced faults.
#[derive(Debug, Clone)]
pub struct SequenceNetworks {
    /// The positive-sequence network: that of a three-phase fault.
    pub positive: ShortCircuit,
    /// The admittance matrix of the negative sequence, with the rows of the
    /// positive one.
    pub y2: CscMatrix<Complex64>,
    /// The admittance matrix of the zero sequence. It has the rows that
    /// have a path, see `zero_row`.
    pub y0: CscMatrix<Complex64>,
    /// For every row of the problem its row in `y0`, if it has one.
    pub zero_row: Vec<Option<usize>>,
    /// For every row of the problem, how zero-sequence current returns.
    pub zero_path: Vec<ZeroPath>,
    /// For every row the angle in radians by which the vector groups turn
    /// its positive-sequence voltages and currents, against the first row
    /// of the part of the network it is in. The negative sequence is turned
    /// by the opposite angle, the zero sequence not at all.
    pub shift: Vec<f64>,
    /// The branches of the zero sequence between rows of the problem: lines,
    /// impedance elements, switches with an impedance, transformers with
    /// both neutrals earthed, and the earthed star windings of
    /// three-winding transformers, from the star point to their bus.
    pub zero_branches: Vec<Branch>,
    /// For every branch of the positive sequence the position in
    /// `zero_branches` of its zero-sequence branch, if it has one.
    pub zero_branch_of: Vec<Option<usize>>,
    /// What connects rows to earth, the admittances to earth of lines and
    /// impedance elements apart. A delta winding of a three-winding
    /// transformer is here, at the row of the star point.
    pub earth: Vec<EarthShunt>,
    /// The neutrals of windings of three-winding transformers that rows of
    /// `net.earthing` earth.
    pub neutrals: Vec<EarthedNeutral>,
}

impl SequenceNetworks {
    /// The numeric problem for the solve layer. The current sources of the
    /// positive sequence are left out: what converters feed into an
    /// unbalanced fault is not modelled.
    pub fn problem(&self) -> SequenceFaultProblem {
        SequenceFaultProblem {
            positive: FaultProblem {
                current_sources: Vec::new(),
                ..self.positive.problem.clone()
            },
            y2: self.y2.clone(),
            y0: self.y0.clone(),
            zero_row: self.zero_row.clone(),
        }
    }
}

/// The connection of the two windings from a vector group such as `"Dyn"`,
/// `"YNd5"` or `"ZNyn"`: letters for the high-voltage side, then for the
/// low-voltage side, in either case, an `n` for a neutral that is earthed;
/// a clock number at the end is not read.
pub fn windings(vector_group: &str) -> Option<(Connection, Connection)> {
    let group = vector_group
        .trim()
        .trim_end_matches(|c: char| c.is_ascii_digit())
        .to_ascii_lowercase();
    const SIDES: [(&str, Connection); 5] = [
        ("zn", Connection::ZigzagEarthed),
        ("yn", Connection::StarEarthed),
        ("z", Connection::Isolated),
        ("y", Connection::Isolated),
        ("d", Connection::Delta),
    ];
    SIDES.iter().find_map(|&(hv, high)| {
        let rest = group.strip_prefix(hv)?;
        let &(_, low) = SIDES.iter().find(|(lv, _)| *lv == rest)?;
        Some((high, low))
    })
}

/// The clock number at the end of a vector group, if it has one.
fn clock(vector_group: &str) -> Option<u32> {
    let group = vector_group.trim();
    let letters = group.trim_end_matches(|c: char| c.is_ascii_digit());
    group[letters.len()..].parse().ok()
}

/// Why the vector group of a three-winding transformer cannot be used.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GroupProblem {
    /// It is not three windings of star, earthed star or delta.
    NotAGroup,
    /// It has a zigzag winding, which is not modelled.
    Zigzag,
    /// It has an auto-connected winding (`a`), which is not modelled.
    Auto,
}

/// The vector group of a three-winding transformer as it was read: the
/// connections of the high-, the medium- and the low-voltage winding, and
/// the clock numbers of the last two where the group has them.
pub type Windings3 = ([Connection; 3], [Option<u32>; 2]);

/// The connections of the three windings from a vector group such as
/// `"YNynd"`, `"YNyn0d5"` or `"Dyn5yn5"`: letters for the high-, the
/// medium- and the low-voltage winding, in either case, an `n` for a
/// neutral that is earthed. The medium- and the low-voltage winding may
/// each be followed by its clock number against the high-voltage winding;
/// a 0 after the high-voltage winding, as in `"YN0yn0d5"`, is read over.
///
/// # Errors
///
/// What keeps the group from being used.
pub fn windings3(vector_group: &str) -> Result<Windings3, GroupProblem> {
    let group = vector_group.trim().to_ascii_lowercase();
    // an error for what is recognised and not modelled
    const LETTERS: [(&str, Result<Connection, GroupProblem>); 6] = [
        ("yn", Ok(Connection::StarEarthed)),
        ("y", Ok(Connection::Isolated)),
        ("d", Ok(Connection::Delta)),
        ("zn", Err(GroupProblem::Zigzag)),
        ("z", Err(GroupProblem::Zigzag)),
        ("a", Err(GroupProblem::Auto)),
    ];
    let mut rest = group.as_str();
    let mut sides = [Connection::Isolated; 3];
    let mut clocks = [None; 2];
    let mut problem = None;
    for k in 0..3 {
        let (after, side) = LETTERS
            .iter()
            .find_map(|&(letters, side)| Some((rest.strip_prefix(letters)?, side)))
            .ok_or(GroupProblem::NotAGroup)?;
        match side {
            Ok(side) => sides[k] = side,
            Err(why) => problem = problem.or(Some(why)),
        }
        let letters = after.trim_start_matches(|c: char| c.is_ascii_digit());
        let digits = &after[..after.len() - letters.len()];
        if !digits.is_empty() {
            let hours: u32 = digits.parse().map_err(|_| GroupProblem::NotAGroup)?;
            match k {
                // the high-voltage winding is what the others are turned
                // against: its own number can only be 0
                0 if hours == 0 => {}
                0 => return Err(GroupProblem::NotAGroup),
                _ => clocks[k - 1] = Some(hours),
            }
        }
        rest = letters;
    }
    if !rest.is_empty() {
        return Err(GroupProblem::NotAGroup);
    }
    match problem {
        Some(why) => Err(why),
        None => Ok((sides, clocks)),
    }
}

/// Checks `shift_degree` of a transformer against its vector group: against
/// the clock number if the group has one, and against the connections,
/// since a star against a delta turns by an odd multiple of 30 degrees and
/// two alike by an even one. Two earthed stars pass zero-sequence current,
/// which only 0 and 180 degrees describe.
fn check_shift(
    element: ElementRef,
    group: &str,
    sides: (Connection, Connection),
    shift_degree: f64,
) -> Result<(), CompileError> {
    // a zigzag turns as its partner decides: only the clock number is checked
    let any_zigzag =
        sides.0 == Connection::ZigzagEarthed || group.to_ascii_lowercase().contains('z');
    check_turn(
        element,
        "shift_degree",
        clock(group),
        sides,
        any_zigzag,
        shift_degree,
    )
}

/// Checks the phase shifts of a three-winding transformer against its
/// vector group, each as [`check_shift`] does for the high-voltage winding
/// and one other. The medium- and the low-voltage winding, if both are
/// earthed stars, pass zero-sequence current between them too, which only
/// 0 and 180 degrees between the two describe.
fn check_shifts3(
    element: ElementRef,
    (sides, clocks): Windings3,
    shift_degree: [f64; 2],
) -> Result<(), CompileError> {
    for (k, column) in ["shift_mv_degree", "shift_lv_degree"]
        .into_iter()
        .enumerate()
    {
        check_turn(
            element,
            column,
            clocks[k],
            (sides[0], sides[k + 1]),
            false,
            shift_degree[k],
        )?;
    }
    let hours = ((shift_degree[1] - shift_degree[0]) / 30.0).round() as i64;
    if sides[1] == Connection::StarEarthed
        && sides[2] == Connection::StarEarthed
        && hours.rem_euclid(6) != 0
    {
        return Err(CompileError::BadValue {
            element,
            column: "shift_lv_degree",
            problem: "has to be shift_mv_degree or 180 degrees more between two earthed stars",
        });
    }
    Ok(())
}

/// What [`check_shift`] checks, for the phase shift in `column` between the
/// high-voltage winding and one other.
fn check_turn(
    element: ElementRef,
    column: &'static str,
    clock: Option<u32>,
    (hv, lv): (Connection, Connection),
    any_zigzag: bool,
    shift_degree: f64,
) -> Result<(), CompileError> {
    let bad = |problem: &'static str| {
        Err(CompileError::BadValue {
            element,
            column,
            problem,
        })
    };
    let hours = shift_degree / 30.0;
    if (hours - hours.round()).abs() > 1e-9 {
        return bad("has to be a multiple of 30 degrees for an unbalanced fault");
    }
    let hours = (hours.round() as i64).rem_euclid(12) as u32;
    if clock.is_some_and(|clock| clock % 12 != hours) {
        return bad("contradicts the clock number of vector_group");
    }
    use Connection::{Delta, Isolated, StarEarthed};
    let star = |c: Connection| matches!(c, StarEarthed | Isolated);
    if !any_zigzag {
        let odd = (star(hv) && lv == Delta) || (hv == Delta && star(lv));
        if odd != (hours % 2 == 1) {
            return bad(
                "does not fit vector_group: a star against a delta turns by an odd multiple of 30 degrees, two alike by an even one",
            );
        }
    }
    if hv == StarEarthed && lv == StarEarthed && !hours.is_multiple_of(6) {
        return bad("has to be 0 or 180 degrees between two earthed stars");
    }
    Ok(())
}

/// Compiles `net` into its three sequence networks.
///
/// # Errors
///
/// Whatever [`compile_short_circuit`] reports; zero-sequence data that are
/// missing for an element that takes part, named by element and column;
/// the transformer of a power station unit whose zero-sequence two-port
/// with the factor of the unit is not finite, named by its generator and
/// `power_station_trafo` as in the positive sequence;
/// what [`earthing::earth_paths`] and [`earthing::winding_neutrals`]
/// report; an element that is not modelled in the zero sequence; a loop
/// around which the phase shifts of the transformers do not add up to
/// zero: transformers in parallel whose phase shifts differ, or a line, an
/// impedance element or a switch between buses that the transformers turn
/// against each other.
pub fn compile_sequence(
    net: &Network,
    options: &ShortCircuitOptions,
) -> Result<SequenceNetworks, CompileError> {
    compile_sequence_for(net, options, true)
}

/// As [`compile_sequence`], for faults that drive no zero-sequence current
/// if `zero` is false: the zero-sequence network is then left empty and
/// none of its data are read. A line-to-line fault needs no more.
///
/// # Errors
///
/// Those of [`compile_sequence`], without those about zero-sequence data
/// if `zero` is false.
pub fn compile_sequence_for(
    net: &Network,
    options: &ShortCircuitOptions,
    zero: bool,
) -> Result<SequenceNetworks, CompileError> {
    let positive = compile_short_circuit(net, options)?;
    let fault = options.fault;
    let n = positive.problem.n_bus();
    let sn = net.sn_mva;
    let position = |index: &[i64]| -> HashMap<i64, usize> {
        index.iter().enumerate().map(|(i, &l)| (l, i)).collect()
    };
    let (lines, trafos) = (position(&net.lines.index), position(&net.trafos.index));
    let impedances = position(&net.impedances.index);

    let mut zero_branches: Vec<Branch> = Vec::new();
    let mut zero_branch_of: Vec<Option<usize>> = vec![None; positive.branches.len()];
    let mut earth: Vec<EarthShunt> = Vec::new();
    // what turns the positive sequence between the ends of a branch, and
    // the column that says so
    let mut turns: Vec<Turn> = Vec::new();
    let usable = |y: Complex64| y.re.is_finite() && y.im.is_finite();

    for (k, branch) in positive.branches.iter().enumerate() {
        let element = branch.element;
        // a line, an impedance element, a switch: no turn, and no column
        // that could say one
        let straight = (branch.from, branch.to, 0.0, element, None);
        match element.kind {
            Kind::Line | Kind::Switch | Kind::Impedance if !zero => turns.push(straight),
            Kind::Line => {
                let i = lines[&element.index];
                let t = &net.lines;
                let mut parameters = LineParameters {
                    length_km: t.length_km[i],
                    r_ohm_per_km: finite(t.r0_ohm_per_km[i], element, "r0_ohm_per_km")?,
                    x_ohm_per_km: finite(t.x0_ohm_per_km[i], element, "x0_ohm_per_km")?,
                    c_nf_per_km: finite(t.c0_nf_per_km[i], element, "c0_nf_per_km")?,
                    g_us_per_km: finite(t.g0_us_per_km[i], element, "g0_us_per_km")?,
                };
                for (value, column) in [
                    (parameters.r_ohm_per_km, "r0_ohm_per_km"),
                    (parameters.c_nf_per_km, "c0_nf_per_km"),
                    (parameters.g_us_per_km, "g0_us_per_km"),
                ] {
                    if value < 0.0 {
                        return Err(CompileError::BadValue {
                            element,
                            column,
                            problem: "has to be zero or positive",
                        });
                    }
                }
                if !fault.maximum {
                    // as for the positive sequence, where it was checked
                    parameters.r_ohm_per_km *= 1.0 + 0.004 * (t.endtemp_degree[i] - 20.0);
                }
                let setting = LineSetting {
                    vn_from_kv: positive.vn_kv[branch.from],
                    parallel: t.parallel[i] as f64,
                    sn_mva: sn,
                    f_hz: net.f_hz,
                };
                let (y, z) = models::line(&parameters, &setting);
                let y = y.map(Cx::value);
                if z.value() == Complex64::ZERO || !y.iter().all(|&y| usable(y)) {
                    return Err(CompileError::ZeroImpedance { element });
                }
                turns.push(straight);
                zero_branch_of[k] = Some(zero_branches.len());
                zero_branches.push(Branch {
                    y,
                    x: z.im,
                    ..branch.clone()
                });
            }
            Kind::Trafo => {
                let i = trafos[&element.index];
                let shift = finite(net.trafos.shift_degree[i], element, "shift_degree")?;
                turns.push((
                    branch.from,
                    branch.to,
                    shift.to_radians(),
                    element,
                    Some("shift_degree"),
                ));
                if let Some(group) = net.trafos.vector_group[i].as_deref()
                    && let Some(sides) = windings(group)
                {
                    check_shift(element, group, sides, shift)?;
                }
                if !zero {
                    continue;
                }
                let y = zero_trafo(net, i, element, &positive, branch)?;
                if !y.iter().all(|&y| usable(y)) {
                    // The zero-sequence impedance of the transformer of a
                    // power station unit has the factor of the unit: the
                    // unit is named, as in the positive sequence.
                    return Err(positive
                        .unusable_unit_trafo(i)
                        .unwrap_or(CompileError::ZeroImpedance { element }));
                }
                if y[1] != Complex64::ZERO {
                    zero_branch_of[k] = Some(zero_branches.len());
                    zero_branches.push(Branch {
                        y,
                        shift: shift.to_radians(),
                        ..branch.clone()
                    });
                } else {
                    for (row, y) in [(branch.from, y[0]), (branch.to, y[3])] {
                        if y != Complex64::ZERO {
                            earth.push(EarthShunt { element, row, y });
                        }
                    }
                }
            }
            // an impedance of its own, the same in every sequence
            Kind::Switch => {
                turns.push(straight);
                zero_branch_of[k] = Some(zero_branches.len());
                zero_branches.push(branch.clone());
            }
            // the positive-sequence model with the zero-sequence values:
            // none of them is taken from the positive sequence
            Kind::Impedance => {
                let i = impedances[&element.index];
                let t = &net.impedances;
                let parameters = ImpedanceParameters {
                    rft_pu: finite(t.rft0_pu[i], element, "rft0_pu")?,
                    xft_pu: finite(t.xft0_pu[i], element, "xft0_pu")?,
                    rtf_pu: finite(t.rtf0_pu[i], element, "rtf0_pu")?,
                    xtf_pu: finite(t.xtf0_pu[i], element, "xtf0_pu")?,
                    gf_pu: finite(t.gf0_pu[i], element, "gf0_pu")?,
                    bf_pu: finite(t.bf0_pu[i], element, "bf0_pu")?,
                    gt_pu: finite(t.gt0_pu[i], element, "gt0_pu")?,
                    bt_pu: finite(t.bt0_pu[i], element, "bt0_pu")?,
                    // checked for the positive sequence
                    sn_mva: t.sn_mva[i],
                };
                let (y, z) = models::impedance(&parameters, sn);
                let y = y.map(Cx::value);
                if !y.iter().all(|&y| usable(y)) {
                    return Err(CompileError::ZeroImpedance { element });
                }
                turns.push(straight);
                zero_branch_of[k] = Some(zero_branches.len());
                zero_branches.push(Branch {
                    y,
                    x: z.im,
                    ..branch.clone()
                });
            }
            // by transformer, below
            Kind::Trafo3w => {}
            // the branch of an extended ward ends at a source of its own
            _ => {}
        }
    }

    // Three-winding transformers: the phase shifts of their windings, and
    // in the zero sequence every winding by its connection.
    let neutrals_of_windings = if zero {
        earthing::winding_neutrals(net)?
    } else {
        Vec::new()
    };
    let mut neutrals: Vec<EarthedNeutral> = Vec::new();
    for (i, parts) in positive.trafo3w_parts.iter().enumerate() {
        let Some(parts) = *parts else { continue };
        let t = &net.trafo3ws;
        let element = ElementRef::new(Kind::Trafo3w, t.index[i]);
        let shifts = [
            finite(t.shift_mv_degree[i], element, "shift_mv_degree")?,
            finite(t.shift_lv_degree[i], element, "shift_lv_degree")?,
        ];
        // the star point has the angle of the high-voltage side
        let of_part = [
            (0.0, "shift_mv_degree"),
            (shifts[0], "shift_mv_degree"),
            (shifts[1], "shift_lv_degree"),
        ];
        for (part, (angle, column)) in parts.iter().zip(of_part) {
            if let Some(part) = *part {
                let branch = &positive.branches[part];
                turns.push((
                    branch.from,
                    branch.to,
                    angle.to_radians(),
                    element,
                    Some(column),
                ));
            }
        }
        let group = t.vector_group[i].as_deref().map(windings3);
        if let Some(Ok(read)) = group {
            check_shifts3(element, read, shifts)?;
        }
        if !zero {
            continue;
        }
        let windings = match group {
            Some(Ok((windings, _))) => windings,
            None => {
                return Err(CompileError::MissingValue {
                    element,
                    column: "vector_group",
                });
            }
            Some(Err(GroupProblem::NotAGroup)) => {
                return Err(CompileError::BadValue {
                    element,
                    column: "vector_group",
                    problem: "is not a vector group of three windings: letters for the high-, the medium- and the low-voltage winding, such as \"YNynd\" or \"YNyn0d5\"",
                });
            }
            Some(Err(GroupProblem::Zigzag)) => {
                return Err(CompileError::Unsupported {
                    element,
                    what: "a zigzag winding of a three-winding transformer in the zero-sequence network",
                });
            }
            Some(Err(GroupProblem::Auto)) => {
                return Err(CompileError::Unsupported {
                    element,
                    what: "an auto-connected winding (a) of a three-winding transformer in the zero-sequence network",
                });
            }
        };
        let added = zero_trafo3w(
            net,
            i,
            element,
            &positive,
            parts,
            windings,
            &neutrals_of_windings,
        )?;
        for (k, y) in added.branches {
            let part = parts[k].expect("a winding with a branch has its part");
            zero_branch_of[part] = Some(zero_branches.len());
            zero_branches.push(Branch {
                y,
                x: y[3].inv().im,
                shift: of_part[k].0.to_radians(),
                ..positive.branches[part].clone()
            });
        }
        for (row, y) in added.to_earth {
            earth.push(EarthShunt { element, row, y });
        }
        for (row_of_table, k, zn_ohm) in added.neutrals {
            neutrals.push(EarthedNeutral {
                element: row_of_table,
                branch: parts[k].and_then(|part| zero_branch_of[part]),
                bus_at_to: k != 0,
                zn_ohm,
            });
        }
    }

    // Feeders: X0 = x0x X1, R0 = r0x0 X0; an infinite x0x is a feeder whose
    // neutral is isolated.
    for (i, feeder) in positive.feeders.iter().enumerate() {
        if !zero {
            break;
        }
        let Some((row, z1)) = *feeder else { continue };
        let t = &net.ext_grids;
        let element = ElementRef::new(Kind::ExtGrid, t.index[i]);
        let (x0x, r0x0, columns) = if fault.maximum {
            (t.x0x_max[i], t.r0x0_max[i], ["x0x_max", "r0x0_max"])
        } else {
            (t.x0x_min[i], t.r0x0_min[i], ["x0x_min", "r0x0_min"])
        };
        if x0x == f64::INFINITY {
            continue;
        }
        for (value, column) in [(x0x, columns[0]), (r0x0, columns[1])] {
            if value.is_nan() {
                return Err(CompileError::MissingValue { element, column });
            }
            if !(value.is_finite() && value >= 0.0) {
                return Err(CompileError::BadValue {
                    element,
                    column,
                    problem: "has to be zero or positive; an infinite x0x stands for an isolated neutral",
                });
            }
        }
        let x0 = x0x * z1.im;
        let y = Complex64::new(r0x0 * x0, x0).inv();
        if !usable(y) {
            return Err(CompileError::ZeroImpedance { element });
        }
        earth.push(EarthShunt { element, row, y });
    }

    // Earthing transformers and the neutrals of generators. The correction
    // factor of a generator applies to its own impedance, not to what lies
    // between its neutral and earth.
    let gens = position(&net.gens.index);
    let paths = if zero {
        earthing::earth_paths(net)?
    } else {
        Vec::new()
    };
    for path in paths {
        let (row, z_ohm) = match path.generator {
            Some(generator) => match positive.generators[gens[&generator.index]] {
                Some((row, k_g)) => (row, path.z0_ohm * k_g + path.zn_ohm * 3.0),
                None => continue,
            },
            None => match positive.provenance.row_of_bus(path.bus) {
                Some(row) => (row, path.z_ohm()),
                None => continue,
            },
        };
        let vn = positive.vn_kv[row];
        let y = (z_ohm * sn / (vn * vn)).inv();
        if !usable(y) {
            return Err(CompileError::ZeroImpedance {
                element: path.element,
            });
        }
        earth.push(EarthShunt {
            element: path.element,
            row,
            y,
        });
    }

    // Which rows zero-sequence current can return from, part by part.
    let mut part: Vec<usize> = (0..n).collect();
    fn find(part: &mut [usize], mut x: usize) -> usize {
        while part[x] != x {
            part[x] = part[part[x]];
            x = part[x];
        }
        x
    }
    for branch in &zero_branches {
        let (a, b) = (find(&mut part, branch.from), find(&mut part, branch.to));
        part[a.max(b)] = a.min(b);
    }
    let mut path_of_part = vec![ZeroPath::Open; n];
    for branch in &zero_branches {
        let root = find(&mut part, branch.from);
        match branch.element.kind {
            Kind::Trafo => path_of_part[root] = ZeroPath::Earthed,
            // a winding of a three-winding transformer joins its bus to
            // the star point, and nothing to earth
            Kind::Trafo3w => {}
            _ => {
                if path_of_part[root] == ZeroPath::Open
                    && (branch.y[0] + branch.y[1] != Complex64::ZERO
                        || branch.y[3] + branch.y[2] != Complex64::ZERO)
                {
                    path_of_part[root] = ZeroPath::Capacitive;
                }
            }
        }
    }
    for shunt in &earth {
        let root = find(&mut part, shunt.row);
        path_of_part[root] = ZeroPath::Earthed;
    }
    let zero_path: Vec<ZeroPath> = (0..n)
        .map(|row| path_of_part[find(&mut part, row)])
        .collect();
    let mut zero_row = vec![None; n];
    let mut m = 0;
    for row in 0..n {
        if zero_path[row] != ZeroPath::Open {
            zero_row[row] = Some(m);
            m += 1;
        }
    }
    let mut triplets = Vec::with_capacity(4 * zero_branches.len() + earth.len() + m);
    for row in 0..m {
        triplets.push((row, row, Complex64::ZERO));
    }
    for branch in &zero_branches {
        if let (Some(f), Some(t)) = (zero_row[branch.from], zero_row[branch.to]) {
            triplets.extend([
                (f, f, branch.y[0]),
                (f, t, branch.y[1]),
                (t, f, branch.y[2]),
                (t, t, branch.y[3]),
            ]);
        }
    }
    for shunt in &earth {
        let row = zero_row[shunt.row].expect("a row with a connection to earth has a path");
        triplets.push((row, row, shunt.y));
    }

    // The angles of the vector groups, from the first row of every part:
    // around every loop they add up to zero, so the way does not matter.
    check_loops(&turns, n)?;
    let mut next: Vec<Vec<(usize, f64)>> = vec![Vec::new(); n];
    for &(from, to, angle, ..) in &turns {
        next[from].push((to, -angle));
        next[to].push((from, angle));
    }
    let mut shift: Vec<Option<f64>> = vec![None; n];
    for start in 0..n {
        if shift[start].is_some() {
            continue;
        }
        shift[start] = Some(0.0);
        let mut stack = vec![start];
        while let Some(row) = stack.pop() {
            let here = shift[row].expect("a row on the stack has its angle");
            for &(other, angle) in &next[row] {
                if shift[other].is_none() {
                    shift[other] = Some(wrap(here + angle));
                    stack.push(other);
                }
            }
        }
    }

    Ok(SequenceNetworks {
        y2: positive.problem.ybus.clone(),
        y0: CscMatrix::from_triplets(m, m, &triplets),
        zero_row,
        zero_path,
        shift: shift
            .into_iter()
            .map(|angle| angle.unwrap_or(0.0))
            .collect(),
        zero_branches,
        zero_branch_of,
        earth,
        neutrals,
        positive,
    })
}

/// From row, to row, the angle in radians by which the positive sequence
/// turns from the one to the other, and the element and the column that
/// say so; no column for a branch that turns nothing.
type Turn = (usize, usize, f64, ElementRef, Option<&'static str>);

/// An angle in radians between minus and plus half a turn.
fn wrap(angle: f64) -> f64 {
    let turn = 2.0 * std::f64::consts::PI;
    angle - turn * (angle / turn).round()
}

/// Checks that the phase shifts add up to zero around every loop of a
/// network with `rows` rows: otherwise the positive sequence at one bus has
/// no one angle against that at another, and no unbalanced fault can be
/// calculated.
///
/// The transformers come first. One that closes a loop of transformers
/// alone is named with the column of its phase shift; any transformer of
/// that loop may be the one whose data are wrong. A line, an impedance
/// element or a switch has no such column, and joins buses that the
/// transformers have given their angles already: one that closes a loop is
/// named as what closes it, with the angle that is left over.
fn check_loops(turns: &[Turn], rows: usize) -> Result<(), CompileError> {
    // For every row a row that its angle is known against, and the angle;
    // a row that is known against itself stands for all that lead to it.
    let mut known: Vec<(usize, f64)> = (0..rows).map(|row| (row, 0.0)).collect();
    fn found(known: &mut [(usize, f64)], row: usize) -> (usize, f64) {
        let mut path = Vec::new();
        let mut at = row;
        while known[at].0 != at {
            path.push(at);
            at = known[at].0;
        }
        let mut angle = 0.0;
        for &row in path.iter().rev() {
            angle = wrap(angle + known[row].1);
            known[row] = (at, angle);
        }
        (at, angle)
    }
    for transformers in [true, false] {
        for &(from, to, angle, element, column) in turns {
            if column.is_some() != transformers {
                continue;
            }
            let (a, at_from) = found(&mut known, from);
            let (b, at_to) = found(&mut known, to);
            // the angle at the to-side is that at the from-side less the turn
            if a != b {
                known[b] = (a, wrap(at_from - angle - at_to));
                continue;
            }
            let left_over = wrap(at_to - at_from + angle).abs();
            if left_over > 1e-9 {
                return Err(match column {
                    Some(column) => CompileError::BadValue {
                        element,
                        column,
                        problem: "does not agree with the phase shifts of the transformers it runs in parallel with",
                    },
                    None => CompileError::PhaseLoop {
                        element,
                        // to a millionth of a degree: what is left of it is rounding
                        degrees: (left_over.to_degrees() * 1e6).round() / 1e6,
                    },
                });
            }
        }
    }
    Ok(())
}

/// What a three-winding transformer adds to the zero-sequence network.
/// Every admittance is finite.
struct Trafo3wZero {
    /// The branches of its earthed star windings: the winding (0 for high,
    /// 1 for medium, 2 for low voltage) and the two-port.
    branches: Vec<(usize, [Complex64; 4])>,
    /// What its delta windings join to earth: the row of the star point and
    /// the admittance.
    to_earth: Vec<(usize, Complex64)>,
    /// The rows of `net.earthing` that earth a neutral of it: the row, the
    /// winding, and the impedance in ohm.
    neutrals: Vec<(ElementRef, usize, Complex64)>,
}

/// The zero-sequence branches of the three-winding transformer at table
/// position `i`, whose windings are connected as `windings` says and whose
/// parts in the positive sequence are `parts`.
fn zero_trafo3w(
    net: &Network,
    i: usize,
    element: ElementRef,
    positive: &ShortCircuit,
    parts: [Option<usize>; 3],
    mut windings: [Connection; 3],
    neutrals: &[earthing::WindingNeutral],
) -> Result<Trafo3wZero, CompileError> {
    let t = &net.trafo3ws;
    let mut added = Trafo3wZero {
        branches: Vec::new(),
        to_earth: Vec::new(),
        neutrals: Vec::new(),
    };
    // What `net.earthing` says about the neutrals: an impedance, or a
    // disconnector that is open.
    let mut zn = [Complex64::ZERO; 3];
    let mut earthed_by = [None; 3];
    for neutral in neutrals.iter().filter(|n| n.trafo3w == element) {
        let k = neutral.winding;
        if windings[k] != Connection::StarEarthed {
            return Err(CompileError::BadValue {
                element: neutral.element,
                column: "side",
                problem: "names a winding that the vector group of its transformer does not earth: only an earthed star (YN) has a neutral to put an impedance or a disconnector in",
            });
        }
        match neutral.zn_ohm {
            Some(z) => (zn[k], earthed_by[k]) = (z, Some(neutral.element)),
            None => windings[k] = Connection::Isolated,
        }
    }
    // A winding whose bus is not part of the network carries nothing out
    // of its terminals; a delta closes in itself all the same.
    for k in 0..3 {
        if parts[k].is_none() && windings[k] == Connection::StarEarthed {
            windings[k] = Connection::Isolated;
        }
    }
    for k in 0..3 {
        if let (Some(row_of_table), Some(_)) = (earthed_by[k], parts[k]) {
            added.neutrals.push((row_of_table, k, zn[k]));
        }
    }
    // Zero-sequence current flows only from an earthed star to another one
    // or to a delta. Without that the transformer is open, and none of its
    // zero-sequence data are needed.
    let stars = windings
        .iter()
        .filter(|&&w| w == Connection::StarEarthed)
        .count();
    let deltas = windings.iter().filter(|&&w| w == Connection::Delta).count();
    if stars == 0 || stars + deltas < 2 {
        return Ok(added);
    }
    const VK0: [&str; 3] = ["vk0_hv_percent", "vk0_mv_percent", "vk0_lv_percent"];
    const VKR0: [&str; 3] = ["vkr0_hv_percent", "vkr0_mv_percent", "vkr0_lv_percent"];
    const VKR: [&str; 3] = ["vkr_hv_percent", "vkr_mv_percent", "vkr_lv_percent"];
    let vk0 = [
        t.vk0_hv_percent[i],
        t.vk0_mv_percent[i],
        t.vk0_lv_percent[i],
    ];
    let vkr0 = [
        t.vkr0_hv_percent[i],
        t.vkr0_mv_percent[i],
        t.vkr0_lv_percent[i],
    ];
    let vk = [t.vk_hv_percent[i], t.vk_mv_percent[i], t.vk_lv_percent[i]];
    let vkr = [
        t.vkr_hv_percent[i],
        t.vkr_mv_percent[i],
        t.vkr_lv_percent[i],
    ];
    let mut corrected = ([0.0; 3], [0.0; 3]);
    for k in 0..3 {
        if vk0[k].is_nan() {
            return Err(CompileError::MissingValue {
                element,
                column: VK0[k],
            });
        }
        if !(vk0[k].is_finite() && vk0[k] > 0.0) {
            return Err(CompileError::BadValue {
                element,
                column: VK0[k],
                problem: "has to be positive",
            });
        }
        let resistive = finite(vkr0[k], element, VKR0[k])?;
        if !(0.0..=vk0[k]).contains(&resistive) {
            return Err(CompileError::BadValue {
                element,
                column: VKR0[k],
                problem: "has to lie between zero and the zero-sequence short-circuit voltage of its pair of windings",
            });
        }
        // K_T of the rated positive-sequence values of the pair, with the
        // voltage factor of high voltage, as in the positive sequence
        if vkr[k].abs() > vk[k].abs() {
            return Err(CompileError::BadValue {
                element,
                column: VKR[k],
                problem: "exceeds the short-circuit voltage of its side: the resistive part of an impedance cannot exceed the impedance",
            });
        }
        let factor = positive
            .options
            .fault
            .transformer_correction(vk[k], vkr[k], f64::INFINITY);
        corrected.0[k] = vk0[k] * factor;
        corrected.1[k] = resistive * factor;
    }
    let buses: HashMap<i64, usize> = net
        .buses
        .index
        .iter()
        .enumerate()
        .map(|(position, &label)| (label, position))
        .collect();
    let vn_bus_kv = [t.hv_bus[i], t.mv_bus[i], t.lv_bus[i]].map(|bus| net.buses.vn_kv[buses[&bus]]);
    let parameters = ZeroTrafo3wParameters {
        sn_mva: [t.sn_hv_mva[i], t.sn_mv_mva[i], t.sn_lv_mva[i]],
        vn_kv: [t.vn_hv_kv[i], t.vn_mv_kv[i], t.vn_lv_kv[i]],
        vk0_percent: corrected.0,
        vkr0_percent: corrected.1,
        rn_ohm: zn.map(|z| z.re),
        xn_ohm: zn.map(|z| z.im),
    };
    let setting = ZeroTrafo3wSetting {
        vn_bus_kv,
        sn_mva: net.sn_mva,
        windings,
        shift_degree: [t.shift_mv_degree[i], t.shift_lv_degree[i]],
    };
    let two_ports = models::zero_trafo3w(&parameters, &setting);
    // the star point: the to-side of the first part, the from-side of the others
    let star = parts
        .iter()
        .enumerate()
        .find_map(|(k, part)| {
            let branch = &positive.branches[(*part)?];
            Some(if k == 0 { branch.to } else { branch.from })
        })
        .expect("an earthed star that counts has its part");
    // The star of three pairs can have a leg of exactly no impedance. The
    // positive sequence refuses its own such star as a branch without
    // series impedance; here the data at fault are the zero-sequence ones.
    const NO_LEG: [&str; 3] = [
        "and the other zero-sequence short-circuit voltages of the transformer (vk0_.._percent, vkr0_.._percent) give the zero-sequence branch of the high-voltage winding no impedance at all",
        "and the other zero-sequence short-circuit voltages of the transformer (vk0_.._percent, vkr0_.._percent) give the zero-sequence branch of the medium-voltage winding no impedance at all",
        "and the other zero-sequence short-circuit voltages of the transformer (vk0_.._percent, vkr0_.._percent) give the zero-sequence branch of the low-voltage winding no impedance at all",
    ];
    for k in 0..3 {
        let earthed_star = match (windings[k], parts[k]) {
            (Connection::StarEarthed, Some(_)) => true,
            (Connection::Delta, _) => false,
            _ => continue,
        };
        let y = two_ports[k].map(Cx::value);
        if !y.iter().all(|y| y.re.is_finite() && y.im.is_finite()) {
            return Err(CompileError::BadValue {
                element,
                column: VK0[k],
                problem: NO_LEG[k],
            });
        }
        if earthed_star {
            added.branches.push((k, y));
        } else {
            added
                .to_earth
                .push((star, if k == 0 { y[3] } else { y[0] }));
        }
    }
    Ok(added)
}

/// The zero-sequence two-port of the transformer at table position `i`.
fn zero_trafo(
    net: &Network,
    i: usize,
    element: ElementRef,
    positive: &ShortCircuit,
    branch: &Branch,
) -> Result<[Complex64; 4], CompileError> {
    let t = &net.trafos;
    let Some(group) = t.vector_group[i].as_deref() else {
        return Err(CompileError::MissingValue {
            element,
            column: "vector_group",
        });
    };
    let Some((hv, lv)) = windings(group) else {
        return Err(CompileError::BadValue {
            element,
            column: "vector_group",
            problem: "is not a vector group: letters for the high- and the low-voltage side, such as \"Dyn\" or \"YNd\"",
        });
    };
    if lv == Connection::ZigzagEarthed {
        return Err(CompileError::Unsupported {
            element,
            what: "an earthed zigzag at the low-voltage side in the zero-sequence network",
        });
    }
    use Connection::{Delta, Isolated, StarEarthed, ZigzagEarthed};
    let (with_magnetising, with_share) = match (hv, lv) {
        (StarEarthed, Delta) | (Delta, StarEarthed) => (false, false),
        (StarEarthed, Isolated) | (Isolated, StarEarthed) => (true, false),
        (StarEarthed, StarEarthed) => (true, true),
        (ZigzagEarthed, StarEarthed) => (true, true),
        (ZigzagEarthed, _) => (false, true),
        // no zero-sequence current on either side: no data needed
        _ => return Ok([Complex64::ZERO; 4]),
    };
    let positive_value = |value: f64, column: &'static str| {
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
    };
    let not_negative = |value: f64, column: &'static str| {
        // not given: none
        if value.is_nan() {
            Ok(0.0)
        } else if value.is_finite() && value >= 0.0 {
            Ok(value)
        } else {
            Err(CompileError::BadValue {
                element,
                column,
                problem: "has to be zero or positive",
            })
        }
    };
    let vk0 = positive_value(t.vk0_percent[i], "vk0_percent")?;
    let vkr0 = finite(t.vkr0_percent[i], element, "vkr0_percent")?;
    if !(0.0..=vk0).contains(&vkr0) {
        return Err(CompileError::BadValue {
            element,
            column: "vkr0_percent",
            problem: "has to lie between zero and vk0_percent",
        });
    }
    let (vm0, mag0_rx) = if with_magnetising {
        let mag0 = positive_value(t.mag0_percent[i], "mag0_percent")?;
        let rx = finite(t.mag0_rx[i], element, "mag0_rx")?;
        if rx < 0.0 {
            return Err(CompileError::BadValue {
                element,
                column: "mag0_rx",
                problem: "has to be zero or positive",
            });
        }
        (vk0 * mag0 / 100.0, rx)
    } else {
        (0.0, 0.0)
    };
    let share = if with_share {
        let share = finite(t.si0_hv_partial[i], element, "si0_hv_partial")?;
        if !(0.0..=1.0).contains(&share) {
            return Err(CompileError::BadValue {
                element,
                column: "si0_hv_partial",
                problem: "has to be a share between 0 and 1",
            });
        }
        share
    } else {
        0.0
    };
    let (vn_hv_bus, vn_lv_bus) = (positive.vn_kv[branch.from], positive.vn_kv[branch.to]);
    // K_T of the rated positive-sequence values, as for the other
    // sequences; for the transformer of a power station unit the factor of
    // its unit in this network. What lies between a neutral and earth has
    // neither.
    let factor = match positive.unit_trafo_factor[i] {
        Some(factor) => factor,
        None => positive.options.fault.transformer_correction(
            t.vk_percent[i],
            t.vkr_percent[i],
            vn_lv_bus,
        ),
    };
    let parameters = ZeroTrafoParameters {
        sn_mva: t.sn_mva[i],
        vn_hv_kv: t.vn_hv_kv[i],
        vn_lv_kv: t.vn_lv_kv[i],
        vk0_percent: vk0 * factor,
        vkr0_percent: vkr0 * factor,
        vm0_percent: vm0,
        mag0_rx,
        si0_hv_partial: share,
        rn_ohm: not_negative(t.rn_ohm[i], "rn_ohm")?,
        xn_ohm: if t.xn_ohm[i].is_nan() {
            0.0
        } else {
            t.xn_ohm[i]
        },
    };
    let setting = ZeroTrafoSetting {
        vn_hv_bus_kv: vn_hv_bus,
        vn_lv_bus_kv: vn_lv_bus,
        parallel: t.parallel[i] as f64,
        sn_mva: net.sn_mva,
        hv,
        lv,
        shift_degree: t.shift_degree[i],
    };
    Ok(models::zero_trafo(&parameters, &setting).map(Cx::value))
}

#[cfg(test)]
mod tests {
    use super::*;
    use perunit_model::{Bus, Earthing, ExtGrid, Gen, Impedance, Line, Table, Trafo, Trafo3w};
    use std::f64::consts::PI;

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

    /// An entry of a matrix, if the pattern has it.
    fn entry(m: &CscMatrix<Complex64>, row: usize, col: usize) -> Option<Complex64> {
        m.position(row, col).map(|at| m.values()[at])
    }

    fn close(a: Complex64, b: Complex64) -> bool {
        (a - b).norm() <= 1e-12 * a.norm().max(b.norm()).max(1.0)
    }

    /// A 110 kV feeder at bus 0, a 110/20 kV transformer of 25 MVA in Dyn
    /// with 5 ohm at its neutral to bus 1, and 10 km of cable to bus 2.
    /// 100 MVA base, 50 Hz.
    fn feeder() -> Network {
        Network {
            sn_mva: 100.0,
            buses: filled(Bus {
                index: vec![0, 1, 2],
                vn_kv: vec![110.0, 20.0, 20.0],
                ..Bus::default()
            }),
            ext_grids: filled(ExtGrid {
                index: vec![0],
                bus: vec![0],
                vm_pu: vec![1.0],
                s_sc_max_mva: vec![5000.0],
                rx_max: vec![0.1],
                s_sc_min_mva: vec![3000.0],
                rx_min: vec![0.15],
                x0x_max: vec![2.0],
                r0x0_max: vec![0.2],
                x0x_min: vec![3.0],
                r0x0_min: vec![0.3],
                ..ExtGrid::default()
            }),
            trafos: filled(Trafo {
                index: vec![0],
                hv_bus: vec![0],
                lv_bus: vec![1],
                sn_mva: vec![25.0],
                vn_hv_kv: vec![110.0],
                vn_lv_kv: vec![20.0],
                vk_percent: vec![12.0],
                vkr_percent: vec![0.5],
                pfe_kw: vec![0.0],
                i0_percent: vec![0.0],
                shift_degree: vec![150.0],
                vector_group: vec![Some("Dyn".into())],
                vk0_percent: vec![10.0],
                vkr0_percent: vec![0.4],
                rn_ohm: vec![5.0],
                ..Trafo::default()
            }),
            lines: filled(Line {
                index: vec![7],
                from_bus: vec![1],
                to_bus: vec![2],
                length_km: vec![10.0],
                r_ohm_per_km: vec![0.1],
                x_ohm_per_km: vec![0.4],
                c_nf_per_km: vec![300.0],
                endtemp_degree: vec![80.0],
                r0_ohm_per_km: vec![0.4],
                x0_ohm_per_km: vec![1.6],
                c0_nf_per_km: vec![150.0],
                ..Line::default()
            }),
            ..Network::default()
        }
    }

    fn compiled(net: &Network) -> SequenceNetworks {
        compile_sequence(net, &ShortCircuitOptions::default()).unwrap()
    }

    /// `K_T` of the transformer of [`feeder`] for the highest currents.
    fn k_t() -> f64 {
        0.95 * 1.1 / (1.0 + 0.6 * (0.12_f64 * 0.12 - 0.005 * 0.005).sqrt())
    }

    #[test]
    fn vector_groups_are_read_by_side() {
        use Connection::{Delta, Isolated, StarEarthed, ZigzagEarthed};
        assert_eq!(windings("Dyn"), Some((Delta, StarEarthed)));
        assert_eq!(windings("YNd5"), Some((StarEarthed, Delta)));
        assert_eq!(windings("Yyn"), Some((Isolated, StarEarthed)));
        assert_eq!(windings("YNy"), Some((StarEarthed, Isolated)));
        assert_eq!(windings("ynyn"), Some((StarEarthed, StarEarthed)));
        assert_eq!(windings("ZNd11"), Some((ZigzagEarthed, Delta)));
        assert_eq!(windings("Dzn"), Some((Delta, ZigzagEarthed)));
        assert_eq!(windings("Zd"), Some((Isolated, Delta)));
        assert_eq!(windings("Dd0"), Some((Delta, Delta)));
        assert_eq!(windings("Dn"), None);
        assert_eq!(windings(""), None);
        assert_eq!(windings("YNdd"), None);
    }

    #[test]
    fn positive_and_negative_sequence_are_the_three_phase_network() {
        let net = feeder();
        let options = ShortCircuitOptions::default();
        let three_phase = compile_short_circuit(&net, &options).unwrap();
        let seq = compile_sequence(&net, &options).unwrap();
        assert_eq!(seq.positive.problem, three_phase.problem);
        assert_eq!(seq.y2, three_phase.problem.ybus);
    }

    #[test]
    fn the_zero_sequence_of_a_feeder_by_hand() {
        let seq = compiled(&feeder());
        assert_eq!(seq.zero_row, [Some(0), Some(1), Some(2)]);
        assert_eq!(seq.zero_path, [ZeroPath::Earthed; 3]);

        // Feeder: Z1 = c Sb / S"k = 1.1 * 100 / 5000 at R/X = 0.1; X0 = 2 X1, R0 = 0.2 X0.
        let x1 = 0.022 / 1.01_f64.sqrt();
        let y_feeder = Complex64::new(0.2 * 2.0 * x1, 2.0 * x1).inv();
        // Transformer, from its low-voltage side: K_T Z0 on 100 MVA plus
        // three times 5 ohm on 20 kV (4 ohm base).
        let z0 = Complex64::new(0.004, (0.1_f64 * 0.1 - 0.004 * 0.004).sqrt()) * 4.0 * k_t();
        let y_trafo = (z0 + Complex64::new(3.0 * 5.0 / 4.0, 0.0)).inv();
        // Line: (0.4 + 1.6j) ohm/km over 10 km on 4 ohm; 150 nF/km.
        let ys = Complex64::new(1.0, 4.0).inv();
        let half = Complex64::new(0.0, 2.0 * PI * 50.0 * 150e-9 * 10.0 * 4.0 / 2.0);

        assert_eq!(seq.earth.len(), 2);
        let at = |kind: Kind| seq.earth.iter().find(|s| s.element.kind == kind).unwrap();
        assert!(at(Kind::Trafo).row == 1 && close(at(Kind::Trafo).y, y_trafo));
        assert!(at(Kind::ExtGrid).row == 0 && close(at(Kind::ExtGrid).y, y_feeder));
        // the delta keeps the two sides apart
        assert_eq!(seq.zero_branches.len(), 1);
        let dense = |r: usize, c: usize| entry(&seq.y0, r, c).unwrap_or(Complex64::ZERO);
        assert!(close(dense(0, 0), y_feeder));
        assert_eq!(
            (dense(0, 1), dense(1, 0)),
            (Complex64::ZERO, Complex64::ZERO)
        );
        assert!(close(dense(1, 1), y_trafo + ys + half));
        assert!(close(dense(1, 2), -ys) && close(dense(2, 1), -ys));
        assert!(close(dense(2, 2), ys + half));
    }

    #[test]
    fn the_lowest_currents_take_the_other_columns_and_the_hot_conductor() {
        let net = feeder();
        let mut options = ShortCircuitOptions::default();
        options.fault.maximum = false;
        let seq = compile_sequence(&net, &options).unwrap();
        // c = 1.0, S"k = 3000 MVA, R/X = 0.15; X0 = 3 X1, R0 = 0.3 X0
        let x1 = 100.0 / 3000.0 / (1.0_f64 + 0.15 * 0.15).sqrt();
        let y_feeder = Complex64::new(0.3 * 3.0 * x1, 3.0 * x1).inv();
        assert!(close(
            seq.earth.iter().find(|s| s.row == 0).unwrap().y,
            y_feeder
        ));
        // R0 at 80 degrees: times 1 + 0.004 * 60; no K_T by default
        let ys = Complex64::new(1.0 * 1.24, 4.0).inv();
        assert!(close(entry(&seq.y0, 1, 2).unwrap(), -ys));
        let z0 = Complex64::new(0.004, (0.1_f64 * 0.1 - 0.004 * 0.004).sqrt()) * 4.0;
        let y_trafo = (z0 + Complex64::new(3.75, 0.0)).inv();
        assert!(close(
            seq.earth.iter().find(|s| s.row == 1).unwrap().y,
            y_trafo
        ));
    }

    #[test]
    fn a_part_without_an_earthed_neutral_is_capacitive_or_open() {
        // YNd: the 110 kV side is earthed, the 20 kV side is not.
        let mut net = feeder();
        net.trafos.vector_group = vec![Some("YNd".into())];
        let seq = compiled(&net);
        assert_eq!(
            seq.zero_path,
            [
                ZeroPath::Earthed,
                ZeroPath::Capacitive,
                ZeroPath::Capacitive
            ]
        );
        assert_eq!(seq.zero_row, [Some(0), Some(1), Some(2)]);
        // the transformer is at the 110 kV bus now, 5 ohm on 121 ohm
        let z0 = Complex64::new(0.004, (0.1_f64 * 0.1 - 0.004 * 0.004).sqrt()) * 4.0 * k_t();
        let y_trafo = (z0 + Complex64::new(15.0 / 121.0, 0.0)).inv();
        assert!(close(
            seq.earth
                .iter()
                .find(|s| s.element.kind == Kind::Trafo)
                .unwrap()
                .y,
            y_trafo
        ));
        // what an earth fault at 20 kV sees is the capacitance of the cable:
        // 150 nF/km over 10 km, Ic = sqrt(3) w C0 Un = 16.3 A
        let half = Complex64::new(0.0, 2.0 * PI * 50.0 * 150e-9 * 10.0 * 4.0 / 2.0);
        let ys = Complex64::new(1.0, 4.0).inv();
        assert!(close(entry(&seq.y0, 1, 1).unwrap(), ys + half));

        // without a capacitance the 20 kV side has no rows at all
        net.lines.c0_nf_per_km = vec![0.0];
        let seq = compiled(&net);
        assert_eq!(
            seq.zero_path,
            [ZeroPath::Earthed, ZeroPath::Open, ZeroPath::Open]
        );
        assert_eq!(seq.zero_row, [Some(0), None, None]);
        assert_eq!((seq.y0.nrows(), seq.y0.ncols()), (1, 1));

        // an isolated feeder too: nothing is left
        net.ext_grids.x0x_max = vec![f64::INFINITY];
        net.trafos.vector_group = vec![Some("Yd".into())];
        let seq = compiled(&net);
        assert_eq!(seq.zero_path, [ZeroPath::Open; 3]);
        assert_eq!(seq.y0.nrows(), 0);
    }

    #[test]
    fn an_earthing_transformer_earths_its_part_while_its_disconnector_is_closed() {
        let mut net = feeder();
        net.trafos.vector_group = vec![Some("YNd".into())];
        net.earthings = filled(Earthing {
            index: vec![3],
            element_type: vec![Some("bus".into())],
            element: vec![2],
            r0_ohm: vec![0.5],
            x0_ohm: vec![6.0],
            rn_ohm: vec![50.5],
            ..Earthing::default()
        });
        let seq = compiled(&net);
        assert_eq!(seq.zero_path, [ZeroPath::Earthed; 3]);
        let shunt = seq
            .earth
            .iter()
            .find(|s| s.element.kind == Kind::Earthing)
            .unwrap();
        // (0.5 + 3 * 50.5 + 6j) ohm on 4 ohm
        assert!(shunt.row == 2 && close(shunt.y, (Complex64::new(152.0, 6.0) / 4.0).inv()));

        net.earthings.closed = vec![false];
        let seq = compiled(&net);
        assert_eq!(seq.zero_path[1..], [ZeroPath::Capacitive; 2]);
        assert!(seq.earth.iter().all(|s| s.element.kind != Kind::Earthing));
    }

    #[test]
    fn a_generator_is_earthed_by_its_row_with_its_correction_factor() {
        let mut net = feeder();
        net.trafos.vector_group = vec![Some("YNd".into())];
        net.gens = filled(Gen {
            index: vec![4],
            bus: vec![2],
            p_mw: vec![5.0],
            vm_pu: vec![1.0],
            vn_kv: vec![21.0],
            sn_mva: vec![10.0],
            xdss_pu: vec![0.2],
            rdss_ohm: vec![0.1],
            cos_phi: vec![0.8],
            ..Gen::default()
        });
        // without a row its neutral is isolated
        assert_eq!(compiled(&net).zero_path[2], ZeroPath::Capacitive);
        net.earthings = filled(Earthing {
            index: vec![0],
            element_type: vec![Some("gen".into())],
            element: vec![4],
            x0_ohm: vec![2.0],
            rn_ohm: vec![15.0],
            ..Earthing::default()
        });
        let seq = compiled(&net);
        assert_eq!(seq.zero_path[2], ZeroPath::Earthed);
        // K_G = Un / UrG * c_max / (1 + x"d sin(phi))
        let k_g = 20.0 / 21.0 * 1.1 / (1.0 + 0.2 * 0.6);
        let z = Complex64::new(45.0, 2.0 * k_g) / 4.0;
        let shunt = seq
            .earth
            .iter()
            .find(|s| s.element.kind == Kind::Earthing)
            .unwrap();
        assert!(shunt.row == 2 && close(shunt.y, z.inv()));
    }

    #[test]
    fn two_earthed_stars_are_a_t_with_the_magnetising_branch() {
        // rated at 115.5 kV on a 110 kV bus: a ratio of 1.05
        let parameters = ZeroTrafoParameters {
            sn_mva: 25.0,
            vn_hv_kv: 115.5,
            vn_lv_kv: 20.0,
            vk0_percent: 10.0,
            vkr0_percent: 0.4,
            vm0_percent: 50.0,
            mag0_rx: 0.1,
            si0_hv_partial: 0.3,
            rn_ohm: 2.0,
            xn_ohm: 1.0,
        };
        let setting = ZeroTrafoSetting {
            vn_hv_bus_kv: 110.0,
            vn_lv_bus_kv: 20.0,
            parallel: 1.0,
            sn_mva: 100.0,
            hv: Connection::StarEarthed,
            lv: Connection::StarEarthed,
            shift_degree: 0.0,
        };
        let y = models::zero_trafo(&parameters, &setting).map(Cx::value);
        // The three impedances on the base of the low-voltage bus.
        let zk = Complex64::new(0.004, (0.1_f64 * 0.1 - 0.004 * 0.004).sqrt()) * 4.0;
        let xm = 0.5 * 4.0 / 1.01_f64.sqrt();
        let zm = Complex64::new(0.1 * xm, xm);
        let r2 = 1.05 * 1.05;
        let z1 = zk * 0.3 + Complex64::new(2.0, 1.0) * 3.0 / 121.0 / r2;
        let z2 = zk * 0.7;
        let parallel = |a: Complex64, b: Complex64| a * b / (a + b);
        // low-voltage side short-circuited, seen from the high-voltage bus
        assert!(close(y[0], ((z1 + parallel(zm, z2)) * r2).inv()));
        // high-voltage side short-circuited, seen from the low-voltage bus
        assert!(close(y[3], (z2 + parallel(zm, z1)).inv()));
        // reciprocal, and the transfer admittance of the T behind the ratio
        assert!(close(y[1], y[2]));
        assert!(close(y[1], -zm / (z1 * z2 + z1 * zm + z2 * zm) / 1.05));

        // in the network: one branch between the two sides, both earthed
        let mut net = feeder();
        net.trafos.vector_group = vec![Some("YNyn".into())];
        net.trafos.shift_degree = vec![0.0];
        net.trafos.mag0_percent = vec![500.0];
        net.trafos.mag0_rx = vec![0.1];
        net.trafos.si0_hv_partial = vec![0.3];
        net.trafos.shift_degree = vec![0.0];
        let seq = compiled(&net);
        assert!(
            seq.zero_branches
                .iter()
                .any(|b| b.element.kind == Kind::Trafo)
        );
        assert!(entry(&seq.y0, 0, 1).is_some_and(|y| y != Complex64::ZERO));
    }

    #[test]
    fn the_other_vector_groups_by_hand() {
        let parameters = ZeroTrafoParameters {
            sn_mva: 25.0,
            vn_hv_kv: 110.0,
            vn_lv_kv: 20.0,
            vk0_percent: 10.0,
            vkr0_percent: 0.0,
            vm0_percent: 50.0,
            mag0_rx: 0.0,
            si0_hv_partial: 0.3,
            rn_ohm: 4.0,
            xn_ohm: 0.0,
        };
        let model = |hv, lv| {
            let setting = ZeroTrafoSetting {
                vn_hv_bus_kv: 110.0,
                vn_lv_bus_kv: 20.0,
                parallel: 2.0,
                sn_mva: 100.0,
                hv,
                lv,
                shift_degree: 0.0,
            };
            models::zero_trafo(&parameters, &setting).map(Cx::value)
        };
        use Connection::{Delta, Isolated, StarEarthed, ZigzagEarthed};
        let j = Complex64::new(0.0, 1.0);
        // two in parallel: 10 % on 25 MVA is 0.2 p.u. on 100 MVA; 50 % is 1.0
        let (zk, zm) = (j * 0.2, j * 1.0);
        let (zn_hv, zn_lv) = (12.0 / 121.0, 12.0 / 4.0);
        let none = Complex64::ZERO;
        let y = model(StarEarthed, Isolated);
        assert!(close(y[0], (zk + zm + zn_hv).inv()) && y[1..] == [none; 3]);
        let y = model(Isolated, StarEarthed);
        assert!(close(y[3], (zk + zm + zn_lv).inv()) && y[..3] == [none; 3]);
        let y = model(ZigzagEarthed, Delta);
        assert!(close(y[0], (zk * 0.3 + zn_hv).inv()) && y[1..] == [none; 3]);
        let y = model(ZigzagEarthed, StarEarthed);
        assert!(close(y[0], (zk * 0.3 + zn_hv).inv()) && close(y[3], (zk * 0.7 + zm).inv()));
        assert_eq!((y[1], y[2]), (none, none));
        for (hv, lv) in [
            (Delta, Delta),
            (Delta, Isolated),
            (Isolated, Delta),
            (Isolated, Isolated),
        ] {
            assert_eq!(model(hv, lv), [none; 4]);
        }
    }

    #[test]
    fn vector_groups_turn_the_positive_sequence() {
        let seq = compiled(&feeder());
        let lag = -150.0_f64.to_radians();
        assert_eq!(seq.shift[0], 0.0);
        assert!((seq.shift[1] - lag).abs() < 1e-12 && (seq.shift[2] - lag).abs() < 1e-12);

        // a second transformer in parallel with another clock number
        let mut net = feeder();
        let first = net.trafos.clone();
        let mut double = Trafo::default();
        for spec in Trafo::COLUMNS {
            let column = first.column(spec.name).unwrap();
            let twice = match column {
                perunit_model::Column::Float(v) => {
                    perunit_model::Column::Float([v.clone(), v].concat())
                }
                perunit_model::Column::Int(v) => {
                    perunit_model::Column::Int([v.clone(), v].concat())
                }
                perunit_model::Column::Bool(v) => {
                    perunit_model::Column::Bool([v.clone(), v].concat())
                }
                perunit_model::Column::Text(v) => {
                    perunit_model::Column::Text([v.clone(), v].concat())
                }
            };
            double.set_column(spec.name, twice).unwrap();
        }
        double.index = vec![0, 1];
        net.trafos = double;
        assert_eq!(compiled(&net).shift[1], seq.shift[1]);
        net.trafos.shift_degree[1] = 330.0;
        let error = compile_sequence(&net, &ShortCircuitOptions::default()).unwrap_err();
        assert!(matches!(
            error,
            CompileError::BadValue {
                column: "shift_degree",
                ..
            }
        ));
    }

    #[test]
    fn a_phase_shift_that_contradicts_the_vector_group_is_refused() {
        let options = ShortCircuitOptions::default();
        let refused = |group: &str, shift: f64| {
            let mut net = feeder();
            net.trafos.vector_group = vec![Some(group.into())];
            net.trafos.shift_degree = vec![shift];
            // also for a line-to-line fault, whose currents behind the
            // transformer depend on the angle as much
            matches!(
                compile_sequence_for(&net, &options, false),
                Err(CompileError::BadValue {
                    column: "shift_degree",
                    ..
                })
            )
        };
        // the clock number, where the group has one
        assert!(!refused("Dyn5", 150.0) && !refused("Dyn11", 330.0) && !refused("Dyn11", -30.0));
        assert!(refused("Dyn5", 0.0) && refused("Dyn11", 150.0) && refused("Dyn1", 330.0));
        // without one: a star against a delta is odd, two alike even
        assert!(!refused("Dyn", 30.0) && refused("Dyn", 0.0) && refused("Yd", 60.0));
        assert!(!refused("Dd", 0.0) && !refused("Yy", 180.0) && refused("Yy", 150.0));
        assert!(refused("Dyn", 15.0));
        // two earthed stars pass zero-sequence current: 0 or 180 degrees
        assert!(!refused("YNyn", 180.0) && refused("YNyn", 60.0) && !refused("Yyn", 60.0));
    }

    #[test]
    fn a_line_to_line_fault_needs_no_zero_sequence_data() {
        let options = ShortCircuitOptions::default();
        let mut net = feeder();
        net.lines.r0_ohm_per_km = vec![f64::NAN];
        net.trafos.vk0_percent = vec![f64::NAN];
        net.trafos.vector_group = vec![None];
        net.ext_grids.x0x_max = vec![f64::NAN];
        assert!(compile_sequence(&net, &options).is_err());
        let seq = compile_sequence_for(&net, &options, false).unwrap();
        assert_eq!(seq.y0.nrows(), 0);
        assert!(seq.zero_row.iter().all(Option::is_none));
        assert_eq!(seq.shift, compiled(&feeder()).shift);
    }

    #[test]
    fn what_is_missing_or_not_modelled_is_named() {
        let options = ShortCircuitOptions::default();
        let missing = |net: &Network| match compile_sequence(net, &options).unwrap_err() {
            CompileError::MissingValue { element, column } => (element.to_string(), column),
            other => panic!("{other}"),
        };
        let mut net = feeder();
        net.lines.c0_nf_per_km = vec![f64::NAN];
        assert_eq!(missing(&net), ("line[7]".to_owned(), "c0_nf_per_km"));
        let mut net = feeder();
        net.trafos.vector_group = vec![None];
        assert_eq!(missing(&net), ("trafo[0]".to_owned(), "vector_group"));
        let mut net = feeder();
        net.trafos.vk0_percent = vec![f64::NAN];
        assert_eq!(missing(&net), ("trafo[0]".to_owned(), "vk0_percent"));
        let mut net = feeder();
        net.ext_grids.x0x_max = vec![f64::NAN];
        assert_eq!(missing(&net), ("ext_grid[0]".to_owned(), "x0x_max"));
        // only what a vector group needs: no magnetising branch in Dyn, one in Yyn
        let mut net = feeder();
        net.trafos.vector_group = vec![Some("Yyn".into())];
        net.trafos.shift_degree = vec![0.0];
        assert_eq!(missing(&net), ("trafo[0]".to_owned(), "mag0_percent"));
        // and none of it where no zero-sequence current flows
        net.trafos.vector_group = vec![Some("Dd".into())];
        net.trafos.shift_degree = vec![0.0];
        net.trafos.vk0_percent = vec![f64::NAN];
        assert!(compile_sequence(&net, &options).is_ok());

        let mut net = feeder();
        net.trafos.vector_group = vec![Some("Dzn".into())];
        assert!(matches!(
            compile_sequence(&net, &options),
            Err(CompileError::Unsupported { .. })
        ));
        net.trafos.vector_group = vec![Some("star-delta".into())];
        assert!(matches!(
            compile_sequence(&net, &options),
            Err(CompileError::BadValue {
                column: "vector_group",
                ..
            })
        ));

        let mut net = feeder();
        net.buses = filled(Bus {
            index: vec![0, 1, 2, 3],
            vn_kv: vec![110.0, 20.0, 20.0, 10.0],
            ..Bus::default()
        });
        net.trafo3ws = filled(Trafo3w {
            index: vec![0],
            hv_bus: vec![0],
            mv_bus: vec![2],
            lv_bus: vec![3],
            sn_hv_mva: vec![40.0],
            sn_mv_mva: vec![40.0],
            sn_lv_mva: vec![10.0],
            vn_hv_kv: vec![110.0],
            vn_mv_kv: vec![20.0],
            vn_lv_kv: vec![10.0],
            vk_hv_percent: vec![10.0],
            vk_mv_percent: vec![11.0],
            vk_lv_percent: vec![12.0],
            vkr_hv_percent: vec![0.3],
            vkr_mv_percent: vec![0.3],
            vkr_lv_percent: vec![0.3],
            pfe_kw: vec![0.0],
            i0_percent: vec![0.0],
            ..Trafo3w::default()
        });
        // a three-winding transformer is modelled: what it lacks is named
        assert_eq!(missing(&net), ("trafo3w[0]".to_owned(), "vector_group"));
    }

    /// A 110 kV feeder at bus 0, a 20 kV feeder at bus 1, and between them
    /// and bus 2 (10 kV) a three-winding transformer of 40/25/15 MVA rated
    /// 115/21/10.5 kV with the vector group `group`. 100 MVA base.
    fn three_windings(group: &str, shifts: [f64; 2]) -> Network {
        Network {
            sn_mva: 100.0,
            buses: filled(Bus {
                index: vec![0, 1, 2],
                vn_kv: vec![110.0, 20.0, 10.0],
                ..Bus::default()
            }),
            ext_grids: filled(ExtGrid {
                index: vec![0, 1],
                bus: vec![0, 1],
                vm_pu: vec![1.0, 1.0],
                s_sc_max_mva: vec![5000.0, 500.0],
                rx_max: vec![0.1, 0.2],
                s_sc_min_mva: vec![3000.0, 300.0],
                rx_min: vec![0.15, 0.25],
                x0x_max: vec![2.0, 1.5],
                r0x0_max: vec![0.2, 0.3],
                x0x_min: vec![3.0, 2.5],
                r0x0_min: vec![0.3, 0.35],
                ..ExtGrid::default()
            }),
            trafo3ws: filled(Trafo3w {
                index: vec![5],
                hv_bus: vec![0],
                mv_bus: vec![1],
                lv_bus: vec![2],
                sn_hv_mva: vec![40.0],
                sn_mv_mva: vec![25.0],
                sn_lv_mva: vec![15.0],
                vn_hv_kv: vec![115.0],
                vn_mv_kv: vec![21.0],
                vn_lv_kv: vec![10.5],
                vk_hv_percent: vec![10.5],
                vk_mv_percent: vec![6.5],
                vk_lv_percent: vec![17.0],
                vkr_hv_percent: vec![0.4],
                vkr_mv_percent: vec![0.35],
                vkr_lv_percent: vec![0.5],
                pfe_kw: vec![0.0],
                i0_percent: vec![0.0],
                shift_mv_degree: vec![shifts[0]],
                shift_lv_degree: vec![shifts[1]],
                vector_group: vec![Some(group.into())],
                vk0_hv_percent: vec![9.0],
                vk0_mv_percent: vec![6.0],
                vk0_lv_percent: vec![15.0],
                vkr0_hv_percent: vec![0.5],
                vkr0_mv_percent: vec![0.3],
                vkr0_lv_percent: vec![0.6],
                ..Trafo3w::default()
            }),
            ..Network::default()
        }
    }

    /// The zero-sequence impedances of the star of [`three_windings`], high,
    /// medium and low voltage, per unit at the star point (110 kV, 100 MVA),
    /// by hand; with `K_T` of each pair if `corrected`.
    fn legs(corrected: bool) -> [Complex64; 3] {
        // K_T = 0.95 * 1.1 / (1 + 0.6 x_T) of the positive-sequence values
        // of the pair: 10.5 and 0.4, 6.5 and 0.35, 17 and 0.5 percent
        let k_t = |vk: f64, vkr: f64| {
            if corrected {
                0.95 * 1.1 / (1.0 + 0.6 * (vk * vk - vkr * vkr).sqrt() / 100.0)
            } else {
                1.0
            }
        };
        // a pair in percent of its smaller rating, brought to 40 MVA
        let pair = |vk0: f64, vkr0: f64, k: f64, sn: f64| {
            Complex64::new(vkr0, (vk0 * vk0 - vkr0 * vkr0).sqrt()) * k * 40.0 / sn
        };
        let hm = pair(9.0, 0.5, k_t(10.5, 0.4), 25.0);
        let ml = pair(6.0, 0.3, k_t(6.5, 0.35), 15.0);
        let hl = pair(15.0, 0.6, k_t(17.0, 0.5), 15.0);
        // percent of 115 kV and 40 MVA, in per unit of 110 kV and 100 MVA
        let base = 0.01 * (115.0 * 115.0 / 40.0) / (110.0 * 110.0 / 100.0);
        [
            (hm + hl - ml) * 0.5 * base,
            (hm + ml - hl) * 0.5 * base,
            (hl + ml - hm) * 0.5 * base,
        ]
    }

    /// The ratios of the medium- and the low-voltage winding of
    /// [`three_windings`] at the star point: rated 115/21 and 115/10.5 kV
    /// between buses of 110/20 and 110/10 kV.
    const RATIOS: [f64; 2] = [(115.0 / 21.0) / (110.0 / 20.0), (115.0 / 10.5) / 11.0];

    /// The zero-sequence admittances of the two feeders of
    /// [`three_windings`] for the highest currents: X1 = c Sb / S"k at its
    /// R/X, X0 = x0x X1, R0 = r0x0 X0.
    fn feeders() -> [Complex64; 2] {
        let x_hv = 1.1 * 100.0 / 5000.0 / 1.01_f64.sqrt();
        let x_mv = 1.1 * 100.0 / 500.0 / 1.04_f64.sqrt();
        [
            Complex64::new(0.2 * 2.0 * x_hv, 2.0 * x_hv).inv(),
            Complex64::new(0.3 * 1.5 * x_mv, 1.5 * x_mv).inv(),
        ]
    }

    /// The row of the star point of the first three-winding transformer.
    fn star_point(seq: &SequenceNetworks) -> usize {
        let hv = seq
            .positive
            .branches
            .iter()
            .find(|branch| branch.element.kind == Kind::Trafo3w)
            .unwrap();
        hv.to
    }

    /// The zero-sequence matrix with the rows of the problem, zero where
    /// the pattern has nothing or a row has no path.
    fn zero_entry(seq: &SequenceNetworks, row: usize, col: usize) -> Complex64 {
        match (seq.zero_row[row], seq.zero_row[col]) {
            (Some(r), Some(c)) => entry(&seq.y0, r, c).unwrap_or(Complex64::ZERO),
            _ => Complex64::ZERO,
        }
    }

    #[test]
    fn vector_groups_of_three_windings_are_read_by_winding() {
        use Connection::{Delta, Isolated, StarEarthed};
        assert_eq!(
            windings3("YNynd"),
            Ok(([StarEarthed, StarEarthed, Delta], [None, None]))
        );
        assert_eq!(
            windings3("YNyn0d5"),
            Ok(([StarEarthed, StarEarthed, Delta], [Some(0), Some(5)]))
        );
        assert_eq!(
            windings3(" Dyn11yn11 "),
            Ok(([Delta, StarEarthed, StarEarthed], [Some(11), Some(11)]))
        );
        assert_eq!(
            windings3("yd5y"),
            Ok(([Isolated, Delta, Isolated], [Some(5), None]))
        );
        // the high-voltage winding is the reference: a 0 there says nothing
        assert_eq!(
            windings3("YN0yn0d5"),
            Ok(([StarEarthed, StarEarthed, Delta], [Some(0), Some(5)]))
        );
        // every triple of star, earthed star and delta
        let letters = [("YN", StarEarthed), ("Y", Isolated), ("D", Delta)];
        for (hv, high) in letters {
            for (mv, medium) in letters {
                for (lv, low) in letters {
                    let group = format!("{hv}{}{}", mv.to_lowercase(), lv.to_lowercase());
                    assert_eq!(
                        windings3(&group),
                        Ok(([high, medium, low], [None, None])),
                        "{group}"
                    );
                }
            }
        }
        // recognised and not modelled
        assert_eq!(windings3("YNznd"), Err(GroupProblem::Zigzag));
        assert_eq!(windings3("Dzyn"), Err(GroupProblem::Zigzag));
        assert_eq!(windings3("YNa0d5"), Err(GroupProblem::Auto));
        // not three windings
        for group in [
            "", "YNd", "YNd5", "YN5ynd", "YNyndd", "YNynd5x", "YNyn,d", "abc",
        ] {
            assert_eq!(windings3(group), Err(GroupProblem::NotAGroup), "{group}");
        }
    }

    #[test]
    fn a_three_winding_transformer_is_the_star_of_its_zero_sequence_impedances() {
        let seq = compiled(&three_windings("YNynd", [0.0, 150.0]));
        let star = star_point(&seq);
        // the delta keeps the 10 kV side out of the zero sequence
        assert_eq!(seq.zero_path[2], ZeroPath::Open);
        assert_eq!(seq.zero_row[2], None);
        assert_eq!(
            (seq.zero_path[0], seq.zero_path[1], seq.zero_path[star]),
            (ZeroPath::Earthed, ZeroPath::Earthed, ZeroPath::Earthed)
        );
        let [h, m, l] = legs(true).map(|z| z.inv());
        let [feeder_hv, feeder_mv] = feeders();
        let n = RATIOS[0];
        let y = |row: usize, col: usize| zero_entry(&seq, row, col);
        // high voltage: an earthed star between bus 0 and the star point
        assert!(close(y(0, 0), feeder_hv + h));
        assert!(close(y(0, star), -h) && close(y(star, 0), -h));
        // the star point: the three legs, the delta's to earth
        assert!(close(y(star, star), h + m + l));
        // medium voltage: an earthed star behind the ratio 115/21 at 110/20
        assert!(close(y(star, 1), -m * n) && close(y(1, star), -m * n));
        assert!(close(y(1, 1), feeder_mv + m * n * n));
        assert_eq!(y(0, 1), Complex64::ZERO);
        // the delta is one admittance to earth at the star point
        let delta: Vec<&EarthShunt> = seq
            .earth
            .iter()
            .filter(|shunt| shunt.element.kind == Kind::Trafo3w)
            .collect();
        assert_eq!(delta.len(), 1);
        assert!(delta[0].row == star && close(delta[0].y, l));
        assert_eq!(delta[0].element.to_string(), "trafo3w[5]");
        // and the two stars are branches of their parts
        let parts: Vec<usize> = (0..seq.positive.branches.len())
            .filter(|&k| seq.zero_branch_of[k].is_some())
            .collect();
        assert_eq!(parts.len(), 2);
        assert!(seq.neutrals.is_empty());
    }

    #[test]
    fn the_correction_of_a_three_winding_transformer_follows_the_positive_sequence() {
        let net = three_windings("YNynd", [0.0, 150.0]);
        let mut options = ShortCircuitOptions::default();
        options.fault.maximum = false;
        // none for the lowest currents
        let seq = compile_sequence(&net, &options).unwrap();
        let star = star_point(&seq);
        let [h, m, l] = legs(false).map(|z| z.inv());
        assert!(close(zero_entry(&seq, star, star), h + m + l));
        assert!(close(zero_entry(&seq, 0, star), -h));
        // unless asked for: then with the voltage factor of the highest
        options.fault.correct_transformers_at_minimum = true;
        let seq = compile_sequence(&net, &options).unwrap();
        let [h, m, l] = legs(true).map(|z| z.inv());
        assert!(close(zero_entry(&seq, star, star), h + m + l));
        assert!(close(zero_entry(&seq, 0, star), -h));
    }

    #[test]
    fn the_correction_in_the_zero_sequence_is_that_of_the_rated_values() {
        // A characteristic gives the positive sequence other short-circuit
        // voltages at the tap position. The zero sequence has no such
        // table, and its K_T stays that of the rated values, as in
        // pandapower.
        let plain = three_windings("YNynd", [0.0, 150.0]);
        let mut net = plain.clone();
        net.trafo3ws.tap_side = vec![Some("hv".into())];
        net.trafo3ws.tap_pos = vec![1.0];
        net.trafo3ws.tap_dependency_table = vec![true];
        net.trafo3ws.id_characteristic_table = vec![7.0];
        net.trafo_characteristics = filled(perunit_model::TrafoCharacteristic {
            index: vec![0],
            id_characteristic: vec![7.0],
            step: vec![1.0],
            vk_hv_percent: vec![12.0],
            vkr_hv_percent: vec![0.45],
            vk_mv_percent: vec![7.0],
            vkr_mv_percent: vec![0.4],
            vk_lv_percent: vec![19.0],
            vkr_lv_percent: vec![0.55],
            ..perunit_model::TrafoCharacteristic::default()
        });
        let (with_table, without) = (compiled(&net), compiled(&plain));
        assert_ne!(
            with_table.positive.problem.ybus,
            without.positive.problem.ybus
        );
        assert_eq!(with_table.y0, without.y0);
        // Rated values that cannot be an impedance are named here, where
        // they are read, although the positive sequence takes the table's.
        net.trafo3ws.vkr_mv_percent = vec![7.5];
        let options = ShortCircuitOptions::default();
        assert!(compile_short_circuit(&net, &options).is_ok());
        assert!(matches!(
            compile_sequence(&net, &options),
            Err(CompileError::BadValue { element, column: "vkr_mv_percent", .. })
                if element == ElementRef::new(Kind::Trafo3w, 5)
        ));
    }

    #[test]
    fn a_delta_at_the_high_voltage_side_is_earth_at_the_star_point() {
        // rated 115 kV at a bus of 110 kV: the impedance of the delta is
        // that of 115 kV, on the base of the star point
        let seq = compiled(&three_windings("Dynyn", [150.0, 150.0]));
        let star = star_point(&seq);
        let [h, m, l] = legs(true).map(|z| z.inv());
        let [feeder_hv, feeder_mv] = feeders();
        let y = |row: usize, col: usize| zero_entry(&seq, row, col);
        // nothing of the transformer at the 110 kV bus
        assert!(close(y(0, 0), feeder_hv));
        assert_eq!((y(0, star), y(star, 0)), (Complex64::ZERO, Complex64::ZERO));
        assert!(close(y(star, star), h + m + l));
        let delta = seq
            .earth
            .iter()
            .find(|shunt| shunt.element.kind == Kind::Trafo3w)
            .unwrap();
        assert!(delta.row == star && close(delta.y, h));
        // both stars turn by 150 degrees, so between them by none: the
        // zero sequence passes from 20 kV to 10 kV without a turn
        let turn = Complex64::from_polar(1.0, 150.0_f64.to_radians());
        assert!(close(y(1, star), -m * RATIOS[0] / turn));
        assert!(close(y(star, 1), -m * RATIOS[0] / turn.conj()));
        assert!(close(y(1, 1), feeder_mv + m * RATIOS[0] * RATIOS[0]));
        assert!(close(y(2, 2), l * RATIOS[1] * RATIOS[1]));
        // eliminating the star point: bus 1 to bus 2 through m and l in
        // series behind their ratios, a real number times no turn
        let transfer = y(1, star) * y(star, 2) / y(star, star);
        let expected = m * l / (h + m + l) * RATIOS[0] * RATIOS[1];
        assert!(close(transfer, expected));
        assert_eq!(seq.zero_path[2], ZeroPath::Earthed);
    }

    #[test]
    fn a_star_point_that_nothing_reaches_has_no_row() {
        // no earthed star, or one alone: the transformer is open, and none
        // of its zero-sequence data are read
        for (group, shifts) in [
            ("Yyd", [0.0, 150.0]),
            ("Dyy", [150.0, 150.0]),
            ("Yyy", [0.0, 0.0]),
            ("Ddd", [0.0, 0.0]),
            ("YNyy", [0.0, 0.0]),
            ("Dynd", [150.0, 0.0]),
        ] {
            let mut net = three_windings(group, shifts);
            if !group.starts_with("Dyn") {
                net.trafo3ws.vk0_hv_percent = vec![f64::NAN];
                net.trafo3ws.vkr0_lv_percent = vec![f64::NAN];
            }
            let seq = compiled(&net);
            let star = star_point(&seq);
            if group == "Dynd" {
                // one earthed star and a delta: the star point is in
                assert_eq!(seq.zero_path[star], ZeroPath::Earthed, "{group}");
                continue;
            }
            assert_eq!(seq.zero_row[star], None, "{group}");
            assert_eq!(seq.zero_path[star], ZeroPath::Open, "{group}");
            assert!(seq.zero_branches.is_empty(), "{group}");
            assert!(
                seq.earth.iter().all(|s| s.element.kind == Kind::ExtGrid),
                "{group}"
            );
            // the buses keep what their feeders give them, bus 2 nothing
            let [feeder_hv, feeder_mv] = feeders();
            assert!(close(zero_entry(&seq, 0, 0), feeder_hv), "{group}");
            assert!(close(zero_entry(&seq, 1, 1), feeder_mv), "{group}");
            assert_eq!(seq.zero_row[2], None, "{group}");
            assert_eq!(seq.y0.nrows(), 2, "{group}");
        }
        // two earthed stars and no earth anywhere: joined, and no rows
        let mut net = three_windings("YNyny", [0.0, 0.0]);
        net.ext_grids.x0x_max = vec![f64::INFINITY; 2];
        let seq = compiled(&net);
        assert_eq!(seq.zero_branches.len(), 2);
        assert_eq!(seq.zero_path, [ZeroPath::Open; 4]);
        assert_eq!(seq.y0.nrows(), 0);
    }

    #[test]
    fn the_neutral_of_a_winding_is_earthed_as_net_earthing_says() {
        let plain = three_windings("YNynd", [0.0, 150.0]);
        let row = |side: &str, closed: bool, in_service: bool| {
            filled(Earthing {
                index: vec![3],
                element_type: vec![Some("trafo3w".into())],
                element: vec![5],
                side: vec![Some(side.into())],
                rn_ohm: vec![8.0],
                xn_ohm: vec![2.0],
                closed: vec![closed],
                in_service: vec![in_service],
                ..Earthing::default()
            })
        };
        let [h, m, l] = legs(true);
        let n = RATIOS[0];
        // 8 + 2j ohm at the neutral of the 20 kV winding: three times that,
        // on the 4 ohm of bus 1, in series with the leg on the same base
        let mut net = plain.clone();
        net.earthings = row("mv", true, true);
        let seq = compiled(&net);
        let star = star_point(&seq);
        let with_neutral = (m / (n * n) + Complex64::new(8.0, 2.0) * 3.0 / 4.0).inv();
        assert!(close(zero_entry(&seq, 1, 1), feeders()[1] + with_neutral));
        assert!(close(zero_entry(&seq, 1, star), -with_neutral / n));
        assert!(close(
            zero_entry(&seq, star, star),
            h.inv() + l.inv() + with_neutral / (n * n)
        ));
        assert_eq!(seq.neutrals.len(), 1);
        let neutral = seq.neutrals[0];
        assert_eq!(neutral.element.to_string(), "earthing[3]");
        assert_eq!(neutral.zn_ohm, Complex64::new(8.0, 2.0));
        let branch = &seq.zero_branches[neutral.branch.unwrap()];
        assert!(neutral.bus_at_to && branch.to == 1 && branch.from == star);
        // at the 110 kV winding: on the 121 ohm of bus 0, no K_T on it
        net.earthings = row("hv", true, true);
        let seq = compiled(&net);
        let with_neutral = (h + Complex64::new(8.0, 2.0) * 3.0 / 121.0).inv();
        assert!(close(zero_entry(&seq, 0, 0), feeders()[0] + with_neutral));
        assert!(close(zero_entry(&seq, 0, star), -with_neutral));
        assert!(!seq.neutrals[0].bus_at_to);
        // the disconnector open: the winding is an isolated star
        net.earthings = row("mv", false, true);
        let seq = compiled(&net);
        assert!(close(zero_entry(&seq, 1, 1), feeders()[1]));
        assert_eq!(zero_entry(&seq, 1, star), Complex64::ZERO);
        assert!(close(zero_entry(&seq, star, star), h.inv() + l.inv()));
        assert!(seq.neutrals.is_empty());
        // out of service: as if the row were not there
        net.earthings = row("mv", true, false);
        let (with_row, without) = (compiled(&net), compiled(&plain));
        assert_eq!(with_row.y0, without.y0);
        assert!(with_row.neutrals.is_empty());
        // a delta or an isolated star has no neutral to earth
        net.earthings = row("lv", true, true);
        let refused = |net: &Network| {
            matches!(
                compile_sequence(net, &ShortCircuitOptions::default()),
                Err(CompileError::BadValue { element, column: "side", .. })
                    if element == ElementRef::new(Kind::Earthing, 3)
            )
        };
        assert!(refused(&net));
        net.earthings = row("mv", false, true);
        net.trafo3ws.vector_group = vec![Some("YNyd".into())];
        assert!(refused(&net));
        // a line-to-line fault reads none of it
        let options = ShortCircuitOptions::default();
        assert!(compile_sequence_for(&net, &options, false).is_ok());
    }

    #[test]
    fn the_windings_of_a_three_winding_transformer_turn_the_positive_sequence() {
        let seq = compiled(&three_windings("YNyn0d5", [0.0, 150.0]));
        let star = star_point(&seq);
        assert_eq!(
            (seq.shift[0], seq.shift[1], seq.shift[star]),
            (0.0, 0.0, 0.0)
        );
        assert!((seq.shift[2] + 150.0_f64.to_radians()).abs() < 1e-12);
        let seq = compiled(&three_windings("Dyn11yn5", [330.0, 150.0]));
        assert!((seq.shift[1] - 30.0_f64.to_radians()).abs() < 1e-12);
        assert!((seq.shift[2] + 150.0_f64.to_radians()).abs() < 1e-12);

        let options = ShortCircuitOptions::default();
        let refused = |group: &str, shifts: [f64; 2], zero: bool| match compile_sequence_for(
            &three_windings(group, shifts),
            &options,
            zero,
        ) {
            Err(CompileError::BadValue {
                element, column, ..
            }) => {
                assert_eq!(element.to_string(), "trafo3w[5]");
                Some(column)
            }
            Err(other) => panic!("{other}"),
            Ok(_) => None,
        };
        for zero in [true, false] {
            // the clock numbers, each against its own column
            assert_eq!(refused("YNyn0d5", [0.0, 150.0], zero), None);
            assert_eq!(
                refused("YNyn0d5", [0.0, 330.0], zero),
                Some("shift_lv_degree")
            );
            assert_eq!(
                refused("YNyn6d5", [0.0, 150.0], zero),
                Some("shift_mv_degree")
            );
            // without them: a star against a delta is odd, two alike even
            assert_eq!(refused("YNynd", [0.0, 0.0], zero), Some("shift_lv_degree"));
            assert_eq!(refused("YNdy", [0.0, 0.0], zero), Some("shift_mv_degree"));
            assert_eq!(refused("Dyd", [30.0, 0.0], zero), None);
            assert_eq!(
                refused("YNynd", [0.0, 145.0], zero),
                Some("shift_lv_degree")
            );
            // two earthed stars: 0 or 180 degrees, also between the
            // medium- and the low-voltage winding
            assert_eq!(
                refused("YNynd", [60.0, 150.0], zero),
                Some("shift_mv_degree")
            );
            assert_eq!(refused("YNynd", [180.0, 150.0], zero), None);
            assert_eq!(
                refused("Dynyn", [30.0, 150.0], zero),
                Some("shift_lv_degree")
            );
            assert_eq!(refused("Dynyn", [30.0, 210.0], zero), None);
            assert_eq!(refused("Dyny", [30.0, 150.0], zero), None);
        }
    }

    #[test]
    fn what_a_three_winding_transformer_lacks_or_cannot_be_is_named() {
        let options = ShortCircuitOptions::default();
        let net = three_windings("YNynd", [0.0, 150.0]);
        for column in [
            "vk0_hv_percent",
            "vk0_mv_percent",
            "vk0_lv_percent",
            "vkr0_hv_percent",
            "vkr0_mv_percent",
            "vkr0_lv_percent",
        ] {
            let mut net = net.clone();
            net.trafo3ws
                .set_column(column, perunit_model::Column::Float(vec![f64::NAN]))
                .unwrap();
            match compile_sequence(&net, &options) {
                Err(CompileError::MissingValue {
                    element,
                    column: named,
                }) => {
                    assert_eq!(
                        (element.to_string().as_str(), named),
                        ("trafo3w[5]", column)
                    );
                }
                other => panic!("{other:?}"),
            }
            // a line-to-line fault needs none of them
            assert!(compile_sequence_for(&net, &options, false).is_ok());
        }
        let bad = |change: &dyn Fn(&mut Network)| {
            let mut net = net.clone();
            change(&mut net);
            match compile_sequence(&net, &options) {
                Err(CompileError::BadValue {
                    element, column, ..
                }) => {
                    assert_eq!(element.to_string(), "trafo3w[5]");
                    column
                }
                other => panic!("{other:?}"),
            }
        };
        assert_eq!(
            bad(&|net| net.trafo3ws.vk0_mv_percent = vec![0.0]),
            "vk0_mv_percent"
        );
        assert_eq!(
            bad(&|net| net.trafo3ws.vkr0_lv_percent = vec![15.5]),
            "vkr0_lv_percent"
        );
        assert_eq!(
            bad(&|net| net.trafo3ws.vkr0_hv_percent = vec![-0.1]),
            "vkr0_hv_percent"
        );
        assert_eq!(
            bad(&|net| net.trafo3ws.vector_group = vec![Some("YNd5".into())]),
            "vector_group"
        );
        // a zigzag and an auto-connected winding are told apart from a typo
        for group in ["YNznd", "YNa0d5"] {
            let mut net = net.clone();
            net.trafo3ws.vector_group = vec![Some(group.into())];
            match compile_sequence(&net, &options) {
                Err(CompileError::Unsupported { element, what }) => {
                    assert_eq!(element.to_string(), "trafo3w[5]");
                    assert!(what.contains("three-winding transformer"), "{what}");
                }
                other => panic!("{other:?}"),
            }
            // a line-to-line fault reads no vector group it cannot use
            assert!(compile_sequence_for(&net, &options, false).is_ok());
        }
        // a winding at a bus out of service is left out, as in the
        // positive sequence; its delta closes in itself all the same
        let mut net = net.clone();
        net.buses.in_service[2] = false;
        let seq = compile_sequence(&net, &options).unwrap();
        let star = star_point(&seq);
        let [h, m, l] = legs(true).map(|z| z.inv());
        assert!(close(zero_entry(&seq, star, star), h + m + l));
    }

    /// [`feeder`] with an impedance element of 40 MVA from bus 1 to bus 2
    /// in place of the cable.
    fn with_impedance() -> Network {
        let mut net = feeder();
        net.lines = Line::default();
        net.impedances = filled(Impedance {
            index: vec![4],
            from_bus: vec![1],
            to_bus: vec![2],
            rft_pu: vec![0.02],
            xft_pu: vec![0.1],
            rtf_pu: vec![0.03],
            xtf_pu: vec![0.12],
            sn_mva: vec![40.0],
            rft0_pu: vec![0.05],
            xft0_pu: vec![0.3],
            rtf0_pu: vec![0.07],
            xtf0_pu: vec![0.35],
            gf0_pu: vec![0.001],
            bf0_pu: vec![0.002],
            gt0_pu: vec![0.0],
            bt0_pu: vec![0.004],
            ..Impedance::default()
        });
        net
    }

    #[test]
    fn an_impedance_element_has_its_zero_sequence_values_in_either_direction() {
        let seq = compiled(&with_impedance());
        assert_eq!(seq.zero_row, [Some(0), Some(1), Some(2)]);
        // per unit of 40 MVA on a base of 100 MVA: impedances times 2.5,
        // admittances divided by 2.5
        let forward = (Complex64::new(0.05, 0.3) * 2.5).inv();
        let backward = (Complex64::new(0.07, 0.35) * 2.5).inv();
        let (at_from, at_to) = (
            Complex64::new(0.001, 0.002) / 2.5,
            Complex64::new(0.0, 0.004) / 2.5,
        );
        let z0 = Complex64::new(0.004, (0.1_f64 * 0.1 - 0.004 * 0.004).sqrt()) * 4.0 * k_t();
        let y_trafo = (z0 + Complex64::new(3.0 * 5.0 / 4.0, 0.0)).inv();
        let y = |row: usize, col: usize| zero_entry(&seq, row, col);
        assert!(close(y(1, 1), y_trafo + forward + at_from));
        assert!(close(y(1, 2), -forward));
        assert!(close(y(2, 1), -backward));
        assert!(close(y(2, 2), backward + at_to));
        let branch = &seq.zero_branches[seq.zero_branch_of[1].unwrap()];
        assert_eq!(branch.element.to_string(), "impedance[4]");
        assert!((branch.x - 0.75).abs() < 1e-15);
        // the positive sequence keeps its own values
        let positive = &seq.positive.branches[1];
        assert!(close(
            positive.y[1],
            -(Complex64::new(0.02, 0.1) * 2.5).inv()
        ));
    }

    #[test]
    fn what_an_impedance_element_lacks_is_named_and_not_taken_from_the_positive_sequence() {
        let options = ShortCircuitOptions::default();
        for column in [
            "rft0_pu", "xft0_pu", "rtf0_pu", "xtf0_pu", "gf0_pu", "bf0_pu", "gt0_pu", "bt0_pu",
        ] {
            let mut net = with_impedance();
            net.impedances
                .set_column(column, perunit_model::Column::Float(vec![f64::NAN]))
                .unwrap();
            match compile_sequence(&net, &options) {
                Err(CompileError::MissingValue {
                    element,
                    column: named,
                }) => {
                    assert_eq!(
                        (element.to_string().as_str(), named),
                        ("impedance[4]", column)
                    );
                }
                other => panic!("{other:?}"),
            }
            // a line-to-line fault needs none of them
            assert!(compile_sequence_for(&net, &options, false).is_ok());
        }
        let mut net = with_impedance();
        (net.impedances.rtf0_pu, net.impedances.xtf0_pu) = (vec![0.0], vec![0.0]);
        assert!(matches!(
            compile_sequence(&net, &options),
            Err(CompileError::ZeroImpedance { element })
                if element == ElementRef::new(Kind::Impedance, 4)
        ));
        // without admittances to earth the part behind it stays open if
        // nothing else earths it
        let mut net = with_impedance();
        net.trafos.vector_group = vec![Some("YNd".into())];
        (net.impedances.gf0_pu, net.impedances.bf0_pu) = (vec![0.0], vec![0.0]);
        net.impedances.bt0_pu = vec![0.0];
        let seq = compiled(&net);
        assert_eq!(seq.zero_path[1..], [ZeroPath::Open; 2]);
        net.impedances.bt0_pu = vec![0.004];
        assert_eq!(compiled(&net).zero_path[1..], [ZeroPath::Capacitive; 2]);
        // Any admittance to earth of the element is such a way back, not a
        // capacitance only: a conductance, and a susceptance that is
        // inductive. No neutral is earthed, which is what the mark says.
        (net.impedances.gt0_pu, net.impedances.bt0_pu) = (vec![0.05], vec![0.0]);
        assert_eq!(compiled(&net).zero_path[1..], [ZeroPath::Capacitive; 2]);
        (net.impedances.gt0_pu, net.impedances.bt0_pu) = (vec![0.0], vec![-0.05]);
        let seq = compiled(&net);
        assert_eq!(seq.zero_path[1..], [ZeroPath::Capacitive; 2]);
        // per unit of 40 MVA on 100 MVA: divided by 2.5
        assert!(close(
            zero_entry(&seq, 2, 2),
            (Complex64::new(0.07, 0.35) * 2.5).inv() + Complex64::new(0.0, -0.05) / 2.5
        ));
    }

    #[test]
    fn a_branch_without_a_phase_shift_that_closes_a_loop_of_phase_shifts_is_named_without_a_column()
    {
        let options = ShortCircuitOptions::default();
        // A second transformer, in YNyn without a turn, from the 110 kV bus
        // to bus 2: the cable then joins a bus behind 150 degrees to one
        // behind none.
        let mut net = feeder();
        let second = net.trafos.clone();
        net.trafos = filled(Trafo {
            index: vec![0, 1],
            hv_bus: vec![0, 0],
            lv_bus: vec![1, 2],
            sn_mva: [second.sn_mva.clone(), second.sn_mva.clone()].concat(),
            vn_hv_kv: vec![110.0, 110.0],
            vn_lv_kv: vec![20.0, 20.0],
            vk_percent: vec![12.0, 12.0],
            vkr_percent: vec![0.5, 0.5],
            pfe_kw: vec![0.0, 0.0],
            i0_percent: vec![0.0, 0.0],
            shift_degree: vec![150.0, 0.0],
            vector_group: vec![Some("Dyn".into()), Some("YNyn".into())],
            vk0_percent: vec![10.0, 10.0],
            vkr0_percent: vec![0.4, 0.4],
            mag0_percent: vec![f64::NAN, 100.0],
            mag0_rx: vec![f64::NAN, 0.0],
            si0_hv_partial: vec![f64::NAN, 0.9],
            ..Trafo::default()
        });
        for zero in [true, false] {
            match compile_sequence_for(&net, &options, zero) {
                Err(CompileError::PhaseLoop { element, degrees }) => {
                    assert_eq!(element.to_string(), "line[7]");
                    assert_eq!(degrees, 150.0);
                }
                other => panic!("{other:?}"),
            }
        }
        // the message names no column: a line has none for a phase shift
        let message = compile_sequence(&net, &options).unwrap_err().to_string();
        assert_eq!(
            message,
            "line[7] closes a loop around which the phase shifts of the transformers add up to 150 degrees and not to zero: no unbalanced fault can be calculated in such a network"
        );
        // whichever transformer comes first in the table, it is the line
        // that is named: the data of either transformer may be right
        let mut swapped = net.clone();
        for column in [
            "lv_bus",
            "shift_degree",
            "vector_group",
            "mag0_percent",
            "mag0_rx",
        ] {
            let reversed = match swapped.trafos.column(column).unwrap() {
                perunit_model::Column::Float(v) => {
                    perunit_model::Column::Float(v.into_iter().rev().collect())
                }
                perunit_model::Column::Int(v) => {
                    perunit_model::Column::Int(v.into_iter().rev().collect())
                }
                perunit_model::Column::Text(v) => {
                    perunit_model::Column::Text(v.into_iter().rev().collect())
                }
                perunit_model::Column::Bool(_) => unreachable!(),
            };
            swapped.trafos.set_column(column, reversed).unwrap();
        }
        swapped.trafos.si0_hv_partial.reverse();
        assert!(matches!(
            compile_sequence(&swapped, &options),
            Err(CompileError::PhaseLoop { element, degrees })
                if element == ElementRef::new(Kind::Line, 7) && degrees == 150.0
        ));
        // the same turn in both transformers closes the loop
        net.trafos.shift_degree[0] = 0.0;
        net.trafos.vector_group[0] = Some("YNyn".into());
        (net.trafos.mag0_percent[0], net.trafos.mag0_rx[0]) = (100.0, 0.0);
        net.trafos.si0_hv_partial[0] = 0.9;
        assert!(compile_sequence(&net, &options).is_ok());

        // An impedance element between the 20 kV and the 10 kV bus of a
        // three-winding transformer whose delta turns by 150 degrees.
        let mut net = three_windings("YNynd", [0.0, 150.0]);
        net.impedances = with_impedance().impedances;
        for zero in [true, false] {
            match compile_sequence_for(&net, &options, zero) {
                Err(CompileError::PhaseLoop { element, degrees }) => {
                    assert_eq!(element.to_string(), "impedance[4]");
                    assert_eq!(degrees, 150.0);
                }
                other => panic!("{other:?}"),
            }
        }
        // three-phase faults read no phase shift
        assert!(compile_short_circuit(&net, &options).is_ok());
    }

    #[test]
    fn a_zero_sequence_star_without_impedance_in_a_leg_names_its_columns() {
        // Equal ratings, no resistance, and 8 + 12 = 20 percent: the leg of
        // the high-voltage winding is (8 + 12 - 20) / 2. For the lowest
        // currents nothing is corrected, and the leg is exactly zero.
        let mut lowest = ShortCircuitOptions::default();
        lowest.fault.maximum = false;
        let star = |group: &str, vk0: [f64; 3]| {
            let mut net = three_windings(group, [0.0, 150.0]);
            let t = &mut net.trafo3ws;
            (t.sn_mv_mva, t.sn_lv_mva) = (vec![40.0], vec![40.0]);
            t.vk0_hv_percent = vec![vk0[0]];
            t.vk0_mv_percent = vec![vk0[1]];
            t.vk0_lv_percent = vec![vk0[2]];
            (t.vkr0_hv_percent, t.vkr0_mv_percent, t.vkr0_lv_percent) =
                (vec![0.0], vec![0.0], vec![0.0]);
            net
        };
        let refused =
            |group: &str, vk0: [f64; 3]| match compile_sequence(&star(group, vk0), &lowest) {
                Err(CompileError::BadValue {
                    element,
                    column,
                    problem,
                }) => {
                    assert_eq!(element.to_string(), "trafo3w[5]");
                    assert!(problem.contains("zero-sequence"), "{problem}");
                    Some((column, problem))
                }
                Err(other) => panic!("{other}"),
                Ok(_) => None,
            };
        let (column, problem) = refused("YNynd", [8.0, 20.0, 12.0]).unwrap();
        assert_eq!(column, "vk0_hv_percent");
        assert!(problem.contains("high-voltage winding"), "{problem}");
        let (column, problem) = refused("YNynd", [8.0, 12.0, 20.0]).unwrap();
        assert_eq!(column, "vk0_mv_percent");
        assert!(problem.contains("medium-voltage winding"), "{problem}");
        // the leg of a delta is what joins the star point to earth
        let (column, problem) = refused("YNynd", [20.0, 8.0, 12.0]).unwrap();
        assert_eq!(column, "vk0_lv_percent");
        assert!(problem.contains("low-voltage winding"), "{problem}");
        // a leg that carries nothing is not read: an isolated star
        assert_eq!(refused("Yynd", [8.0, 20.0, 12.0]), None);
        // with a correction for each pair the three do not cancel
        let highest = ShortCircuitOptions::default();
        assert!(compile_sequence(&star("YNynd", [8.0, 20.0, 12.0]), &highest).is_ok());
        // a line-to-line fault reads none of it
        let net = star("YNynd", [8.0, 20.0, 12.0]);
        assert!(compile_sequence_for(&net, &lowest, false).is_ok());
    }

    #[test]
    fn the_neutrals_of_two_three_winding_transformers_are_told_apart_by_their_labels() {
        // Two transformers side by side between the same three buses, with
        // labels that are not their positions. Each has an impedance at the
        // neutral of its 20 kV winding, the second one at 110 kV as well.
        let mut net = three_windings("YNynd", [0.0, 150.0]);
        let one = net.trafo3ws.clone();
        for spec in <Trafo3w as Table>::COLUMNS {
            let column = match one.column(spec.name).unwrap() {
                perunit_model::Column::Float(v) => {
                    perunit_model::Column::Float([v.clone(), v].concat())
                }
                perunit_model::Column::Int(v) => {
                    perunit_model::Column::Int([v.clone(), v].concat())
                }
                perunit_model::Column::Bool(v) => {
                    perunit_model::Column::Bool([v.clone(), v].concat())
                }
                perunit_model::Column::Text(v) => {
                    perunit_model::Column::Text([v.clone(), v].concat())
                }
            };
            net.trafo3ws.set_column(spec.name, column).unwrap();
        }
        net.trafo3ws.index = vec![7, 3];
        let (zn_7_mv, zn_3_mv, zn_3_hv) = (
            Complex64::new(8.0, 2.0),
            Complex64::new(1.0, 5.0),
            Complex64::new(4.0, 0.0),
        );
        net.earthings = filled(Earthing {
            index: vec![20, 21, 22],
            element_type: vec![Some("trafo3w".into()); 3],
            element: vec![7, 3, 3],
            side: vec![Some("mv".into()), Some("mv".into()), Some("hv".into())],
            rn_ohm: vec![zn_7_mv.re, zn_3_mv.re, zn_3_hv.re],
            xn_ohm: vec![zn_7_mv.im, zn_3_mv.im, zn_3_hv.im],
            ..Earthing::default()
        });
        let seq = compiled(&net);
        let star_of = |label: i64| {
            let hv = seq
                .positive
                .branches
                .iter()
                .find(|branch| branch.element == ElementRef::new(Kind::Trafo3w, label))
                .unwrap();
            hv.to
        };
        let (star_7, star_3) = (star_of(7), star_of(3));
        assert_ne!(star_7, star_3);
        let [h, m, l] = legs(true);
        let n = RATIOS[0];
        // three times each impedance: on the 4 ohm of bus 1, on the 121 ohm
        // of bus 0, in series with the leg of its own transformer only
        let mv = |zn: Complex64| (m / (n * n) + zn * 3.0 / 4.0).inv();
        let hv_3 = (h + zn_3_hv * 3.0 / 121.0).inv();
        assert!(close(zero_entry(&seq, 1, star_7), -mv(zn_7_mv) / n));
        assert!(close(zero_entry(&seq, 1, star_3), -mv(zn_3_mv) / n));
        assert!(close(zero_entry(&seq, 0, star_7), -h.inv()));
        assert!(close(zero_entry(&seq, 0, star_3), -hv_3));
        assert!(close(
            zero_entry(&seq, 1, 1),
            feeders()[1] + mv(zn_7_mv) + mv(zn_3_mv)
        ));
        assert!(close(zero_entry(&seq, 0, 0), feeders()[0] + h.inv() + hv_3));
        assert!(close(
            zero_entry(&seq, star_7, star_7),
            h.inv() + l.inv() + mv(zn_7_mv) / (n * n)
        ));
        assert!(close(
            zero_entry(&seq, star_3, star_3),
            hv_3 + l.inv() + mv(zn_3_mv) / (n * n)
        ));
        // each row is in effect once, at the winding of its transformer
        let mut found: Vec<(String, Complex64, usize, bool)> = seq
            .neutrals
            .iter()
            .map(|neutral| {
                let branch = &seq.zero_branches[neutral.branch.unwrap()];
                (
                    neutral.element.to_string(),
                    neutral.zn_ohm,
                    if neutral.bus_at_to {
                        branch.from
                    } else {
                        branch.to
                    },
                    neutral.bus_at_to,
                )
            })
            .collect();
        found.sort_by(|a, b| a.0.cmp(&b.0));
        assert_eq!(
            found,
            [
                ("earthing[20]".to_string(), zn_7_mv, star_7, true),
                ("earthing[21]".to_string(), zn_3_mv, star_3, true),
                ("earthing[22]".to_string(), zn_3_hv, star_3, false),
            ]
        );
    }
}

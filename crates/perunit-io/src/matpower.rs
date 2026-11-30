//! Reader for MATPOWER case files (`.m`, case format version 2).
//!
//! A MATPOWER case is three matrices in per unit on one base: buses,
//! generators, branches. This reader turns them into the tables of
//! `perunit-model` so that what the compile layer builds from them is
//! MATPOWER's own model of the case:
//!
//! - a bus with `Pd`, `Qd` becomes a bus and a load; `Gs`, `Bs` a shunt;
//! - a generator becomes an external grid at the reference bus (the first
//!   one in service there), a generator at a PV bus, a static generator at
//!   a PQ bus;
//! - a branch without a ratio or a shift between buses of one voltage
//!   becomes a line; any other branch becomes an impedance element whose
//!   four per-unit values are exactly the branch's admittances, ratio,
//!   shift and charging included. (pandapower's library copies of MATPOWER
//!   cases use transformer elements there and do not reproduce MATPOWER's
//!   model in all cases; see `experiments/diagnostics`.)
//!
//! Costs, areas and voltage limits are not read. The voltages stored in the
//! file, which for most cases are a solved power flow, are returned for
//! comparison.

use std::collections::HashMap;
use std::f64::consts::PI;
use std::fmt;
use std::path::{Path, PathBuf};

use perunit_model::{
    Bus, ExtGrid, Gen, Impedance, Line, Load, Network, Sgen, Shunt, Table, TableError,
};

/// Nominal frequency given to the network: MATPOWER cases do not carry one,
/// and nothing in a power flow on per-unit data depends on it.
const F_HZ: f64 = 50.0;

/// What a case file held besides the network read from it.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct CaseReport {
    /// The voltage magnitude stored for every bus, per unit, in the order of
    /// the bus table.
    pub stored_vm_pu: Vec<f64>,
    /// The voltage angle stored for every bus, in degrees.
    pub stored_va_degree: Vec<f64>,
    /// Matrices of the file that were not read (`gencost`, `areas`, ...).
    pub ignored: Vec<String>,
    /// Rows of the `dcline` matrix, which this reader does not turn into
    /// elements: a power flow on the network read is not one on the case.
    pub dc_lines: usize,
    /// Branches that became impedance elements instead of lines.
    pub branches_as_impedances: usize,
}

/// Why a case file could not be read.
#[derive(Debug)]
pub enum CaseError {
    /// The file could not be opened or read.
    Io {
        /// The file.
        path: PathBuf,
        /// What the operating system said.
        source: std::io::Error,
    },
    /// A matrix or `baseMVA` is missing.
    Missing(&'static str),
    /// A matrix cannot be read as numbers.
    Malformed {
        /// The matrix.
        matrix: String,
        /// What is wrong with it.
        problem: String,
    },
    /// The file changes its matrices with statements after writing them
    /// (unit conversions, say). Only what is written out is read here, so
    /// the network would not be the case.
    Computed {
        /// The statement, as far as it was recognised.
        statement: String,
    },
    /// A generator or a branch refers to a bus that is not in the bus matrix.
    UnknownBus {
        /// The matrix the reference is in.
        matrix: &'static str,
        /// Its row, from 1.
        row: usize,
        /// The bus number.
        bus: i64,
    },
    /// The tables built from the file are not well formed (a bus number
    /// used twice).
    Invalid(TableError),
}

impl fmt::Display for CaseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            CaseError::Io { path, source } => write!(f, "cannot read {}: {source}", path.display()),
            CaseError::Missing(what) => write!(f, "not a MATPOWER case: it has no {what}"),
            CaseError::Malformed { matrix, problem } => {
                write!(f, "matrix {matrix} is malformed: {problem}")
            }
            CaseError::Computed { statement } => write!(
                f,
                "the case file computes its data (`{statement} ...`); this reader takes matrices as \
                 they are written and does not run statements. Load the case in MATPOWER and save it"
            ),
            CaseError::UnknownBus { matrix, row, bus } => write!(
                f,
                "row {row} of {matrix} refers to bus {bus}, which is not in the bus matrix"
            ),
            CaseError::Invalid(source) => write!(f, "{source}"),
        }
    }
}

impl std::error::Error for CaseError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            CaseError::Io { source, .. } => Some(source),
            CaseError::Invalid(source) => Some(source),
            _ => None,
        }
    }
}

/// Reads a network from a MATPOWER case file.
pub fn read_file(path: impl AsRef<Path>) -> Result<(Network, CaseReport), CaseError> {
    let path = path.as_ref();
    let text = std::fs::read_to_string(path).map_err(|source| CaseError::Io {
        path: path.to_owned(),
        source,
    })?;
    read_str(&text)
}

/// A number as MATPOWER writes it.
fn number(token: &str) -> Option<f64> {
    match token.to_ascii_lowercase().as_str() {
        "inf" | "+inf" => Some(f64::INFINITY),
        "-inf" => Some(f64::NEG_INFINITY),
        "nan" => Some(f64::NAN),
        _ => token.parse().ok(),
    }
}

/// The assignments `struct.name = value;` of a case file, comments removed:
/// name and the text of the value.
fn assignments(text: &str) -> Vec<(String, String)> {
    let without_comments: String = text
        .lines()
        .map(|line| line.split('%').next().unwrap_or(""))
        .collect::<Vec<_>>()
        .join("\n");
    let mut out = Vec::new();
    let mut rest = without_comments.as_str();
    while let Some(dot) = rest.find('.') {
        let after = &rest[dot + 1..];
        let name: String = after
            .chars()
            .take_while(|c| c.is_alphanumeric() || *c == '_')
            .collect();
        let tail = after[name.len()..].trim_start();
        // a field assignment: an identifier before the dot, `=` after the name
        let is_field = !name.is_empty()
            && tail.starts_with('=')
            && rest[..dot]
                .chars()
                .next_back()
                .is_some_and(|c| c.is_alphanumeric() || c == '_');
        if !is_field {
            rest = after;
            continue;
        }
        let value = tail[1..].trim_start();
        let end = if value.starts_with('[') {
            value.find(']').map(|end| end + 1)
        } else {
            value.find(';').or(Some(value.len()))
        };
        let Some(end) = end else { break };
        out.push((name, value[..end].to_owned()));
        rest = &value[end..];
    }
    out
}

/// A statement that assigns to a part of a matrix (`mpc.bus(:, 3) = ...`),
/// if the file has one.
fn computed(text: &str) -> Option<String> {
    for line in text.lines() {
        let line = line.split('%').next().unwrap_or("").trim();
        let Some(open) = line.find('(') else { continue };
        let target = &line[..open];
        let is_field = target.contains('.')
            && target
                .chars()
                .all(|c| c.is_alphanumeric() || c == '_' || c == '.');
        let Some(close) = line[open..].find(')') else {
            continue;
        };
        let after = line[open + close + 1..].trim_start();
        if is_field && after.starts_with('=') && !after.starts_with("==") {
            return Some(line[..open + close + 1].to_owned());
        }
    }
    None
}

/// The rows of a matrix `[a b c; d e f]`.
fn rows(name: &str, value: &str) -> Result<Vec<Vec<f64>>, CaseError> {
    let inner = value.trim().trim_start_matches('[').trim_end_matches(']');
    let mut out = Vec::new();
    for line in inner.split([';', '\n']) {
        let tokens: Vec<&str> = line
            .split(|c: char| c.is_whitespace() || c == ',')
            .filter(|token| !token.is_empty())
            .collect();
        if tokens.is_empty() {
            continue;
        }
        let row: Option<Vec<f64>> = tokens.iter().map(|token| number(token)).collect();
        out.push(row.ok_or_else(|| CaseError::Malformed {
            matrix: name.to_owned(),
            problem: format!("row {} holds something that is not a number", out.len() + 1),
        })?);
    }
    Ok(out)
}

fn matrix(
    found: &HashMap<String, String>,
    name: &'static str,
    columns: usize,
) -> Result<Vec<Vec<f64>>, CaseError> {
    let rows = rows(name, found.get(name).ok_or(CaseError::Missing(name))?)?;
    if let Some(row) = rows.iter().position(|row| row.len() < columns) {
        return Err(CaseError::Malformed {
            matrix: name.to_owned(),
            problem: format!(
                "row {} has {} columns, fewer than the {columns} the case format has",
                row + 1,
                rows[row].len()
            ),
        });
    }
    Ok(rows)
}

/// Reads a network from the text of a MATPOWER case file.
pub fn read_str(text: &str) -> Result<(Network, CaseReport), CaseError> {
    if let Some(statement) = computed(text) {
        return Err(CaseError::Computed { statement });
    }
    let found: HashMap<String, String> = assignments(text).into_iter().collect();
    let base_mva = found
        .get("baseMVA")
        .and_then(|value| number(value.trim()))
        .filter(|base| *base > 0.0)
        .ok_or(CaseError::Missing("baseMVA"))?;
    let bus = matrix(&found, "bus", 10)?;
    let generators = matrix(&found, "gen", 8)?;
    let branch = matrix(&found, "branch", 11)?;

    let mut report = CaseReport {
        ignored: found
            .keys()
            .filter(|name| {
                !["baseMVA", "bus", "gen", "branch", "version", "dcline"].contains(&name.as_str())
            })
            .cloned()
            .collect(),
        dc_lines: match found.get("dcline") {
            Some(value) => rows("dcline", value)?.len(),
            None => 0,
        },
        ..CaseReport::default()
    };
    report.ignored.sort();

    let mut net = Network {
        f_hz: F_HZ,
        sn_mva: base_mva,
        ..Network::default()
    };
    // Buses, with their loads and shunts.
    let mut row_of: HashMap<i64, usize> = HashMap::new();
    for (row, values) in bus.iter().enumerate() {
        let number = values[0] as i64;
        row_of.insert(number, row);
        let kv = if values[9] > 0.0 { values[9] } else { 1.0 };
        net.buses.index.push(number);
        net.buses.name.push(None);
        net.buses.vn_kv.push(kv);
        net.buses.in_service.push(values[1] != 4.0);
        report.stored_vm_pu.push(values[7]);
        report.stored_va_degree.push(values[8]);
        if values[2] != 0.0 || values[3] != 0.0 {
            net.loads.index.push(net.loads.index.len() as i64);
            net.loads.bus.push(number);
            net.loads.p_mw.push(values[2]);
            net.loads.q_mvar.push(values[3]);
        }
        if values[4] != 0.0 || values[5] != 0.0 {
            // what the shunt takes at 1 p.u.: Gs, and Bs fed in
            net.shunts.index.push(net.shunts.index.len() as i64);
            net.shunts.bus.push(number);
            net.shunts.p_mw.push(values[4]);
            net.shunts.q_mvar.push(-values[5]);
            net.shunts.vn_kv.push(kv);
        }
    }
    let known = |matrix: &'static str, row: usize, value: f64| {
        let bus = value as i64;
        row_of
            .get(&bus)
            .map(|&position| (bus, position))
            .ok_or(CaseError::UnknownBus {
                matrix,
                row: row + 1,
                bus,
            })
    };

    // Generators. All of them at one bus hold the voltage MATPOWER holds
    // there: that of the last one in service.
    let mut voltage_at: HashMap<i64, f64> = HashMap::new();
    for (row, values) in generators.iter().enumerate() {
        let (number, _) = known("gen", row, values[0])?;
        if values[7] > 0.0 {
            voltage_at.insert(number, values[5]);
        }
    }
    let mut has_grid: HashMap<i64, bool> = HashMap::new();
    let limit = |value: f64| if value.is_finite() { value } else { f64::NAN };
    for (row, values) in generators.iter().enumerate() {
        let (number, position) = known("gen", row, values[0])?;
        let in_service = values[7] > 0.0;
        let vm = voltage_at.get(&number).copied().unwrap_or(values[5]);
        match bus[position][1] as i64 {
            3 if in_service && !has_grid.get(&number).copied().unwrap_or(false) => {
                has_grid.insert(number, true);
                net.ext_grids.index.push(net.ext_grids.index.len() as i64);
                net.ext_grids.bus.push(number);
                net.ext_grids.vm_pu.push(vm);
                net.ext_grids.va_degree.push(bus[position][8]);
            }
            2 | 3 => {
                net.gens.index.push(net.gens.index.len() as i64);
                net.gens.bus.push(number);
                net.gens.p_mw.push(values[1]);
                net.gens.vm_pu.push(vm);
                net.gens.min_q_mvar.push(limit(values[4]));
                net.gens.max_q_mvar.push(limit(values[3]));
                net.gens.in_service.push(in_service);
            }
            _ => {
                net.sgens.index.push(net.sgens.index.len() as i64);
                net.sgens.bus.push(number);
                net.sgens.p_mw.push(values[1]);
                net.sgens.q_mvar.push(values[2]);
                net.sgens.in_service.push(in_service);
            }
        }
    }
    // A reference bus without a generator in service still holds its voltage.
    for values in &bus {
        let number = values[0] as i64;
        if values[1] == 3.0 && !has_grid.contains_key(&number) {
            net.ext_grids.index.push(net.ext_grids.index.len() as i64);
            net.ext_grids.bus.push(number);
            net.ext_grids.vm_pu.push(values[7]);
            net.ext_grids.va_degree.push(values[8]);
        }
    }

    // Branches.
    for (row, values) in branch.iter().enumerate() {
        let (from, from_position) = known("branch", row, values[0])?;
        let (to, to_position) = known("branch", row, values[1])?;
        let (r, x, b) = (values[2], values[3], values[4]);
        let (ratio, shift) = (values[8], values[9]);
        let in_service = values[10] > 0.0;
        let kv = net.buses.vn_kv[from_position];
        let plain = ratio == 0.0 && shift == 0.0 && kv == net.buses.vn_kv[to_position];
        if plain {
            let base_z = kv * kv / base_mva;
            let rate = values[5];
            net.lines.index.push(net.lines.index.len() as i64);
            net.lines.from_bus.push(from);
            net.lines.to_bus.push(to);
            net.lines.length_km.push(1.0);
            net.lines.r_ohm_per_km.push(r * base_z);
            net.lines.x_ohm_per_km.push(x * base_z);
            net.lines
                .c_nf_per_km
                .push(b / (2.0 * PI * F_HZ * base_z) * 1e9);
            net.lines.max_i_ka.push(if rate > 0.0 {
                rate / (3.0_f64.sqrt() * kv)
            } else {
                f64::NAN
            });
            net.lines.in_service.push(in_service);
        } else {
            // MATPOWER's branch: an ideal transformer of ratio `tau` and
            // shift `theta` at the from-side, then a pi section. Its four
            // admittances, as an impedance element holds them.
            let tau = if ratio == 0.0 { 1.0 } else { ratio };
            let theta = shift.to_radians();
            let (re, im) = {
                let d = r * r + x * x;
                (r / d, -x / d)
            }; // 1 / (r + jx)
            let half = b / 2.0;
            // Yft = -ys / (tau e^{-j theta}), Ytf = -ys / (tau e^{j theta})
            let rotate = |(a, c): (f64, f64), angle: f64| {
                let (sin, cos) = angle.sin_cos();
                (a * cos - c * sin, a * sin + c * cos)
            };
            let y_ft = rotate((-re / tau, -im / tau), theta);
            let y_tf = rotate((-re / tau, -im / tau), -theta);
            let y_ff = (re / (tau * tau), (im + half) / (tau * tau));
            let y_tt = (re, im + half);
            let inverse = |(a, c): (f64, f64)| {
                let d = a * a + c * c;
                (a / d, -c / d)
            };
            let z_from = inverse((-y_ft.0, -y_ft.1));
            let z_to = inverse((-y_tf.0, -y_tf.1));
            report.branches_as_impedances += 1;
            let t = &mut net.impedances;
            t.index.push(t.index.len() as i64);
            t.from_bus.push(from);
            t.to_bus.push(to);
            t.rft_pu.push(z_from.0);
            t.xft_pu.push(z_from.1);
            t.rtf_pu.push(z_to.0);
            t.xtf_pu.push(z_to.1);
            t.gf_pu.push(y_ff.0 + y_ft.0);
            t.bf_pu.push(y_ff.1 + y_ft.1);
            t.gt_pu.push(y_tt.0 + y_tf.0);
            t.bt_pu.push(y_tt.1 + y_tf.1);
            t.sn_mva.push(base_mva);
            t.in_service.push(in_service);
        }
    }
    fill(&mut net.buses);
    fill(&mut net.loads);
    fill(&mut net.shunts);
    fill(&mut net.gens);
    fill(&mut net.sgens);
    fill(&mut net.ext_grids);
    fill(&mut net.lines);
    fill(&mut net.impedances);
    net.validate().map_err(CaseError::Invalid)?;
    Ok((net, report))
}

/// Gives every column that was not written its default.
fn fill<T: Table>(table: &mut T) {
    let rows = table.len();
    for spec in T::COLUMNS {
        if table
            .column(spec.name)
            .is_some_and(|column| column.len() != rows)
        {
            let column = spec
                .fill
                .column(rows)
                .expect("the reader writes every column that has no default");
            table
                .set_column(spec.name, column)
                .expect("a column built from the table's own description fits the table");
        }
    }
}

// The tables are named for the compile-time check that the reader writes
// every required column of each.
#[allow(dead_code)]
type Written = (Bus, Load, Shunt, Gen, Sgen, ExtGrid, Line, Impedance);

#[cfg(test)]
mod tests {
    use super::*;

    /// Four buses: a reference, a generator, two loads; a line with
    /// charging, a line between them, and a transformer with a ratio, a
    /// shift and charging. Written for this test.
    const CASE: &str = "function mpc = four
mpc.version = '2';
mpc.baseMVA = 100;   % MVA
%% bus_i type Pd Qd Gs Bs area Vm Va baseKV zone Vmax Vmin
mpc.bus = [
	1	3	0	0	0	0	1	1.02	2.5	230	1	1.1	0.9;
	2	2	20	5	0	0	1	1.01	0	230	1	1.1	0.9;
	3	1	90	30	2	-15	1	1	0	230	1	1.1	0.9;
	4, 1, 40, 10, 0, 0, 1, 1, 0, 110, 1, 1.1, 0.9
];
mpc.gen = [
	1	0	0	300	-300	1.02	100	1	250	10;
	2	80	0	Inf	-Inf	1.01	100	1	250	10;
	2	10	0	50	-50	1.03	100	0	250	10;
	4	5	1	50	-50	1.0	100	1	250	10;
];
mpc.branch = [
	1	2	0.01	0.08	0.20	250	0	0	0	0	1;
	2	3	0.02	0.10	0.10	0	0	0	0	0	1;
	1	3	0.02	0.12	0.10	0	0	0	0	0	0;
	3	4	0.005	0.06	0.04	0	0	0	0.97	-3	1;
];
mpc.gencost = [ 2 0 0 2 1 0 ];
";

    #[test]
    fn a_case_becomes_the_tables_of_the_model() {
        let (net, report) = read_str(CASE).unwrap();
        assert_eq!((net.sn_mva, net.f_hz), (100.0, 50.0));
        assert_eq!(net.buses.index, [1, 2, 3, 4]);
        assert_eq!(net.buses.vn_kv, [230.0, 230.0, 230.0, 110.0]);
        assert_eq!(
            (net.loads.bus.clone(), net.loads.p_mw.clone()),
            (vec![2, 3, 4], vec![20.0, 90.0, 40.0])
        );
        // Gs is taken, Bs is fed in
        assert_eq!(
            (net.shunts.bus[0], net.shunts.p_mw[0], net.shunts.q_mvar[0]),
            (3, 2.0, 15.0)
        );
        // the reference generator is an external grid at the bus's angle
        assert_eq!(
            (
                net.ext_grids.bus[0],
                net.ext_grids.vm_pu[0],
                net.ext_grids.va_degree[0]
            ),
            (1, 1.02, 2.5)
        );
        // two generators at bus 2, one out of service; no limits where MATPOWER has Inf
        assert_eq!(net.gens.bus, [2, 2]);
        assert_eq!(net.gens.in_service, [true, false]);
        assert_eq!(net.gens.vm_pu, [1.01, 1.01]);
        assert!(net.gens.max_q_mvar[0].is_nan() && net.gens.max_q_mvar[1] == 50.0);
        // a generator at a PQ bus feeds in what it is scheduled to
        assert_eq!(
            (net.sgens.bus[0], net.sgens.p_mw[0], net.sgens.q_mvar[0]),
            (4, 5.0, 1.0)
        );
        // three lines, one out of service; the branch with a ratio is an impedance
        assert_eq!(net.lines.in_service, [true, true, false]);
        assert_eq!(report.branches_as_impedances, 1);
        assert_eq!(
            (net.impedances.from_bus[0], net.impedances.to_bus[0]),
            (3, 4)
        );
        assert_eq!(report.ignored, ["gencost"]);
        assert_eq!(report.stored_vm_pu, [1.02, 1.01, 1.0, 1.0]);

        // a line in ohm and nF on its own base gives the per-unit values back
        let base_z = 230.0 * 230.0 / 100.0;
        assert!((net.lines.r_ohm_per_km[0] / base_z - 0.01).abs() < 1e-15);
        let b = 2.0 * PI * 50.0 * net.lines.c_nf_per_km[0] * 1e-9 * base_z;
        assert!((b - 0.20).abs() < 1e-12);
        assert!((net.lines.max_i_ka[0] - 250.0 / (3.0_f64.sqrt() * 230.0)).abs() < 1e-12);
    }

    #[test]
    fn what_is_not_a_static_case_is_refused() {
        let message = |text: &str| read_str(text).unwrap_err().to_string();
        assert_eq!(message("x = 1;"), "not a MATPOWER case: it has no baseMVA");
        assert_eq!(
            message("mpc.baseMVA = 100;\nmpc.bus = [1 3 0 0 0 0 1 1 0 230 1 1.1 0.9];"),
            "not a MATPOWER case: it has no gen"
        );
        assert_eq!(
            message(&CASE.replace("\t3\t4\t0.005", "\t3\t7\t0.005")),
            "row 4 of branch refers to bus 7, which is not in the bus matrix"
        );
        assert_eq!(
            message(&CASE.replace("1.02\t2.5", "one\t2.5")),
            "matrix bus is malformed: row 1 holds something that is not a number"
        );
        assert_eq!(
            message(&format!(
                "{CASE}\nmpc.bus(:, [3 4]) = mpc.bus(:, [3 4]) / 1e3;"
            )),
            "the case file computes its data (`mpc.bus(:, [3 4]) ...`); this reader takes matrices as \
             they are written and does not run statements. Load the case in MATPOWER and save it"
        );
    }
}

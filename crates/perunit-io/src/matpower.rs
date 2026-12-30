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
//! - a branch without a ratio (none, or exactly 1) or a shift between buses
//!   of one voltage becomes a line; any other branch becomes an impedance
//!   element whose four per-unit values are exactly the branch's
//!   admittances, ratio, shift and charging included. An impedance element
//!   has no rating, so the loading of those branches is not in the results
//!   ([`CaseReport::ratings_dropped`]). (pandapower's library copies of
//!   MATPOWER cases use transformer elements there and do not reproduce
//!   MATPOWER's model in all cases; see `experiments/diagnostics`.)
//!
//! Bus types are MATPOWER's (`bustypes`): a bus holds its voltage only with
//! a generator in service, and if no reference bus is left, the first bus
//! that holds its voltage is one. The voltage setpoint of a generator at a
//! load bus is not used, and a generator or a branch at an isolated bus is
//! out with it (`ext2int`).
//!
//! Only data that is written out is read: a file that computes a matrix
//! that is read (`mpc.branch(:, 3) = ...`, `[...] / 10`, a call) is refused,
//! and so is one that gives it where it need not be run: in a block (`if 0`
//! to `end`), after a `return`, in a second function.
//! MATPOWER itself was not run for any of this; "as MATPOWER does" is by its
//! documentation and source.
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
    /// How many of those had a rating (`rateA`): an impedance element has
    /// none, so their loading is not in the results.
    pub ratings_dropped: usize,
    /// Buses stored as holding their voltage (type 2 or 3) that have no
    /// generator in service and are read as load buses, as MATPOWER does.
    pub without_generator: Vec<i64>,
    /// The bus made the reference because no bus with a generator in
    /// service is stored as one: the first that holds its voltage, as in
    /// MATPOWER.
    pub reference_chosen: Option<i64>,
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
    /// The file is a function that returns the matrices one by one, which is
    /// version 1 of the case format.
    Version1,
    /// The file changes its matrices with statements after writing them
    /// (unit conversions, say). Only what is written out is read here, so
    /// the network would not be the case.
    Computed {
        /// The statement, as far as it was recognised.
        statement: String,
    },
    /// The file gives data in a part that is run under a condition, or not
    /// at all. Which data the case has is not known without running it.
    Conditional {
        /// What is given there.
        field: String,
        /// The statement that begins that part.
        after: String,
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
            CaseError::Version1 => write!(
                f,
                "a MATPOWER case of format version 1, which this reader does not read: load it in \
                 MATPOWER and save it (savecase writes version 2)"
            ),
            CaseError::Computed { statement } => write!(
                f,
                "the case file computes its data (`{statement}`); this reader takes matrices as \
                 they are written and does not run statements. Load the case in MATPOWER and save it"
            ),
            CaseError::Conditional { field, after } => write!(
                f,
                "the case file gives {field} where it need not be run (after `{after}`); this \
                 reader does not run statements. Load the case in MATPOWER and save it"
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

/// A number as MATPOWER or a person writes it: the exponent may have
/// Fortran's `d` for its `e`.
fn number(token: &str) -> Option<f64> {
    match token.to_ascii_lowercase().as_str() {
        "inf" | "+inf" => Some(f64::INFINITY),
        "-inf" => Some(f64::NEG_INFINITY),
        "nan" => Some(f64::NAN),
        lower => lower.replace('d', "e").parse().ok(),
    }
}

/// The text of a case file without comments (to the end of a line after
/// `%`, and blocks between lines `%{` and `%}`, which may hold others; in
/// Octave also with `#`), with lines continued by `...` joined and every
/// string emptied, so that what is left can be split at brackets and
/// semicolons.
fn code(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut blocks = 0usize;
    for line in text.lines() {
        match line.trim() {
            "%{" | "#{" => {
                blocks += 1;
                continue;
            }
            "%}" | "#}" if blocks > 0 => {
                blocks -= 1;
                continue;
            }
            _ if blocks > 0 => continue,
            _ => {}
        }
        let chars: Vec<char> = line.chars().collect();
        let mut continued = false;
        let mut k = 0;
        while k < chars.len() {
            match chars[k] {
                '%' | '#' => break,
                '.' if chars[k..].starts_with(&['.', '.', '.']) => {
                    continued = true;
                    break;
                }
                '\'' => {
                    // after a name, a bracket or another quote it transposes
                    let transposes = out
                        .chars()
                        .next_back()
                        .is_some_and(|c| c.is_alphanumeric() || "_])}'.".contains(c));
                    out.push('\'');
                    if !transposes {
                        k += 1;
                        while k < chars.len() {
                            if chars[k] == '\'' {
                                if chars.get(k + 1) == Some(&'\'') {
                                    k += 1; // a quote written inside the string
                                } else {
                                    break;
                                }
                            }
                            k += 1;
                        }
                        out.push('\'');
                    }
                }
                '"' => {
                    // a quote inside is written twice or after a backslash
                    k += 1;
                    while k < chars.len() {
                        match chars[k] {
                            '\\' => k += 1,
                            '"' if chars.get(k + 1) == Some(&'"') => k += 1,
                            '"' => break,
                            _ => {}
                        }
                        k += 1;
                    }
                    out.push_str("\"\"");
                }
                c => out.push(c),
            }
            k += 1;
        }
        out.push(if continued { ' ' } else { '\n' });
    }
    out
}

/// The statements of `code`: split where a semicolon, a comma or the end of
/// a line stands outside every bracket.
fn statements(code: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let (mut depth, mut start) = (0usize, 0);
    for (at, c) in code.char_indices() {
        match c {
            '[' | '{' | '(' => depth += 1,
            ']' | '}' | ')' => depth = depth.saturating_sub(1),
            ';' | ',' | '\n' if depth == 0 => {
                out.push(code[start..at].trim());
                start = at + 1;
            }
            _ => {}
        }
    }
    out.push(code[start..].trim());
    out.retain(|statement| !statement.is_empty());
    out
}

/// Where a statement assigns: the position of its `=`, if it has one that
/// is not part of a comparison and not inside brackets.
fn assignment(statement: &str) -> Option<usize> {
    let bytes = statement.as_bytes();
    let mut depth = 0usize;
    for (at, &c) in bytes.iter().enumerate() {
        match c {
            b'[' | b'{' | b'(' => depth += 1,
            b']' | b'}' | b')' => depth = depth.saturating_sub(1),
            b'=' if depth == 0 => {
                let before = at.checked_sub(1).map(|k| bytes[k]);
                let after = bytes.get(at + 1).copied();
                if after != Some(b'=') && !matches!(before, Some(b'=' | b'<' | b'>' | b'~')) {
                    return Some(at);
                }
            }
            _ => {}
        }
    }
    None
}

/// The names in a statement: runs of letters, digits and underscores, but
/// not those behind a dot, which are fields.
fn words(statement: &str) -> impl Iterator<Item = &str> {
    let part = |c: char| c.is_alphanumeric() || c == '_';
    let start = move |&(at, c): &(usize, char)| {
        part(c) && !statement[..at].ends_with(|before: char| part(before) || before == '.')
    };
    statement.char_indices().filter(start).map(move |(at, _)| {
        let rest = &statement[at..];
        &rest[..rest.find(|c| !part(c)).unwrap_or(rest.len())]
    })
}

/// Whether a word begins a statement that holds others.
fn is_keyword(word: &str) -> bool {
    let of_loops = matches!(word, "for" | "parfor" | "while");
    let of_choices = matches!(
        word,
        "if" | "elseif" | "else" | "switch" | "case" | "otherwise"
    );
    of_loops || of_choices || matches!(word, "try" | "catch")
}

/// A statement on one line.
fn on_one_line(statement: &str) -> String {
    statement.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Where a file is, statement by statement: whether what stands there is run
/// whenever the case is loaded.
#[derive(Debug, Default)]
struct Place {
    /// The statements that began the blocks around it.
    blocks: Vec<String>,
    /// Whether a function has begun.
    in_a_function: bool,
    /// What has ended the function that returns the case, or can have: its
    /// `end`, a `return`, another function.
    ended_by: Option<String>,
}

impl Place {
    /// Goes on with the next statement.
    fn go_on(&mut self, statement: &str) {
        // `x(end)` ends nothing
        let mut depth = 0usize;
        let outside: String = statement
            .chars()
            .map(|c| {
                match c {
                    '[' | '{' | '(' => depth += 1,
                    ']' | '}' | ')' => depth = depth.saturating_sub(1),
                    _ if depth == 0 => return c,
                    _ => {}
                }
                ' '
            })
            .collect();
        for word in words(&outside) {
            let ends_the_function = match word {
                "if" | "for" | "parfor" | "while" | "switch" | "try" => {
                    self.blocks.push(on_one_line(statement));
                    false
                }
                // the longer ones are Octave's
                "end" | "endif" | "endfor" | "endparfor" | "endwhile" | "endswitch"
                | "end_try_catch" | "endfunction" => self.blocks.pop().is_none(),
                "return" => true,
                "function" => std::mem::replace(&mut self.in_a_function, true),
                _ => false,
            };
            if ends_the_function && self.ended_by.is_none() {
                self.ended_by = Some(on_one_line(statement));
            }
        }
    }

    /// The statement after which what stands here need not be run.
    fn need_not_be_run_after(&self) -> Option<&String> {
        self.blocks.last().or(self.ended_by.as_ref())
    }
}

/// The fields of the case that this reader reads.
const READ: [&str; 5] = ["baseMVA", "bus", "gen", "branch", "dcline"];

/// The fields the case struct is given, `name = value`, and the names of
/// those that are not read. Only what is written out as a number or as a
/// matrix of numbers counts as data: a statement that gives a field that is
/// read any other value, or changes a part of it, makes the file one that
/// computes its data. What gives such a field where it need not be run
/// ([`Place`]) is no data either.
fn fields(text: &str) -> Result<(HashMap<String, String>, Vec<String>), CaseError> {
    let code = code(text);
    let statements = statements(&code);
    // `function [baseMVA, bus, gen, branch] = case9`
    let returns_matrices = |statement: &&str| {
        statement
            .strip_prefix("function")
            .is_some_and(|rest| rest.trim_start().starts_with('[') && rest.contains("baseMVA"))
    };
    if statements.iter().any(returns_matrices) {
        return Err(CaseError::Version1);
    }
    // `function mpc = case9`: the case is what the function returns
    let variable = statements
        .iter()
        .find_map(|statement| {
            let rest = statement.strip_prefix("function")?;
            let name = rest[..assignment(rest)?].trim();
            (!name.is_empty() && name.chars().all(|c| c.is_alphanumeric() || c == '_'))
                .then_some(name)
        })
        .unwrap_or("mpc");
    let is_name =
        |text: &str| !text.is_empty() && text.chars().all(|c| c.is_alphanumeric() || c == '_');
    // of an assignment what is assigned to
    let computed = |target: &str| CaseError::Computed {
        statement: format!("{} = ...", on_one_line(target)),
    };
    let mut found = HashMap::new();
    let mut ignored = Vec::new();
    let mut place = Place::default();
    for statement in statements {
        place.go_on(statement);
        if statement.starts_with("function") {
            continue;
        }
        // what it says is not known before it is run
        if words(statement).any(|word| matches!(word, "eval" | "evalc" | "evalin" | "assignin")) {
            return Err(CaseError::Computed {
                statement: on_one_line(statement),
            });
        }
        let Some(at) = assignment(statement) else {
            continue;
        };
        let (target, value) = (statement[..at].trim(), statement[at + 1..].trim());
        let of_the_case = |text: &str| words(text).any(|word| word == variable);
        // `[mpc.bus(:, 3), mpc.bus(:, 4)] = deal(...)`, `if (x) mpc.bus = ...`,
        // `for k = 1:3 mpc.bus(k, 3) = 0`
        let compound = target.starts_with('[') || words(target).next().is_some_and(is_keyword);
        let second = assignment(value).is_some_and(|at| of_the_case(&value[..at]));
        // `mpc = loadcase(...)`, `mpc(1).bus = ...`, `mpc.('bus') = ...`
        let whole = target.strip_prefix(variable).is_some_and(|rest| {
            let rest = rest.trim_start();
            let field = rest.strip_prefix('.').map(str::trim_start);
            rest.is_empty() || field.unwrap_or(rest).starts_with('(')
        });
        if whole || second || compound && of_the_case(target) {
            return Err(computed(target));
        }
        let Some(field) = target
            .strip_prefix(variable)
            .and_then(|rest| rest.strip_prefix('.'))
        else {
            continue; // another variable: using it for data would show below
        };
        let name: String = field
            .chars()
            .take_while(|c| c.is_alphanumeric() || *c == '_')
            .collect();
        if !READ.contains(&name.as_str()) {
            if name != "version" && !ignored.contains(&name) {
                ignored.push(name);
            }
            continue;
        }
        // a part of a field (`mpc.bus(:, 3)`), or a value that is not
        // written out (`[...] / 10`, a variable, a call)
        let written_out = if name == "baseMVA" {
            number(value).is_some()
        } else {
            value.starts_with('[')
                && value.ends_with(']')
                && !value[1..value.len() - 1].contains(['[', ']', '('])
                && !value
                    .split(|c: char| !(c.is_alphanumeric() || c == '_' || c == '.'))
                    .any(|token| token == variable || token.starts_with(&format!("{variable}.")))
        };
        if !is_name(field) || !written_out {
            return Err(computed(target));
        }
        if let Some(after) = place.need_not_be_run_after() {
            return Err(CaseError::Conditional {
                field: target.to_owned(),
                after: after.clone(),
            });
        }
        found.insert(name, value.to_owned());
    }
    ignored.sort();
    Ok((found, ignored))
}

/// A bus number: MATPOWER's are whole numbers.
fn bus_number(matrix: &'static str, row: usize, value: f64) -> Result<i64, CaseError> {
    if value.fract() == 0.0 && value.abs() < 9e15 {
        Ok(value as i64)
    } else {
        Err(CaseError::Malformed {
            matrix: matrix.to_owned(),
            problem: format!(
                "row {} has the bus number {value}, which is not a whole number",
                row + 1
            ),
        })
    }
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
    let (found, ignored) = fields(text)?;
    let base_mva = found
        .get("baseMVA")
        .and_then(|value| number(value.trim()))
        .filter(|base| *base > 0.0)
        .ok_or(CaseError::Missing("baseMVA"))?;
    let bus = matrix(&found, "bus", 10)?;
    let generators = matrix(&found, "gen", 8)?;
    let branch = matrix(&found, "branch", 11)?;

    let mut report = CaseReport {
        ignored,
        dc_lines: match found.get("dcline") {
            Some(value) => rows("dcline", value)?.len(),
            None => 0,
        },
        ..CaseReport::default()
    };

    let mut net = Network {
        f_hz: F_HZ,
        sn_mva: base_mva,
        ..Network::default()
    };
    // Buses, with their loads and shunts.
    let mut row_of: HashMap<i64, usize> = HashMap::new();
    for (row, values) in bus.iter().enumerate() {
        let number = bus_number("bus", row, values[0])?;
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
        let bus = bus_number(matrix, row, value)?;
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
    // The type of every bus as MATPOWER's `bustypes` sees it: a bus holds
    // its voltage only with a generator in service, and without a reference
    // bus the first that holds its voltage becomes one.
    let mut kind: Vec<i64> = bus.iter().map(|values| values[1] as i64).collect();
    for (position, values) in bus.iter().enumerate() {
        let number = values[0] as i64;
        if matches!(kind[position], 2 | 3) && !voltage_at.contains_key(&number) {
            kind[position] = 1;
            report.without_generator.push(number);
        }
    }
    let first_holding = kind.iter().position(|&kind| kind == 2);
    if let (false, Some(position)) = (kind.contains(&3), first_holding) {
        kind[position] = 3;
        report.reference_chosen = Some(bus[position][0] as i64);
    }
    let mut has_grid: HashMap<i64, bool> = HashMap::new();
    let limit = |value: f64| if value.is_finite() { value } else { f64::NAN };
    for (row, values) in generators.iter().enumerate() {
        let (number, position) = known("gen", row, values[0])?;
        let in_service = values[7] > 0.0;
        let vm = voltage_at.get(&number).copied().unwrap_or(values[5]);
        match kind[position] {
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
    // Branches.
    for (row, values) in branch.iter().enumerate() {
        let (from, from_position) = known("branch", row, values[0])?;
        let (to, to_position) = known("branch", row, values[1])?;
        let (r, x, b) = (values[2], values[3], values[4]);
        let (ratio, shift) = (values[8], values[9]);
        // out with either of its buses, not open at that end
        let in_service = values[10] > 0.0
            && net.buses.in_service[from_position]
            && net.buses.in_service[to_position];
        let kv = net.buses.vn_kv[from_position];
        // a ratio of exactly 1 is no ratio
        let plain =
            (ratio == 0.0 || ratio == 1.0) && shift == 0.0 && kv == net.buses.vn_kv[to_position];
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
            if values[5] > 0.0 {
                report.ratings_dropped += 1;
            }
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
        assert_eq!(number("1d5"), Some(1e5));
        for token in ["d5", "1dd5", "0x1d", "1d", "", "d", "one"] {
            assert_eq!(number(token), None, "{token}");
        }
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
            "the case file computes its data (`mpc.bus(:, [3 4]) = ...`); this reader takes matrices as \
             they are written and does not run statements. Load the case in MATPOWER and save it"
        );
    }

    #[test]
    fn only_what_is_written_out_for_the_case_is_data() {
        let (expected, _) = read_str(CASE).unwrap();
        let same = |text: &str| {
            let (net, report) = read_str(text).unwrap();
            // as text: a limit that is not given is NaN, which equals nothing
            assert_eq!(format!("{net:?}"), format!("{expected:?}"), "{text}");
            report
        };
        // a block comment, even one that looks like data
        same(&format!(
            "{CASE}%{{\nmpc.baseMVA = 1000;\nmpc.gen = [ 1 10 0 9 -9 1.07 100 1 9 0 ];\n%}}\n"
        ));
        // fields of other structs and fields within fields
        let report = same(&format!(
            "{CASE}opt.bus = [1 2 3];\nmpc.reserves.gen = [ 3 55 0 9 -9 1.2 100 1 9 0 ];\n"
        ));
        assert_eq!(report.ignored, ["gencost", "reserves"]);
        // a statement without a semicolon ends with its line
        same(&CASE.replace("mpc.baseMVA = 100;", "mpc.baseMVA = 100"));
        // a row continued on the next line
        same(&CASE.replace("1\t1.02\t2.5\t230", "1\t1.02 ...\n\t2.5\t230"));
        // text with what would end a matrix or start a comment
        same(&format!(
            "{CASE}mpc.bus_name = {{ 'a]'; 'b;%'; 'c''d'; 'e' }};\n"
        ));
        // another name for the case
        same(&CASE.replace("mpc", "c"));
        // blocks of comments within blocks of comments
        same(&format!(
            "{CASE}%{{\nmpc.baseMVA = 1;\n  %{{\nmpc.baseMVA = 2;\n%}}\nmpc.baseMVA = 3;\n%}}\n"
        ));
        // Octave: comments after #, also as blocks, and text in double quotes
        same(&CASE.replace("2.5\t230\t1\t1.1\t0.9;", "2.5\t230\t1\t1.1\t0.9; # ] slack"));
        same(&format!("{CASE}#{{\nmpc.baseMVA = 1;\n#}}\n"));
        same(&format!(
            "note = \"a [ and 'b\"\"; # \\\" %\";\n{CASE}mpc.bus_name = {{ \"a]\"; \"b;%\" }};\n"
        ));
        // exponents as Fortran writes them
        same(&CASE.replace("0.01\t0.08", "1D-2\t+8.0d-02"));

        let message = |text: &str| read_str(text).unwrap_err().to_string();
        assert!(
            message("function [baseMVA, bus, gen, branch] = case9\nbaseMVA = 100;\n")
                .starts_with("a MATPOWER case of format version 1")
        );
        for (text, target) in [
            (
                CASE.replace("];\nmpc.gencost", "] / 10;\nmpc.gencost"),
                "mpc.branch",
            ),
            (format!("{CASE}mpc.gen = [mpc.gen; mpc.gen];\n"), "mpc.gen"),
            (format!("{CASE}mpc.baseMVA = 2 * 50;\n"), "mpc.baseMVA"),
            (format!("{CASE}mpc = scale(mpc);\n"), "mpc"),
            (
                format!("{CASE}[mpc.bus(:, 3), mpc.bus(:, 4)] = deal(mpc.bus(:, 3) / 1e3, 0);\n"),
                "[mpc.bus(:, 3), mpc.bus(:, 4)]",
            ),
            (format!("{CASE}mpc.('bus')(2, 3) = 0;\n"), "mpc.('')(2, 3)"),
            (format!("{CASE}mpc(1).bus(2, 3) = 0;\n"), "mpc(1).bus(2, 3)"),
            (
                format!("{CASE}x = 1, mpc.bus(2, 3) = x;\n"),
                "mpc.bus(2, 3)",
            ),
            (
                format!("{CASE}if (true) mpc.bus(2, 3) = 0; end\n"),
                "if (true) mpc.bus(2, 3)",
            ),
            (
                format!("{CASE}for k = 1:3 mpc.bus(k, 3) = 0; end\n"),
                "for k",
            ),
        ] {
            assert!(
                message(&text).starts_with(&format!(
                    "the case file computes its data (`{target} = ...`)"
                )),
                "{}",
                message(&text)
            );
        }
        // what a statement does that is itself text cannot be known
        assert_eq!(
            message(&format!("{CASE}eval('mpc.bus(2, 3) = 0;');\n")),
            "the case file computes its data (`eval('')`); this reader takes matrices as they are written and does not \
             run statements. Load the case in MATPOWER and save it"
        );
        // several targets that are not the case, and names that end like it
        same(&format!(
            "[PQ, PV] = deal(1, 2);\nmympc.bus = 3;\n{CASE}x(mpc.baseMVA) = 1; if x, y = 2; end\n"
        ));
        assert_eq!(
            message(&CASE.replace("\t4, 1, 40", "\t4.7, 1, 40")),
            "matrix bus is malformed: row 4 has the bus number 4.7, which is not a whole number"
        );
    }

    #[test]
    fn what_need_not_be_run_is_not_read() {
        let refused = |text: String, field: &str, after: &str| {
            let said = read_str(&text).unwrap_err().to_string();
            let start =
                format!("the case file gives {field} where it need not be run (after `{after}`)");
            assert!(said.starts_with(&start), "{said}");
        };
        let base = "mpc.baseMVA = 1000;";
        // how a part of a program is switched off, and other blocks
        for (part, after) in [
            (format!("if 0\n  {base}\nend"), "if 0"),
            (format!("if false, {base} end"), "if false"),
            (format!("if 1\n  y = 1;\nelse\n  {base}\nend"), "if 1"),
            (
                format!("while (x(end) > 1) % old\n{base}\nend"),
                "while (x(end) > 1)",
            ),
            (
                format!("for k = 1:2\n if k == 1\n x = 1;\n end\n {base}\nend"),
                "for k = 1:2",
            ),
            (format!("switch x\ncase 1\n {base}\nend"), "switch x"),
            (format!("try\n {base}\ncatch\nend"), "try"),
            // after the end of the function, or what can be it
            (format!("return;\n{base}"), "return"),
            (format!("if nargin, return, end\n{base}"), "return"),
            (format!("end\n\nfunction mpc = unused\n{base}\nend"), "end"),
            (
                format!("function mpc = unused\n{base}"),
                "function mpc = unused",
            ),
        ] {
            refused(format!("{CASE}{part}\n"), "mpc.baseMVA", after);
        }
        let branch = CASE.find("mpc.branch").unwrap();
        refused(
            format!("{}if x\n{}end\n", &CASE[..branch], &CASE[branch..]),
            "mpc.branch",
            "if x",
        );

        // blocks that are over, and words that begin or end none
        let expected = format!("{:?}", read_str(CASE).unwrap());
        for text in [
            format!("if 0, x = 1; end\n{CASE}"),
            format!("if nargin > 1\n for k = 1:3\n  x(end) = k;\n end\nend\n{CASE}"),
            format!("while x\n try, y = 1; catch, y = 2; end_try_catch\nendwhile\n{CASE}"),
            format!("s.if = 1; s.end = 'end if'; y = x(end);\n{CASE}"),
            format!("{CASE}end\n"),
            format!("{CASE}if x\n z = 1;\nend\nendfunction\nfunction y = other(x)\ny = 1;\nend\n"),
        ] {
            // as text: a limit that is not given is NaN, which equals nothing
            assert_eq!(
                format!("{:?}", read_str(&text).unwrap()),
                expected,
                "{text}"
            );
        }
    }

    #[test]
    fn bus_types_are_those_matpower_works_out() {
        // the generator at the reference bus is out: the bus takes no part
        // in holding voltages, and the first bus that does is the reference
        let text = CASE.replace(
            "1\t0\t0\t300\t-300\t1.02\t100\t1",
            "1\t0\t0\t300\t-300\t1.02\t100\t0",
        );
        let (net, report) = read_str(&text).unwrap();
        assert_eq!(report.without_generator, [1]);
        assert_eq!(report.reference_chosen, Some(2));
        assert_eq!(net.ext_grids.bus, [2]);
        assert_eq!(
            (net.ext_grids.vm_pu[0], net.ext_grids.va_degree[0]),
            (1.01, 0.0)
        );
        // the generators at bus 1 feed in what they are scheduled to
        assert!(net.sgens.bus.contains(&1));

        // no bus is stored as the reference
        let text = CASE.replace("1\t3\t0\t0\t0\t0\t1\t1.02", "1\t2\t0\t0\t0\t0\t1\t1.02");
        let (net, report) = read_str(&text).unwrap();
        assert!(report.without_generator.is_empty());
        assert_eq!(report.reference_chosen, Some(1));
        assert_eq!(net.ext_grids.bus, [1]);

        let (_, report) = read_str(CASE).unwrap();
        assert_eq!((report.reference_chosen, report.ratings_dropped), (None, 0));
    }

    #[test]
    fn a_ratio_of_one_is_no_ratio() {
        let text = CASE.replace("0.04\t0\t0\t0\t0.97\t-3\t1", "0.04\t70\t0\t0\t1\t0\t1");
        // between 230 and 110 kV it is an impedance all the same, and its rating is lost
        let (_, report) = read_str(&text).unwrap();
        assert_eq!(
            (report.branches_as_impedances, report.ratings_dropped),
            (1, 1)
        );
        let (net, report) = read_str(&text.replace(", 110,", ", 230,")).unwrap();
        assert_eq!(report.branches_as_impedances, 0);
        assert_eq!(net.lines.len(), 4);
    }
}

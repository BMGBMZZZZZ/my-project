//! pandapower's JSON format, as written by `pandapower.to_json`.
//!
//! The file is one JSON object. Its tables are pandas data frames, each
//! stored as a *string* that holds another JSON document
//! (`{"columns": [...], "index": [...], "data": [[...], ...]}`, pandas'
//! `orient="split"`), next to a few scalars such as `f_hz` and `sn_mva`.
//!
//! The format is specified nowhere but in pandapower's code and changes with
//! its format version. This reader accepts format version 3 (pandapower 3.x)
//! and says so when it meets another.
//!
//! What is read: the columns that `perunit-model` has, of the tables it has.
//! What is not read is reported, not hidden: see [`LoadReport`].

use std::fmt;
use std::path::{Path, PathBuf};

use perunit_model::{
    Bus, Column, ColumnKind, ColumnSpec, Converter, Dcline, Earthing, ExtGrid, Fill, Gen,
    Impedance, Line, Load, Motor, Network, Sgen, Shunt, ShuntCharacteristic, Storage, Switch,
    Table, TableError, Trafo, Trafo3w, TrafoCharacteristic, Ward, Xward,
};
use serde_json::{Map, Value};

/// The major format version this reader understands.
pub const FORMAT_MAJOR: u64 = 3;

/// Element tables that pandapower's power flow reads and perunit does not
/// model yet. Rows in one of them change the result, so they are reported.
pub const NOT_MODELLED: &[&str] = &[
    "asymmetric_load",
    "asymmetric_sgen",
    "svc",
    "tcsc",
    "ssc",
    "vsc",
    "bus_dc",
    "line_dc",
    "source_dc",
    "load_dc",
    "vsc_stacked",
    "vsc_bipolar",
];

/// Tables that do not enter a power flow.
const NOT_NEEDED: &[&str] = &[
    "measurement",
    "pwl_cost",
    "poly_cost",
    "controller",
    "group",
];

/// Column names of earlier format versions that pandapower renames when it
/// loads a file: table, old name, and the name that has its place now (the
/// first, where there are two). Format version 3.0.0 still has some of them.
/// A network in which one of them says anything is refused, because the
/// column would otherwise count as absent.
pub const RENAMED_COLUMNS: &[(&str, &str, &str)] = &[
    ("line", "imax_ka", "max_i_ka"),
    ("load", "const_z_percent", "const_z_p_percent"),
    ("load", "const_i_percent", "const_i_p_percent"),
    ("gen", "qmin_mvar", "min_q_mvar"),
    ("gen", "qmax_mvar", "max_q_mvar"),
];

/// The table of capability curves, under its name of today and the one it
/// had before. pandapower takes reactive limits from it when they are
/// enforced.
pub const CAPABILITY_CURVES: &[&str] = &[
    "q_capability_characteristic",
    "q_capability_curve_characteristic",
];

/// Words that stand for no value in a column of text. A missing value
/// becomes one of them where Python turns a column into text, and
/// pandapower does so: a transformer without a tap changer has the
/// `tap_changer_type` "nan" if it was made by some of its functions, or if
/// one with a tap changer was added after it.
pub const MISSING_TEXT: &[&str] = &["nan", "None", "<NA>"];

/// A table and how many of its rows count.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TableRows {
    /// The name of the table.
    pub table: String,
    /// Number of rows; for tables with an `in_service` column, of rows in service.
    pub rows: usize,
}

impl fmt::Display for TableRows {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{} ({} {})",
            self.table,
            self.rows,
            if self.rows == 1 { "row" } else { "rows" }
        )
    }
}

/// What a file held besides the network that was read from it.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct LoadReport {
    /// The version of pandapower that wrote the file, if it says.
    pub pandapower_version: Option<String>,
    /// The format version of the file.
    pub format_version: String,
    /// Element tables with rows that pandapower's power flow would use and
    /// perunit does not model. A power flow on the network that was read
    /// would not be a power flow on the network in the file.
    pub unsupported: Vec<TableRows>,
    /// Tables that this reader does not know at all: those with rows, and,
    /// with a row count of 0, those it could not take apart.
    pub unknown: Vec<TableRows>,
    /// The names of the power-flow options stored in the file
    /// (`net.user_pf_options`). `pandapower.runpp` applies them; perunit
    /// does not read them.
    pub stored_options: Vec<String>,
    /// Columns of the tables that were read which were not: table, columns.
    pub ignored_columns: Vec<(&'static str, Vec<String>)>,
}

impl LoadReport {
    /// An error that names what stands between the network that was read
    /// and the network in the file, if anything does: tables perunit cannot
    /// model, stored power-flow options, and columns of a table of perunit's
    /// own that it does not have, which no other program would miss
    /// (ADR-0010). Whether reactive limits can be enforced as well says
    /// [`check_reactive_limits`](Self::check_reactive_limits).
    pub fn check_supported(&self) -> Result<(), ReadError> {
        let misspelt = self
            .ignored_columns
            .iter()
            .find(|(table, _)| [Earthing::NAME, Converter::NAME].contains(table));
        if let Some((table, columns)) = misspelt {
            Err(ReadError::UnknownColumns {
                table,
                columns: columns.clone(),
            })
        } else if !self.unsupported.is_empty() {
            Err(ReadError::Unsupported {
                tables: self.unsupported.clone(),
            })
        } else if !self.stored_options.is_empty() {
            Err(ReadError::StoredOptions {
                options: self.stored_options.clone(),
            })
        } else {
            Ok(())
        }
    }

    /// An error if the file has capability curves. pandapower takes the
    /// reactive limits of machines from them when limits are enforced; the
    /// network that was read has only the limits of the columns
    /// `min_q_mvar` and `max_q_mvar`. Without limits the curves change
    /// nothing.
    pub fn check_reactive_limits(&self) -> Result<(), ReadError> {
        let curves: Vec<TableRows> = self
            .unknown
            .iter()
            .filter(|table| table.rows > 0 && CAPABILITY_CURVES.contains(&table.table.as_str()))
            .cloned()
            .collect();
        if curves.is_empty() {
            Ok(())
        } else {
            Err(ReadError::Unsupported { tables: curves })
        }
    }
}

/// Why a file could not be read.
#[derive(Debug)]
pub enum ReadError {
    /// The file could not be opened or read.
    Io {
        /// The file.
        path: PathBuf,
        /// What the operating system said.
        source: std::io::Error,
    },
    /// The text is not JSON.
    Json(serde_json::Error),
    /// The JSON is not a pandapower network.
    NotANetwork(String),
    /// The file has a format version this reader does not understand.
    UnsupportedFormat {
        /// The format version of the file.
        found: String,
    },
    /// A table is not stored the way pandapower stores tables.
    Malformed {
        /// The table.
        table: String,
        /// What is wrong with it.
        problem: String,
    },
    /// A table lacks a column that has no default.
    MissingColumn {
        /// The table.
        table: &'static str,
        /// The column.
        column: &'static str,
    },
    /// A cell does not hold what its column holds.
    Value {
        /// The table.
        table: &'static str,
        /// The column.
        column: &'static str,
        /// The row label.
        index: i64,
        /// What the column holds.
        expected: ColumnKind,
        /// What the cell holds, as JSON.
        found: String,
    },
    /// The tables are well stored and not well formed.
    Invalid(TableError),
    /// A table has data in a column under the name an earlier format version
    /// gave it.
    RenamedColumn {
        /// The table.
        table: &'static str,
        /// The old name of the column.
        column: &'static str,
    },
    /// A table of perunit's own has columns that are none of its own.
    UnknownColumns {
        /// The table.
        table: &'static str,
        /// The columns.
        columns: Vec<String>,
    },
    /// The file stores power-flow options that perunit does not read.
    StoredOptions {
        /// The names of the options.
        options: Vec<String>,
    },
    /// The file has elements that perunit does not model.
    Unsupported {
        /// The tables and their rows.
        tables: Vec<TableRows>,
    },
}

impl fmt::Display for ReadError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ReadError::Io { path, source } => write!(f, "cannot read {}: {source}", path.display()),
            ReadError::Json(source) => write!(f, "not valid JSON: {source}"),
            ReadError::NotANetwork(why) => write!(f, "not a pandapower network: {why}"),
            ReadError::UnsupportedFormat { found } => write!(
                f,
                "pandapower format version {found} is not supported; this reader understands version {FORMAT_MAJOR}.x \
                 (load and save the file with a current pandapower to convert it)"
            ),
            ReadError::Malformed { table, problem } => {
                write!(f, "table {table} is malformed: {problem}")
            }
            ReadError::MissingColumn { table, column } => {
                write!(f, "table {table} has no column {column}")
            }
            ReadError::Value {
                table,
                column,
                index,
                expected,
                found,
            } => {
                write!(
                    f,
                    "{table}[{index}].{column} is {found}; the column holds {expected}"
                )
            }
            ReadError::Invalid(source) => write!(f, "{source}"),
            ReadError::RenamedColumn { table, column } => write!(
                f,
                "table {table} has data in the column {column}, a name from an earlier format \
                 version; load and save the file with a current pandapower to convert it"
            ),
            ReadError::UnknownColumns { table, columns } => write!(
                f,
                "table {table} has columns that are none of its own: {}",
                columns.join(", ")
            ),
            ReadError::StoredOptions { options } => write!(
                f,
                "the file stores power-flow options (user_pf_options: {}), which pandapower.runpp \
                 would apply and perunit does not read",
                options.join(", ")
            ),
            ReadError::Unsupported { tables } => {
                let names: Vec<String> = tables.iter().map(TableRows::to_string).collect();
                write!(
                    f,
                    "the network has elements that perunit does not model yet: {}",
                    names.join(", ")
                )
            }
        }
    }
}

impl std::error::Error for ReadError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            ReadError::Io { source, .. } => Some(source),
            ReadError::Json(source) => Some(source),
            ReadError::Invalid(source) => Some(source),
            _ => None,
        }
    }
}

/// Reads a network from a file written by `pandapower.to_json`.
pub fn read_file(path: impl AsRef<Path>) -> Result<(Network, LoadReport), ReadError> {
    let path = path.as_ref();
    let text = std::fs::read_to_string(path).map_err(|source| ReadError::Io {
        path: path.to_owned(),
        source,
    })?;
    read_str(&text)
}

/// Reads a network from the text of a file written by `pandapower.to_json`.
///
/// Tables and columns that perunit does not model are left out and listed in
/// the report. Whether the result can stand for the file is the caller's
/// decision: [`LoadReport::check_supported`] turns the list into an error.
pub fn read_str(text: &str) -> Result<(Network, LoadReport), ReadError> {
    let document: Value = serde_json::from_str(text).map_err(ReadError::Json)?;
    let tables = document
        .get("_object")
        .and_then(Value::as_object)
        .filter(|_| document.get("_class").and_then(Value::as_str) == Some("pandapowerNet"))
        .ok_or_else(|| {
            ReadError::NotANetwork("the top level is not a pandapowerNet object".to_owned())
        })?;

    let format_version = tables
        .get("format_version")
        .and_then(Value::as_str)
        .ok_or_else(|| ReadError::NotANetwork("it has no format_version".to_owned()))?
        .to_owned();
    if format_version
        .split('.')
        .next()
        .and_then(|major| major.parse::<u64>().ok())
        != Some(FORMAT_MAJOR)
    {
        return Err(ReadError::UnsupportedFormat {
            found: format_version,
        });
    }

    let mut report = LoadReport {
        pandapower_version: tables
            .get("version")
            .and_then(Value::as_str)
            .map(str::to_owned),
        format_version,
        ..LoadReport::default()
    };
    let net = Network {
        name: tables.get("name").and_then(text_of).flatten(),
        f_hz: scalar(tables, "f_hz", 50.0)?,
        sn_mva: scalar(tables, "sn_mva", 1.0)?,
        buses: table::<Bus>(tables, &mut report)?,
        lines: table::<Line>(tables, &mut report)?,
        trafos: table::<Trafo>(tables, &mut report)?,
        loads: table::<Load>(tables, &mut report)?,
        sgens: table::<Sgen>(tables, &mut report)?,
        gens: table::<Gen>(tables, &mut report)?,
        ext_grids: table::<ExtGrid>(tables, &mut report)?,
        shunts: table::<Shunt>(tables, &mut report)?,
        switches: table::<Switch>(tables, &mut report)?,
        trafo3ws: table::<Trafo3w>(tables, &mut report)?,
        impedances: table::<Impedance>(tables, &mut report)?,
        wards: table::<Ward>(tables, &mut report)?,
        xwards: table::<Xward>(tables, &mut report)?,
        storages: table::<Storage>(tables, &mut report)?,
        motors: table::<Motor>(tables, &mut report)?,
        dclines: table::<Dcline>(tables, &mut report)?,
        earthings: table::<Earthing>(tables, &mut report)?,
        converters: table::<Converter>(tables, &mut report)?,
        trafo_characteristics: table::<TrafoCharacteristic>(tables, &mut report)?,
        shunt_characteristics: table::<ShuntCharacteristic>(tables, &mut report)?,
    };

    let modelled = [
        Bus::NAME,
        Line::NAME,
        Trafo::NAME,
        Load::NAME,
        Sgen::NAME,
        Gen::NAME,
        ExtGrid::NAME,
        Shunt::NAME,
        Switch::NAME,
        Trafo3w::NAME,
        Impedance::NAME,
        Ward::NAME,
        Xward::NAME,
        Storage::NAME,
        Motor::NAME,
        Dcline::NAME,
        Earthing::NAME,
        Converter::NAME,
        TrafoCharacteristic::NAME,
        ShuntCharacteristic::NAME,
    ];
    for (name, value) in tables {
        if modelled.contains(&name.as_str())
            || NOT_NEEDED.contains(&name.as_str())
            || name.starts_with("res_")
            || name.starts_with('_')
        {
            continue;
        }
        let known = NOT_MODELLED.contains(&name.as_str());
        let rows = match rows_in_service(name, value) {
            Ok(Some(rows)) => rows,
            Ok(None) if name == "user_pf_options" => {
                report.stored_options = stored_options(value);
                continue;
            }
            Ok(None) => continue,
            // A table this reader does not know may be stored in a way it
            // does not know either; that is noted, not an error.
            Err(_) if !known => {
                report.unknown.push(TableRows {
                    table: name.clone(),
                    rows: 0,
                });
                continue;
            }
            Err(error) => return Err(error),
        };
        if rows > 0 {
            let entry = TableRows {
                table: name.clone(),
                rows,
            };
            if known {
                report.unsupported.push(entry)
            } else {
                report.unknown.push(entry)
            }
        }
    }
    Ok((net, report))
}

/// A number of the network as a whole; `default` if the file does not carry it.
fn scalar(tables: &Map<String, Value>, name: &str, default: f64) -> Result<f64, ReadError> {
    match tables.get(name) {
        None => Ok(default),
        Some(value) => value
            .as_f64()
            .ok_or_else(|| ReadError::NotANetwork(format!("its {name} is {value}, not a number"))),
    }
}

/// The names of the options stored under `user_pf_options`.
fn stored_options(value: &Value) -> Vec<String> {
    let inner = value.get("_object").unwrap_or(value);
    let mut names: Vec<String> = inner
        .as_object()
        .map(|options| options.keys().cloned().collect())
        .unwrap_or_default();
    names.sort();
    names
}

/// A data frame, taken apart.
struct Frame {
    columns: Vec<String>,
    index: Vec<Value>,
    data: Vec<Vec<Value>>,
}

/// The data frame stored under `value`, or `None` if `value` is not one.
fn frame(table: &str, value: &Value) -> Result<Option<Frame>, ReadError> {
    let malformed = |problem: &str| ReadError::Malformed {
        table: table.to_owned(),
        problem: problem.to_owned(),
    };
    if value.get("_class").and_then(Value::as_str) != Some("DataFrame") {
        return Ok(None);
    }
    if value
        .get("orient")
        .and_then(Value::as_str)
        .is_some_and(|orient| orient != "split")
    {
        return Err(malformed("it is not stored with orient \"split\""));
    }
    if value.get("is_multiindex").and_then(Value::as_bool) == Some(true)
        || value.get("is_multicolumn").and_then(Value::as_bool) == Some(true)
    {
        return Err(malformed(
            "it has a multi-level index or multi-level columns",
        ));
    }
    let text = value
        .get("_object")
        .and_then(Value::as_str)
        .ok_or_else(|| malformed("its content is not a string"))?;
    let inner: Value = serde_json::from_str(text)
        .map_err(|error| malformed(&format!("its content is not JSON ({error})")))?;
    let Value::Object(mut inner) = inner else {
        return Err(malformed("its content is not an object"));
    };
    let (Some(Value::Array(columns)), Some(Value::Array(index)), Some(Value::Array(data))) = (
        inner.remove("columns"),
        inner.remove("index"),
        inner.remove("data"),
    ) else {
        return Err(malformed("it lacks columns, index or data"));
    };
    let columns: Vec<String> = columns
        .iter()
        .map(|name| {
            name.as_str()
                .map_or_else(|| name.to_string(), str::to_owned)
        })
        .collect();
    if data.len() != index.len() {
        return Err(malformed(&format!(
            "it has {} rows of data for {} row labels",
            data.len(),
            index.len()
        )));
    }
    let mut rows = Vec::with_capacity(data.len());
    for row in data {
        match row {
            Value::Array(cells) if cells.len() == columns.len() => rows.push(cells),
            _ => return Err(malformed("a row of data does not have one cell per column")),
        }
    }
    Ok(Some(Frame {
        columns,
        index,
        data: rows,
    }))
}

/// Number of rows of the data frame under `value` that are in service, or
/// `None` if `value` is not a data frame.
fn rows_in_service(table: &str, value: &Value) -> Result<Option<usize>, ReadError> {
    let Some(frame) = frame(table, value)? else {
        return Ok(None);
    };
    let rows = match frame.columns.iter().position(|name| name == "in_service") {
        Some(position) => frame
            .data
            .iter()
            .filter(|row| flag_of(&row[position]) != Some(false))
            .count(),
        None => frame.data.len(),
    };
    Ok(Some(rows))
}

/// Reads one table of the model. A file without the table has an empty one.
fn table<T: Table>(tables: &Map<String, Value>, report: &mut LoadReport) -> Result<T, ReadError> {
    let mut table = T::default();
    let Some(value) = tables.get(T::NAME) else {
        return Ok(table);
    };
    let frame = frame(T::NAME, value)?.ok_or_else(|| ReadError::Malformed {
        table: T::NAME.to_owned(),
        problem: "it is not a data frame".to_owned(),
    })?;

    for &(_, column, now) in RENAMED_COLUMNS
        .iter()
        .filter(|(table, _, _)| *table == T::NAME)
    {
        let Some(position) = frame.columns.iter().position(|name| name == column) else {
            continue;
        };
        // what a column that is not there stands for changes nothing
        let absent = T::COLUMNS.iter().find(|spec| spec.name == now);
        let absent = absent.and_then(|spec| match spec.fill {
            Fill::Float(value) => Some(value),
            _ => None,
        });
        let says_something = |cell: &Value| !cell.is_null() && cell.as_f64() != absent;
        if frame.data.iter().any(|row| says_something(&row[position])) {
            return Err(ReadError::RenamedColumn {
                table: T::NAME,
                column,
            });
        }
    }
    let mut index = Vec::with_capacity(frame.index.len());
    for label in &frame.index {
        index.push(integer_of(label).ok_or_else(|| ReadError::Malformed {
            table: T::NAME.to_owned(),
            problem: format!("the row label {label} is not an integer"),
        })?);
    }
    for spec in T::COLUMNS {
        let column = match frame.columns.iter().position(|name| name == spec.name) {
            Some(position) => column::<T>(&frame, &index, position, spec)?,
            None => spec
                .fill
                .column(index.len())
                .ok_or(ReadError::MissingColumn {
                    table: T::NAME,
                    column: spec.name,
                })?,
        };
        table
            .set_column(spec.name, column)
            .expect("a column built from the table's own description fits the table");
    }
    table.set_index(index);
    table.validate().map_err(ReadError::Invalid)?;

    let ignored: Vec<String> = frame
        .columns
        .iter()
        .filter(|name| !T::COLUMNS.iter().any(|spec| spec.name == name.as_str()))
        .cloned()
        .collect();
    if !ignored.is_empty() {
        report.ignored_columns.push((T::NAME, ignored));
    }
    Ok(table)
}

/// Reads one column of a data frame as what its description says it holds.
fn column<T: Table>(
    frame: &Frame,
    index: &[i64],
    position: usize,
    spec: &ColumnSpec,
) -> Result<Column, ReadError> {
    let wrong = |row: usize| ReadError::Value {
        table: T::NAME,
        column: spec.name,
        index: index[row],
        expected: spec.kind,
        found: frame.data[row][position].to_string(),
    };
    let cells = frame.data.iter().map(|row| &row[position]).enumerate();
    Ok(match spec.kind {
        ColumnKind::Float => Column::Float(
            cells
                .map(|(row, cell)| number_of(cell).ok_or_else(|| wrong(row)))
                .collect::<Result<_, _>>()?,
        ),
        ColumnKind::Int => Column::Int(
            cells
                .map(|(row, cell)| integer_of(cell).ok_or_else(|| wrong(row)))
                .collect::<Result<_, _>>()?,
        ),
        ColumnKind::Bool => Column::Bool(
            cells
                .map(|(row, cell)| match cell {
                    // A flag that switches something on and is not given is off.
                    Value::Null if spec.fill == Fill::Bool(false) => Ok(false),
                    cell => flag_of(cell).ok_or_else(|| wrong(row)),
                })
                .collect::<Result<_, _>>()?,
        ),
        ColumnKind::Text => Column::Text(
            cells
                .map(|(row, cell)| text_of(cell).ok_or_else(|| wrong(row)))
                .collect::<Result<_, _>>()?,
        ),
    })
}

/// A number; pandas writes NaN as null.
fn number_of(value: &Value) -> Option<f64> {
    match value {
        Value::Null => Some(f64::NAN),
        Value::Number(number) => number.as_f64(),
        _ => None,
    }
}

/// An integer; pandas writes integer columns that once held a NaN as floats.
fn integer_of(value: &Value) -> Option<i64> {
    let number = value.as_number()?;
    number.as_i64().or_else(|| {
        number
            .as_f64()
            .filter(|x| x.fract() == 0.0 && x.abs() < 9.0e15)
            .map(|x| x as i64)
    })
}

/// A flag; some files store flags as 0 and 1.
fn flag_of(value: &Value) -> Option<bool> {
    match value {
        Value::Bool(flag) => Some(*flag),
        Value::Number(number) => match number.as_f64() {
            Some(0.0) => Some(false),
            Some(1.0) => Some(true),
            _ => None,
        },
        _ => None,
    }
}

/// Text that may be absent, also as one of the words that say so; a name
/// that is a number is taken as its digits.
fn text_of(value: &Value) -> Option<Option<String>> {
    match value {
        Value::Null => Some(None),
        Value::String(text) if MISSING_TEXT.contains(&text.as_str()) => Some(None),
        Value::String(text) => Some(Some(text.clone())),
        Value::Number(number) => Some(Some(number.to_string())),
        Value::Bool(flag) => Some(Some(flag.to_string())),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// A data frame as pandapower stores it.
    fn frame_of(columns: &[&str], index: Value, data: Value) -> Value {
        json!({
            "_module": "pandas.core.frame", "_class": "DataFrame", "orient": "split", "dtype": {},
            "is_multiindex": false, "is_multicolumn": false,
            "_object": json!({"columns": columns, "index": index, "data": data}).to_string(),
        })
    }

    /// A network file with the given tables and scalars.
    fn file(tables: Value) -> String {
        let mut object = json!({"version": "3.5.6", "format_version": "3.3.0", "f_hz": 60, "sn_mva": 100, "name": "test"});
        object
            .as_object_mut()
            .unwrap()
            .extend(tables.as_object().unwrap().clone());
        json!({"_module": "pandapower.auxiliary", "_class": "pandapowerNet", "_object": object})
            .to_string()
    }

    fn two_buses() -> Value {
        frame_of(
            &["name", "vn_kv", "type", "in_service"],
            json!([0, 5]),
            json!([[1, 110.0, "b", true], [null, 20.0, "n", false]]),
        )
    }

    #[test]
    fn tables_and_scalars_are_read() {
        let (net, report) = read_str(&file(json!({"bus": two_buses()}))).unwrap();
        assert_eq!(
            (net.name.as_deref(), net.f_hz, net.sn_mva),
            (Some("test"), 60.0, 100.0)
        );
        assert_eq!(net.buses.index, [0, 5]);
        assert_eq!(net.buses.name, [Some("1".to_owned()), None]);
        assert_eq!(net.buses.vn_kv, [110.0, 20.0]);
        assert_eq!(net.buses.in_service, [true, false]);
        assert!(net.lines.is_empty() && net.gens.is_empty());
        assert_eq!(report.format_version, "3.3.0");
        assert_eq!(report.pandapower_version.as_deref(), Some("3.5.6"));
        assert_eq!(report.ignored_columns, [("bus", vec!["type".to_owned()])]);
    }

    #[test]
    fn words_that_stand_for_no_value_are_none() {
        let loads = frame_of(
            &["name", "bus", "p_mw", "q_mvar"],
            json!([0, 1, 2, 3, 4]),
            json!([
                ["nan", 0, 1.0, 0.0],
                ["None", 0, 1.0, 0.0],
                ["<NA>", 0, 1.0, 0.0],
                [null, 0, 1.0, 0.0],
                ["Nancy", 0, 1.0, 0.0]
            ]),
        );
        let (net, _) = read_str(&file(json!({"bus": two_buses(), "load": loads}))).unwrap();
        let names: Vec<_> = net.loads.name.iter().map(Option::as_deref).collect();
        assert_eq!(names, [None, None, None, None, Some("Nancy")]);
    }

    #[test]
    fn the_earthing_table_and_zero_sequence_columns_are_read() {
        let earthing = frame_of(
            &[
                "name",
                "element_type",
                "element",
                "x0_ohm",
                "rn_ohm",
                "closed",
            ],
            json!([0, 1]),
            json!([
                ["ZIG_I", "bus", 0, 6.0, 50.5, false],
                ["G", "gen", 3, 0.8, null, true]
            ]),
        );
        let lines = frame_of(
            &[
                "from_bus",
                "to_bus",
                "length_km",
                "r_ohm_per_km",
                "x_ohm_per_km",
                "c_nf_per_km",
                "r0_ohm_per_km",
                "x0_ohm_per_km",
                "c0_nf_per_km",
            ],
            json!([3]),
            json!([[0, 5, 2.5, 0.1, 0.4, 10.0, 0.4, 1.6, 5.0]]),
        );
        let (net, report) = read_str(&file(
            json!({"bus": two_buses(), "line": lines, "earthing": earthing}),
        ))
        .unwrap();
        // a table of perunit's own is neither unknown nor unsupported
        assert!(report.unknown.is_empty() && report.check_supported().is_ok());
        let t = &net.earthings;
        assert_eq!(t.index, [0, 1]);
        assert_eq!(
            t.element_type,
            [Some("bus".to_owned()), Some("gen".to_owned())]
        );
        assert_eq!((t.element[1], t.x0_ohm[0], t.rn_ohm[0]), (3, 6.0, 50.5));
        assert_eq!(
            (&t.closed[..], &t.in_service[..]),
            (&[false, true][..], &[true, true][..])
        );
        assert_eq!(t.r0_ohm, [0.0, 0.0]);
        assert!(t.rn_ohm[1].is_nan()); // given and empty: for the compile layer to name
        assert_eq!(
            (
                net.lines.r0_ohm_per_km[0],
                net.lines.x0_ohm_per_km[0],
                net.lines.c0_nf_per_km[0],
                net.lines.g0_us_per_km[0]
            ),
            (0.4, 1.6, 5.0, 0.0)
        );

        // without them: no earthing, no zero-sequence data
        let (net, _) = read_str(&file(json!({"bus": two_buses()}))).unwrap();
        assert!(net.earthings.is_empty());
    }

    #[test]
    fn the_table_of_converters_is_read() {
        let converters = frame_of(
            &["element_type", "element", "control", "k", "x1_pu"],
            json!([4]),
            json!([["ext_grid", 0, "grid_forming", 1.5, 0.1]]),
        );
        let (net, report) =
            read_str(&file(json!({"bus": two_buses(), "converter": converters}))).unwrap();
        assert!(report.unknown.is_empty() && report.check_supported().is_ok());
        let t = &net.converters;
        assert_eq!((t.index[0], t.element[0], t.k[0]), (4, 0, 1.5));
        assert_eq!(t.control[0].as_deref(), Some("grid_forming"));
        // what is not there has a meaning or is NaN, for the compile layer
        // to ask for if it needs it
        assert_eq!(
            (t.r1_pu[0], t.vm_support_pu[0], t.vm_block_pu[0]),
            (0.0, 0.9, 0.0)
        );
        assert!(t.sn_mva[0].is_nan() && t.x2_pu[0].is_nan() && t.k_factor[0].is_nan());
        assert!(t.in_service[0]);
    }

    #[test]
    fn a_misspelt_column_of_a_table_of_perunits_own_is_an_error() {
        let tables = [
            (
                "converter",
                frame_of(&["element", "k_max"], json!([4]), json!([[0, 1.5]])),
            ),
            (
                "earthing",
                frame_of(&["element", "rn_ohms"], json!([4]), json!([[0, 1.5]])),
            ),
        ];
        for ((name, table), wrong) in tables.into_iter().zip(["k_max", "rn_ohms"]) {
            let mut content = json!({"bus": two_buses()});
            content[name] = table;
            let (_, report) = read_str(&file(content)).unwrap();
            assert_eq!(
                report.check_supported().unwrap_err().to_string(),
                format!("table {name} has columns that are none of its own: {wrong}")
            );
        }
        // one that pandapower's tables have besides is only listed
        let (_, report) = read_str(&file(json!({"bus": two_buses()}))).unwrap();
        assert!(report.check_supported().is_ok() && !report.ignored_columns.is_empty());
    }

    #[test]
    fn a_missing_column_takes_its_default_and_a_required_one_is_an_error() {
        let lines = frame_of(
            &[
                "from_bus",
                "to_bus",
                "length_km",
                "r_ohm_per_km",
                "x_ohm_per_km",
                "c_nf_per_km",
            ],
            json!([3]),
            json!([[0, 5, 2.5, 0.1, 0.4, 10.0]]),
        );
        let (net, _) = read_str(&file(json!({"bus": two_buses(), "line": lines}))).unwrap();
        assert_eq!(
            (
                net.lines.parallel[0],
                net.lines.df[0],
                net.lines.in_service[0]
            ),
            (1, 1.0, true)
        );
        assert_eq!(net.lines.g_us_per_km, [0.0]);
        assert!(net.lines.max_i_ka[0].is_nan());
        assert_eq!(net.lines.name, [None]);

        let lines = frame_of(
            &["from_bus", "to_bus", "length_km"],
            json!([3]),
            json!([[0, 5, 2.5]]),
        );
        let error = read_str(&file(json!({"line": lines}))).unwrap_err();
        assert!(matches!(
            error,
            ReadError::MissingColumn {
                table: "line",
                column: "r_ohm_per_km"
            }
        ));
        assert_eq!(error.to_string(), "table line has no column r_ohm_per_km");
    }

    #[test]
    fn null_is_not_a_number_only_where_a_number_may_be_missing() {
        let loads = frame_of(
            &["bus", "p_mw", "q_mvar"],
            json!([0, 1]),
            json!([[0, 1.5, null], [5, null, 0.2]]),
        );
        let (net, _) = read_str(&file(json!({"load": loads}))).unwrap();
        assert!(net.loads.q_mvar[0].is_nan() && net.loads.p_mw[1].is_nan());
        assert_eq!(net.loads.scaling, [1.0, 1.0]);

        let loads = frame_of(
            &["bus", "p_mw", "q_mvar"],
            json!([0, 7]),
            json!([[0, 1.5, 0.0], [null, 1.0, 0.2]]),
        );
        let error = read_str(&file(json!({"load": loads}))).unwrap_err();
        assert!(matches!(
            error,
            ReadError::Value {
                table: "load",
                column: "bus",
                index: 7,
                expected: ColumnKind::Int,
                ..
            }
        ));
        assert_eq!(
            error.to_string(),
            "load[7].bus is null; the column holds an integer"
        );
    }

    #[test]
    fn integers_stored_as_floats_and_flags_stored_as_numbers_are_read() {
        let shunts = frame_of(
            &["bus", "q_mvar", "step", "in_service"],
            json!([0]),
            json!([[4.0, -19.0, 1.0, 1]]),
        );
        let (net, _) = read_str(&file(json!({"shunt": shunts}))).unwrap();
        assert_eq!(
            (
                net.shunts.bus[0],
                net.shunts.step[0],
                net.shunts.in_service[0]
            ),
            (4, 1.0, true)
        );
        assert_eq!(net.shunts.p_mw, [0.0]);
        assert!(net.shunts.vn_kv[0].is_nan());

        let shunts = frame_of(
            &["bus", "q_mvar", "step"],
            json!([0]),
            json!([[4.5, -19.0, 1.5]]),
        );
        let error = read_str(&file(json!({"shunt": shunts}))).unwrap_err();
        assert_eq!(
            error.to_string(),
            "shunt[0].bus is 4.5; the column holds an integer"
        );
    }

    #[test]
    fn what_would_be_read_differently_than_pandapower_reads_it_is_refused() {
        // A column name of an earlier format version, which pandapower renames on loading.
        let loads = frame_of(
            &["bus", "p_mw", "q_mvar", "const_z_percent"],
            json!([0]),
            json!([[1, 1.0, 0.0, 30.0]]),
        );
        assert_eq!(
            read_str(&file(json!({"load": loads})))
                .unwrap_err()
                .to_string(),
            "table load has data in the column const_z_percent, a name from an earlier format \
             version; load and save the file with a current pandapower to convert it"
        );
        // The same column without anything in it, as pandapower 3.0 writes it,
        // is what a column that is missing stands for.
        for nothing in [json!(0.0), json!(0), json!(null)] {
            let loads = frame_of(
                &["bus", "p_mw", "q_mvar", "const_z_percent"],
                json!([0]),
                json!([[1, 1.0, 0.0, nothing]]),
            );
            let (net, _) = read_str(&file(json!({"load": loads}))).unwrap();
            assert_eq!(net.loads.const_z_p_percent, [0.0]);
        }
        // For a limit it is an empty cell; zero is a limit.
        for (limit, refused) in [(json!(null), false), (json!(0.0), true)] {
            let gens = frame_of(
                &["bus", "p_mw", "vm_pu", "qmin_mvar"],
                json!([0]),
                json!([[1, 1.0, 1.0, limit]]),
            );
            let read = read_str(&file(json!({"gen": gens})));
            assert_eq!(
                matches!(
                    read,
                    Err(ReadError::RenamedColumn {
                        table: "gen",
                        column: "qmin_mvar"
                    })
                ),
                refused
            );
        }

        // Limits that depend on the active power, under either name.
        for table in CAPABILITY_CURVES {
            let curves = frame_of(&["p_mw", "q_min_mvar"], json!([0]), json!([[1.0, -1.0]]));
            let (_, report) = read_str(&file(json!({*table: curves}))).unwrap();
            assert!(report.check_supported().is_ok());
            assert_eq!(
                report.check_reactive_limits().unwrap_err().to_string(),
                format!(
                    "the network has elements that perunit does not model yet: {table} (1 row)"
                )
            );
        }
        let (_, report) = read_str(&file(json!({"bus": two_buses()}))).unwrap();
        assert!(report.check_reactive_limits().is_ok());

        // Options that pandapower.runpp would apply.
        let (_, report) = read_str(&file(json!({
            "user_pf_options": {"enforce_q_lims": true, "calculate_voltage_angles": false}
        })))
        .unwrap();
        assert_eq!(
            report.check_supported().unwrap_err().to_string(),
            "the file stores power-flow options (user_pf_options: calculate_voltage_angles, enforce_q_lims), \
             which pandapower.runpp would apply and perunit does not read"
        );
        let (_, report) = read_str(&file(json!({"user_pf_options": {}}))).unwrap();
        assert!(report.check_supported().is_ok());

        // A base that is there and is not a number.
        let mut text: Value = serde_json::from_str(&file(json!({}))).unwrap();
        text["_object"]["sn_mva"] = Value::Null;
        assert_eq!(
            read_str(&text.to_string()).unwrap_err().to_string(),
            "not a pandapower network: its sn_mva is null, not a number"
        );
    }

    #[test]
    fn a_table_the_reader_does_not_know_and_cannot_take_apart_is_noted() {
        let odd = json!({"_module": "pandas.core.frame", "_class": "DataFrame", "_object": "{}", "orient": "columns"});
        let (_, report) = read_str(&file(json!({"profiles": odd.clone()}))).unwrap();
        assert_eq!(report.unknown.len(), 1);
        assert_eq!(
            (report.unknown[0].table.as_str(), report.unknown[0].rows),
            ("profiles", 0)
        );
        // In a table that enters the power flow the same is an error.
        assert!(read_str(&file(json!({"switch": odd}))).is_err());

        // A flag that switches something on and is not given is off.
        let shunts = frame_of(
            &["bus", "q_mvar", "step_dependency_table"],
            json!([0]),
            json!([[4, -19.0, null]]),
        );
        let (net, _) = read_str(&file(json!({"shunt": shunts}))).unwrap();
        assert_eq!(net.shunts.step_dependency_table, [false]);
    }

    #[test]
    fn elements_that_are_not_modelled_are_reported_by_name() {
        let wards = frame_of(&["bus", "p_mw"], json!([0, 1]), json!([[0, 5.0], [0, 3.0]]));
        let storage = frame_of(
            &["bus", "p_mw", "in_service"],
            json!([0, 1]),
            json!([[0, 1.0, false], [5, 2.0, false]]),
        );
        let mystery = frame_of(&["a"], json!([0]), json!([[1]]));
        let costs = frame_of(&["element"], json!([0]), json!([[0]]));
        let results = frame_of(&["vm_pu"], json!([0]), json!([[1.0]]));
        let (_, report) = read_str(&file(json!({
            "bus": two_buses(), "svc": wards, "tcsc": storage, "mystery": mystery, "poly_cost": costs, "res_bus": results,
            "std_types": {"line": {}}, "converged": true,
        })))
        .unwrap();
        assert_eq!(
            report.unsupported,
            [TableRows {
                table: "svc".to_owned(),
                rows: 2
            }]
        );
        assert_eq!(
            report.unknown,
            [TableRows {
                table: "mystery".to_owned(),
                rows: 1
            }]
        );
        let error = report.check_supported().unwrap_err();
        assert_eq!(
            error.to_string(),
            "the network has elements that perunit does not model yet: svc (2 rows)"
        );

        let (_, report) = read_str(&file(json!({"bus": two_buses()}))).unwrap();
        assert!(report.check_supported().is_ok());
    }

    #[test]
    fn another_format_version_is_refused_with_advice() {
        let text = file(json!({})).replace("3.3.0", "2.14.11");
        let error = read_str(&text).unwrap_err();
        assert!(matches!(&error, ReadError::UnsupportedFormat { found } if found == "2.14.11"));
        assert!(
            error
                .to_string()
                .contains("load and save the file with a current pandapower")
        );
    }

    #[test]
    fn what_is_not_a_network_is_said_to_be_none() {
        assert!(matches!(read_str("{").unwrap_err(), ReadError::Json(_)));
        let error = read_str(r#"{"baseMVA": 100}"#).unwrap_err();
        assert_eq!(
            error.to_string(),
            "not a pandapower network: the top level is not a pandapowerNet object"
        );
        let error = read_str(r#"{"_class": "pandapowerNet", "_object": {}}"#).unwrap_err();
        assert_eq!(
            error.to_string(),
            "not a pandapower network: it has no format_version"
        );
    }

    #[test]
    fn a_table_that_is_stored_differently_is_malformed() {
        let mut bus = two_buses();
        bus["orient"] = json!("columns");
        let error = read_str(&file(json!({"bus": bus}))).unwrap_err();
        assert_eq!(
            error.to_string(),
            "table bus is malformed: it is not stored with orient \"split\""
        );

        let bus = frame_of(&["vn_kv"], json!([0, 1]), json!([[110.0]]));
        let error = read_str(&file(json!({"bus": bus}))).unwrap_err();
        assert_eq!(
            error.to_string(),
            "table bus is malformed: it has 1 rows of data for 2 row labels"
        );

        let bus = frame_of(&["vn_kv"], json!(["a"]), json!([[110.0]]));
        let error = read_str(&file(json!({"bus": bus}))).unwrap_err();
        assert_eq!(
            error.to_string(),
            "table bus is malformed: the row label \"a\" is not an integer"
        );

        let error = read_str(&file(json!({"bus": 3}))).unwrap_err();
        assert_eq!(
            error.to_string(),
            "table bus is malformed: it is not a data frame"
        );
    }

    #[test]
    fn a_repeated_row_label_is_refused() {
        let bus = frame_of(&["vn_kv"], json!([4, 4]), json!([[110.0], [20.0]]));
        let error = read_str(&file(json!({"bus": bus}))).unwrap_err();
        assert!(matches!(
            error,
            ReadError::Invalid(TableError::DuplicateIndex {
                table: "bus",
                index: 4
            })
        ));
    }

    #[test]
    fn a_file_that_does_not_exist_is_named() {
        let error = read_file("/nonexistent/net.json").unwrap_err();
        assert!(
            error
                .to_string()
                .starts_with("cannot read /nonexistent/net.json: ")
        );
    }
}

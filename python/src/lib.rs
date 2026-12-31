//! Python bindings of perunit.
//!
//! The Python package is `perunit`; this extension module is `perunit._native`
//! and is wrapped by pure-Python code that validates and converts arguments.

use numpy::{Complex64, PyArray1, PyReadonlyArray1};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use perunit::compile::superposition::{SuperpositionOptions, compile_superposition};
use perunit::compile::{
    Beyond, Caveat, CompileError, CompileOptions, Compiled, Decoupling, LimitsKept, LoadShares,
    NoLoadCurrent, RESULT_TABLES, ResultTable, Results, compile_with, dc_results, results,
};
use perunit::control::{
    Appraisal, CountedDemand, HeldRows, ReactiveLimits, solve_with_reactive_limits,
};
use perunit::model::{
    Bus, Column, ColumnKind, Converter, Dcline, Earthing, ExtGrid, Fill, Gen, Impedance, Line,
    Load, Motor, Network, Sgen, Shunt, ShuntCharacteristic, Storage, Switch, Table, Trafo, Trafo3w,
    TrafoCharacteristic, Ward, Xward,
};
use perunit::numeric::{BusType, CscMatrix, DecoupledMatrices, FaultKind, PfProblem};
use perunit::solve::beyond::{InDoubt, parts_in_doubt};
use perunit::solve::continuation::{solve_by_continuation, solve_up_to_a_limit};
use perunit::solve::dc::{DcError, solve_dc};
use perunit::solve::decoupled::solve_decoupled;
use perunit::solve::diagnosis::{Diagnosis, ITERATIONS, Miss, STEPS, diagnose};
use perunit::solve::fault::FaultError;
use perunit::solve::limited::{LimitedFaultSolver, LimitedOptions};
use perunit::solve::linear::DefaultLu;
use perunit::solve::newton::{NewtonError, NewtonOptions, NewtonReport, NewtonSolver};
use perunit::solve::parts::{Part, parts, solve_each_part};
use perunit::solve::round_off;

pyo3::create_exception!(
    perunit._native,
    SolverError,
    PyRuntimeError,
    "The solver had to stop: singular Jacobian or divergence to non-finite values."
);

pyo3::create_exception!(
    perunit._native,
    NetworkError,
    PyValueError,
    "The network cannot be turned into a power-flow problem: a value is missing, an element refers to nothing, or it uses something perunit does not model yet. The message names the element."
);

fn to_usize(values: &[i64], what: &str) -> PyResult<Vec<usize>> {
    values
        .iter()
        .map(|&v| usize::try_from(v))
        .collect::<Result<_, _>>()
        .map_err(|_| PyValueError::new_err(format!("{what} contains a negative index")))
}

/// The arguments of the classic `newtonpf` kernel, as borrowed slices.
#[derive(Clone, Copy)]
struct KernelArgs<'a> {
    indptr: &'a [i64],
    indices: &'a [i64],
    data: &'a [Complex64],
    sbus: &'a [Complex64],
    v0: &'a [Complex64],
    ref_buses: &'a [i64],
    pv: &'a [i64],
    pq: &'a [i64],
}

fn build_problem(args: KernelArgs<'_>) -> PyResult<PfProblem> {
    let KernelArgs {
        indptr,
        indices,
        data,
        sbus,
        v0,
        ref_buses,
        pv,
        pq,
    } = args;
    let n = sbus.len();
    let ybus = CscMatrix::try_new(
        n,
        n,
        to_usize(indptr, "ybus.indptr")?,
        to_usize(indices, "ybus.indices")?,
        data.to_vec(),
    )
    .map_err(|err| {
        PyValueError::new_err(format!("ybus is not a valid {n} x {n} CSC matrix: {err}"))
    })?;

    let mut bus_types: Vec<Option<BusType>> = vec![None; n];
    for (list, name, bus_type) in [
        (ref_buses, "ref", BusType::Ref),
        (pv, "pv", BusType::Pv),
        (pq, "pq", BusType::Pq),
    ] {
        for bus in to_usize(list, name)? {
            let slot = bus_types.get_mut(bus).ok_or_else(|| {
                PyValueError::new_err(format!(
                    "{name} contains bus {bus}, but there are only {n} buses"
                ))
            })?;
            if slot.replace(bus_type).is_some() {
                return Err(PyValueError::new_err(format!(
                    "bus {bus} is listed more than once in ref/pv/pq"
                )));
            }
        }
    }
    let bus_types = bus_types
        .into_iter()
        .enumerate()
        .map(|(bus, t)| {
            t.ok_or_else(|| PyValueError::new_err(format!("bus {bus} is in none of ref/pv/pq")))
        })
        .collect::<PyResult<Vec<_>>>()?;

    Ok(PfProblem {
        base_mva: 1.0,
        ybus,
        bus_types,
        s_sched: sbus.to_vec(),
        v_start: v0.to_vec(),
        i_sched: Vec::new(),
    })
}

type NewtonOutput<'py> = (Bound<'py, PyArray1<Complex64>>, bool, usize, f64);

/// newton_pf(indptr, indices, data, sbus, v0, ref, pv, pq, tolerance_pu, max_iterations)
///
/// Low-level entry point; use `perunit.newton_pf`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn newton_pf<'py>(
    py: Python<'py>,
    indptr: PyReadonlyArray1<'py, i64>,
    indices: PyReadonlyArray1<'py, i64>,
    data: PyReadonlyArray1<'py, Complex64>,
    sbus: PyReadonlyArray1<'py, Complex64>,
    v0: PyReadonlyArray1<'py, Complex64>,
    ref_buses: PyReadonlyArray1<'py, i64>,
    pv: PyReadonlyArray1<'py, i64>,
    pq: PyReadonlyArray1<'py, i64>,
    tolerance_pu: f64,
    max_iterations: usize,
) -> PyResult<NewtonOutput<'py>> {
    let problem = build_problem(KernelArgs {
        indptr: indptr.as_slice()?,
        indices: indices.as_slice()?,
        data: data.as_slice()?,
        sbus: sbus.as_slice()?,
        v0: v0.as_slice()?,
        ref_buses: ref_buses.as_slice()?,
        pv: pv.as_slice()?,
        pq: pq.as_slice()?,
    })?;
    let options = NewtonOptions {
        tolerance_pu,
        max_iterations,
    };

    // The solve touches no Python objects, so other Python threads may run.
    let outcome = py.detach(|| {
        let mut solver: NewtonSolver = NewtonSolver::new(&problem)?;
        let report = solver.solve(&problem, &options)?;
        Ok::<_, NewtonError>((solver.voltages().to_vec(), report))
    });

    match outcome {
        Ok((v, report)) => Ok((
            PyArray1::from_vec(py, v),
            report.converged,
            report.iterations,
            report.mismatch_pu,
        )),
        Err(
            err @ (NewtonError::Problem(_)
            | NewtonError::IsolatedBus { .. }
            | NewtonError::IslandWithoutReference { .. }),
        ) => Err(PyValueError::new_err(err.to_string())),
        Err(err) => Err(SolverError::new_err(err.to_string())),
    }
}

/// What a network is read for.
#[derive(Clone, Copy, PartialEq)]
enum Purpose {
    PowerFlow,
    /// Many columns that a power flow cannot do without are not read for a
    /// fault: a number that is missing is NaN here, and whatever needs it
    /// names the element and the column.
    Fault,
}

/// One table of the model from a dictionary `{"index": int64 array, column: array, ...}`.
/// Columns the dictionary does not have take their default.
fn table_from<T: Table>(tables: &Bound<'_, PyDict>, purpose: Purpose) -> PyResult<T> {
    let mut table = T::default();
    let Some(entry) = tables.get_item(T::NAME)? else {
        return Ok(table);
    };
    let entry = entry.cast::<PyDict>()?;
    let index = entry
        .get_item("index")?
        .ok_or_else(|| PyValueError::new_err(format!("table {} comes without its index", T::NAME)))?
        .extract::<PyReadonlyArray1<'_, i64>>()?
        .as_slice()?
        .to_vec();
    for spec in T::COLUMNS {
        let column = match entry.get_item(spec.name)? {
            Some(values) => match spec.kind {
                ColumnKind::Float => Column::Float(
                    values
                        .extract::<PyReadonlyArray1<'_, f64>>()?
                        .as_slice()?
                        .to_vec(),
                ),
                ColumnKind::Int => Column::Int(
                    values
                        .extract::<PyReadonlyArray1<'_, i64>>()?
                        .as_slice()?
                        .to_vec(),
                ),
                ColumnKind::Bool => Column::Bool(
                    values
                        .extract::<PyReadonlyArray1<'_, bool>>()?
                        .as_slice()?
                        .to_vec(),
                ),
                ColumnKind::Text => Column::Text(values.extract::<Vec<Option<String>>>()?),
            },
            None if purpose == Purpose::Fault
                && spec.kind == ColumnKind::Float
                && spec.fill == Fill::Required =>
            {
                Column::Float(vec![f64::NAN; index.len()])
            }
            None => spec.fill.column(index.len()).ok_or_else(|| {
                NetworkError::new_err(format!("table {} has no column {}", T::NAME, spec.name))
            })?,
        };
        table
            .set_column(spec.name, column)
            .map_err(|err| PyValueError::new_err(err.to_string()))?;
    }
    table.set_index(index);
    Ok(table)
}

/// The columns of one table: `[(name, kind, required)]`.
fn columns_of<'py, T: Table>(py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
    let columns = T::COLUMNS.iter().map(|spec| {
        let kind = match spec.kind {
            ColumnKind::Float => "float",
            ColumnKind::Int => "int",
            ColumnKind::Bool => "bool",
            ColumnKind::Text => "text",
        };
        (spec.name, kind, spec.fill == Fill::Required)
    });
    PyList::new(py, columns)
}

/// What the columns of a table hold where they are not given; a required
/// column has no entry.
fn defaults_of<'py, T: Table>(py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
    let defaults = PyDict::new(py);
    for spec in T::COLUMNS {
        match spec.fill {
            Fill::Required => {}
            Fill::Float(value) => defaults.set_item(spec.name, value)?,
            Fill::Int(value) => defaults.set_item(spec.name, value)?,
            Fill::Bool(value) => defaults.set_item(spec.name, value)?,
            Fill::NoText => defaults.set_item(spec.name, py.None())?,
        }
    }
    Ok(defaults)
}

/// A dictionary with what `$of` makes of every table perunit reads.
macro_rules! of_every_table {
    ($py:expr, $of:ident) => {
        of_every_table!(
            $py, $of: Bus, Line, Trafo, Load, Sgen, Gen, ExtGrid, Shunt, Switch, Trafo3w,
            Impedance, Ward, Xward, Storage, Motor, Dcline, Earthing, Converter,
            TrafoCharacteristic, ShuntCharacteristic
        )
    };
    ($py:expr, $of:ident: $($table:ident),*) => {{
        let tables = PyDict::new($py);
        $(tables.set_item($table::NAME, $of::<$table>($py)?)?;)*
        Ok(tables)
    }};
}

/// schema()
///
/// The tables and columns perunit reads: `{table: [(column, kind, required)]}`.
#[pyfunction]
fn schema(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    of_every_table!(py, columns_of)
}

/// defaults()
///
/// What a column that is not given holds: `{table: {column: value}}`,
/// without the columns that are required.
#[pyfunction]
fn defaults(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    of_every_table!(py, defaults_of)
}

/// result_schema()
///
/// The result tables perunit writes: `[(table, element table, [column])]`.
#[pyfunction]
fn result_schema(py: Python<'_>) -> PyResult<Bound<'_, PyList>> {
    PyList::new(
        py,
        RESULT_TABLES
            .iter()
            .map(|(table, element, columns)| (*table, *element, columns.to_vec())),
    )
}

/// What can go wrong between the tables and the voltages, in words that call
/// buses by their labels.
enum RunError {
    /// The network is not one that can be solved.
    Network(String),
    /// The solver had to stop.
    Solver(String),
}

impl From<CompileError> for RunError {
    fn from(err: CompileError) -> Self {
        RunError::Network(err.to_string())
    }
}

impl From<RunError> for PyErr {
    fn from(err: RunError) -> Self {
        match err {
            RunError::Network(message) => NetworkError::new_err(message),
            RunError::Solver(message) => SolverError::new_err(message),
        }
    }
}

/// If a power flow at about these `voltages` drowns in the rounding of what
/// goes through an impedance at one of these `rows`, or at any without them:
/// what there is to say of it, and the bus it is at. No voltages can be told
/// from a solution then ([`round_off`](perunit::solve::round_off)), nor can a
/// start be found if it is small enough.
fn as_good_as_zero(
    compiled: &Compiled,
    voltages: &[Complex64],
    rows: Option<&[usize]>,
) -> Option<AsGoodAsZero> {
    let problem = &compiled.problem;
    // an iteration that fails can end at any voltages
    let usual = |v: &Complex64| match v.norm() {
        size if size > 0.0 => v * (size.clamp(1.0, 1.2) / size),
        _ => Complex64::ONE,
    };
    let voltages: Vec<Complex64> = voltages.iter().map(usual).collect();
    let rounding = round_off::of_powers(&problem.ybus, &voltages);
    let rounding = rounding.into_iter().map(|pu| pu * problem.base_mva);
    let is_asked = |row: &usize| rows.is_none_or(|rows| rows.binary_search(row).is_ok());
    let there = rounding.enumerate().filter(|(row, _)| is_asked(row));
    let (row, mva) = there.max_by(|a, b| a.1.total_cmp(&b.1))?;
    let element = compiled
        .stiffest_branch_at(row)
        .filter(|_| mva > round_off::LARGEST_MVA)?;
    let message = format!(
        "the impedance of {element} is as good as zero: double precision leaves up to {} of the power \
         at its buses to rounding. Join what it connects (a switch with z_ohm = 0) or enter a larger \
         one",
        in_mva(mva)
    );
    Some(AsGoodAsZero {
        message,
        bus: compiled.bus_beside(row),
        rounding_mva: mva,
    })
}

/// An impedance beside which nothing can be calculated: see
/// [`as_good_as_zero`].
struct AsGoodAsZero {
    message: String,
    /// The label of a bus at it.
    bus: i64,
    /// What rounding leaves there of a power, in MVA.
    rounding_mva: f64,
}

/// A power with two digits, in the unit that suits it.
fn in_mva(mva: f64) -> String {
    let (value, unit) = if mva < 0.1 {
        (1e3 * mva, "kVA")
    } else {
        (mva, "MVA")
    };
    let digits: f64 = format!("{value:.1e}").parse().unwrap_or(value);
    format!("{digits} {unit}")
}

fn start_failed(compiled: &Compiled, err: &DcError) -> RunError {
    let message = err.message(|row| compiled.name_of_row(row));
    let voltages = &compiled.problem.v_start;
    RunError::Solver(match (err, as_good_as_zero(compiled, voltages, None)) {
        (DcError::Singular { .. }, Some(why)) => why.message,
        _ => format!("the DC start failed: {message}"),
    })
}

fn newton_failed(compiled: &Compiled, err: &NewtonError) -> RunError {
    let message = err.message(|row| compiled.name_of_row(row));
    match err {
        NewtonError::Problem(_)
        | NewtonError::IsolatedBus { .. }
        | NewtonError::IslandWithoutReference { .. } => RunError::Network(message),
        NewtonError::Linear { .. } => {
            let found = as_good_as_zero(compiled, &compiled.problem.v_start, None);
            RunError::Solver(found.map_or(message, |why| why.message))
        }
        _ => RunError::Solver(message),
    }
}

/// The network behind the tables Python hands over.
fn network_from(
    tables: &Bound<'_, PyDict>,
    f_hz: f64,
    sn_mva: f64,
    purpose: Purpose,
) -> PyResult<Network> {
    Ok(Network {
        name: None,
        f_hz,
        sn_mva,
        buses: table_from(tables, purpose)?,
        lines: table_from(tables, purpose)?,
        trafos: table_from(tables, purpose)?,
        loads: table_from(tables, purpose)?,
        sgens: table_from(tables, purpose)?,
        gens: table_from(tables, purpose)?,
        ext_grids: table_from(tables, purpose)?,
        shunts: table_from(tables, purpose)?,
        switches: table_from(tables, purpose)?,
        trafo3ws: table_from(tables, purpose)?,
        impedances: table_from(tables, purpose)?,
        wards: table_from(tables, purpose)?,
        xwards: table_from(tables, purpose)?,
        storages: table_from(tables, purpose)?,
        motors: table_from(tables, purpose)?,
        dclines: table_from(tables, purpose)?,
        earthings: table_from(tables, purpose)?,
        converters: table_from(tables, purpose)?,
        trafo_characteristics: table_from(tables, purpose)?,
        shunt_characteristics: table_from(tables, purpose)?,
    })
}

/// Result tables, and what whoever reads them has to know.
type TablesAndCaveats<'py> = (Bound<'py, PyDict>, Vec<String>);

/// Result tables as `{table: {"index": array, "columns": {column: array}}}`.
fn tables_to_python<'py>(
    py: Python<'py>,
    tables: Option<&perunit::compile::Results>,
) -> PyResult<Bound<'py, PyDict>> {
    let written = PyDict::new(py);
    if let Some(tables) = tables {
        for table in tables.tables() {
            let columns = PyDict::new(py);
            for name in table.column_names() {
                let values = table
                    .column(name)
                    .expect("a column the table lists")
                    .to_vec();
                columns.set_item(name, PyArray1::from_vec(py, values))?;
            }
            let entry = PyDict::new(py);
            entry.set_item("index", PyArray1::from_vec(py, table.index.clone()))?;
            entry.set_item("columns", columns)?;
            written.set_item(table.name, entry)?;
        }
    }
    Ok(written)
}

/// run_dc(tables, f_hz, sn_mva, signed_i0)
///
/// Low-level entry point; use `perunit.rundcpp`.
#[pyfunction]
fn run_dc<'py>(
    py: Python<'py>,
    tables: &Bound<'py, PyDict>,
    f_hz: f64,
    sn_mva: f64,
    signed_i0: bool,
) -> PyResult<TablesAndCaveats<'py>> {
    let net = network_from(tables, f_hz, sn_mva, Purpose::PowerFlow)?;
    let options = CompileOptions {
        no_load_current: if signed_i0 {
            NoLoadCurrent::Signed
        } else {
            NoLoadCurrent::Magnitude
        },
        ..CompileOptions::default()
    };
    let (tables, caveats) = py.detach(|| {
        let compiled = compile_with(&net, &options)?;
        let angles = solve_dc::<DefaultLu>(&compiled.dc_problem()?).map_err(|err| {
            // a reactance as good as zero makes the matrix singular as well
            match compiled.next_to_no_reactance() {
                Some(element) => CompileError::NextToNoReactance { element }.into(),
                None => RunError::Solver(err.message(|row| compiled.name_of_row(row))),
            }
        })?;
        compiled.check_dc(&net, &angles)?;
        let mut caveats = compiled.dc_caveats();
        caveats.extend(compiled.dc_caveats_of(&angles));
        Ok::<_, RunError>((dc_results(&net, &compiled, &angles), caveats))
    })?;
    Ok((tables_to_python(py, Some(&tables))?, in_words(&caveats)))
}

/// run_short_circuit(tables, f_hz, sn_mva, buses, maximum, lv_tol_percent, kt_at_minimum, r_fault_ohm, x_fault_ohm, method, peak, thermal_s, breaking, branch_results)
///
/// Low-level entry point; use `perunit.calc_sc`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn run_short_circuit<'py>(
    py: Python<'py>,
    tables: &Bound<'py, PyDict>,
    f_hz: f64,
    sn_mva: f64,
    buses: Vec<i64>,
    maximum: bool,
    lv_tol_percent: u8,
    kt_at_minimum: bool,
    r_fault_ohm: f64,
    x_fault_ohm: f64,
    method: &str,
    peak: bool,
    thermal_s: Option<f64>,
    breaking: Option<(f64, String)>,
    branch_results: bool,
) -> PyResult<TablesAndCaveats<'py>> {
    use perunit::compile::short_circuit::{Fault, ShortCircuitOptions, compile_short_circuit};
    use perunit::solve::fault::solve_faults;

    let net = network_from(tables, f_hz, sn_mva, Purpose::Fault)?;
    let options = ShortCircuitOptions {
        fault: Fault {
            maximum,
            lv_tolerance_percent: lv_tol_percent,
            correct_transformers_at_minimum: kt_at_minimum,
        },
        r_fault_ohm,
        x_fault_ohm,
        currents: fault_currents(method, peak, thermal_s, breaking)?,
        flows: branch_results,
    };
    let (tables, caveats) = py.detach(|| {
        let compiled = compile_short_circuit(&net, &options)?;
        let mut caveats = compiled.caveats(&net, &buses);
        let inside_units = compiled.inside_units(&net, &buses);
        let mut tables = Vec::new();
        for network in std::iter::once(&compiled).chain(&inside_units) {
            let study = solve_faults::<DefaultLu>(&network.problem, &network.rows_of(&buses))
                .map_err(|err| RunError::Solver(err.message(|row| network.name_of_row(row))))?;
            caveats.extend(network.peak_caveats(&buses, &study, net.f_hz));
            let mut found = vec![network.bus_results(&net, &buses, &study)];
            caveats.extend(network.breaking_caveats(&buses, &found[0], &study, net.f_hz));
            if branch_results {
                let flows = network.branch_results(&net, &study);
                found.extend([flows.lines, flows.trafos, flows.trafo3ws]);
                found.extend(flows.sources.into_tables());
            }
            complete(&mut tables, found);
        }
        Ok::<_, RunError>((tables, Caveat::joined(caveats)))
    })?;
    Ok((fault_tables_to_python(py, &tables)?, in_words(&caveats)))
}

/// Completes the `tables` of a calculation with those `found` in another
/// network, for the faults that are inside of a power station unit.
fn complete(tables: &mut Vec<ResultTable>, found: Vec<ResultTable>) {
    if tables.is_empty() {
        *tables = found;
        return;
    }
    for (table, other) in tables.iter_mut().zip(&found) {
        table.complete_with(other);
    }
}

fn in_words(caveats: &[Caveat]) -> Vec<String> {
    caveats.iter().map(ToString::to_string).collect()
}

/// The tables of a short-circuit calculation as `{name: {"index", "columns"}}`.
fn fault_tables_to_python<'py>(
    py: Python<'py>,
    tables: &[ResultTable],
) -> PyResult<Bound<'py, PyDict>> {
    let written = PyDict::new(py);
    for table in tables {
        let columns = PyDict::new(py);
        for name in table.column_names() {
            let values = table
                .column(name)
                .expect("a column the table lists")
                .to_vec();
            columns.set_item(name, PyArray1::from_vec(py, values))?;
        }
        let entry = PyDict::new(py);
        entry.set_item("index", PyArray1::from_vec(py, table.index.clone()))?;
        entry.set_item("columns", columns)?;
        written.set_item(table.name, entry)?;
    }
    Ok(written)
}

/// What a fault joins, by the name it has in Python.
fn kind_of_fault(name: &str) -> PyResult<FaultKind> {
    match name {
        "3ph" => Ok(FaultKind::ThreePhase),
        "1ph" => Ok(FaultKind::LineToEarth),
        "2ph" => Ok(FaultKind::LineToLine),
        "2ph-g" => Ok(FaultKind::LineToLineToEarth),
        other => Err(PyValueError::new_err(format!(
            "unknown kind of fault {other:?}"
        ))),
    }
}

/// How the currents besides the initial one are found. `breaking` is the
/// delay of the circuit breaker in seconds and how the sources reach a
/// fault: `"auto"`, `"radial"` or `"meshed"`.
fn fault_currents(
    method: &str,
    peak: bool,
    thermal_s: Option<f64>,
    breaking: Option<(f64, String)>,
) -> PyResult<perunit::compile::short_circuit::Currents> {
    use perunit::compile::breaking::{Breaking, Ways};
    use perunit::compile::short_circuit::{Currents, PeakMethod};
    let breaking = match breaking {
        None => None,
        Some((delay_s, ways)) => Some(Breaking {
            delay_s,
            ways: match ways.as_str() {
                "auto" => Ways::OfTheNetwork,
                "radial" => Ways::Own,
                "meshed" => Ways::Common,
                other => {
                    return Err(PyValueError::new_err(format!("unknown topology {other:?}")));
                }
            },
        }),
    };
    Ok(Currents {
        method: match method {
            "radial" => PeakMethod::Radial,
            "meshed_b" => PeakMethod::MeshedB,
            "c" => PeakMethod::EquivalentFrequency,
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown peak method {other:?}"
                )));
            }
        },
        peak,
        thermal_s,
        breaking,
    })
}

/// run_unbalanced_short_circuit(tables, f_hz, sn_mva, buses, kind, maximum, lv_tol_percent, kt_at_minimum, r_fault_ohm, x_fault_ohm, method, peak, thermal_s, breaking, branch_results)
///
/// Low-level entry point; use `perunit.calc_sc`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn run_unbalanced_short_circuit<'py>(
    py: Python<'py>,
    tables: &Bound<'py, PyDict>,
    f_hz: f64,
    sn_mva: f64,
    buses: Vec<i64>,
    kind: &str,
    maximum: bool,
    lv_tol_percent: u8,
    kt_at_minimum: bool,
    r_fault_ohm: f64,
    x_fault_ohm: f64,
    method: &str,
    peak: bool,
    thermal_s: Option<f64>,
    breaking: Option<(f64, String)>,
    branch_results: bool,
) -> PyResult<TablesAndCaveats<'py>> {
    use perunit::compile::sequence::{UnbalancedFaults, compile_sequence_for};
    use perunit::compile::short_circuit::{Fault, ShortCircuitOptions};
    use perunit::solve::fault::solve_unbalanced;

    let kind = kind_of_fault(kind)?;
    let net = network_from(tables, f_hz, sn_mva, Purpose::Fault)?;
    let options = ShortCircuitOptions {
        fault: Fault {
            maximum,
            lv_tolerance_percent: lv_tol_percent,
            correct_transformers_at_minimum: kt_at_minimum,
        },
        r_fault_ohm,
        x_fault_ohm,
        currents: fault_currents(method, peak, thermal_s, breaking)?,
        flows: branch_results,
    };
    let (tables, caveats) = py.detach(|| {
        let faults = UnbalancedFaults {
            buses: &buses,
            with_earth: matches!(kind, FaultKind::LineToEarth | FaultKind::LineToLineToEarth),
        };
        let compiled = compile_sequence_for(&net, &options, faults)?;
        let mut caveats = compiled.caveats(&net, &buses);
        let inside_units = compiled.inside_units(&net, faults)?;
        let mut tables = Vec::new();
        for network in std::iter::once(&compiled).chain(&inside_units) {
            let rows = network.rows_of(&buses);
            let study =
                solve_unbalanced::<DefaultLu>(&network.problem(), kind, &rows).map_err(|err| {
                    RunError::Solver(err.message(|row| network.positive.name_of_row(row)))
                })?;
            caveats.extend(network.converter_caveats(&buses, &study, branch_results));
            caveats.extend(network.peak_caveats(&buses, &study, net.f_hz));
            let mut found = vec![network.bus_results(&net, &buses, kind, &study)];
            caveats.extend(network.breaking_caveats(&buses, &found[0], &study, net.f_hz));
            if branch_results {
                let flows = network.branch_results(&net, &study);
                found.extend([flows.lines, flows.trafos, flows.trafo3ws]);
                found.extend(flows.sources.into_tables());
                found.extend([flows.earthings, flows.voltages]);
            }
            complete(&mut tables, found);
        }
        Ok::<_, RunError>((tables, Caveat::joined(caveats)))
    })?;
    Ok((fault_tables_to_python(py, &tables)?, in_words(&caveats)))
}

/// What faults are asked for after a power flow: the buses, the kind,
/// whether the highest currents, the voltage tolerance in low-voltage
/// networks in percent, resistance and reactance of the fault in ohm, and
/// whether what flows elsewhere is written.
type AskedInPython = (Vec<i64>, String, bool, u8, f64, f64, bool);

/// run_network(tables, f_hz, sn_mva, init, tolerance_pu, max_iterations, signed_i0, shares_per_bus, reactive_limits, algorithm, faults=None)
///
/// Low-level entry point; use `perunit.runpp` and `perunit.calc_fault`.
#[pyfunction]
#[pyo3(signature = (tables, f_hz, sn_mva, init, tolerance_pu, max_iterations, signed_i0, shares_per_bus, reactive_limits, algorithm, faults=None))]
#[allow(clippy::too_many_arguments)]
fn run_network<'py>(
    py: Python<'py>,
    tables: &Bound<'py, PyDict>,
    f_hz: f64,
    sn_mva: f64,
    init: &str,
    tolerance_pu: f64,
    max_iterations: usize,
    signed_i0: bool,
    shares_per_bus: bool,
    reactive_limits: &str,
    algorithm: &str,
    faults: Option<AskedInPython>,
) -> PyResult<Bound<'py, PyDict>> {
    let (dc_start, by_continuation) = match init {
        "dc" => (true, false),
        "flat" => (false, false),
        "continuation" => (true, true),
        other => {
            return Err(PyValueError::new_err(format!(
                "init has to be \"dc\", \"flat\" or \"continuation\", not {other:?}"
            )));
        }
    };
    let damped = algorithm == "nr_damped";
    let decoupling = match algorithm {
        "nr" | "nr_damped" => None,
        "fdxb" => Some(Decoupling::Xb),
        "fdbx" => Some(Decoupling::Bx),
        other => {
            return Err(PyValueError::new_err(format!(
                "algorithm has to be \"nr\", \"nr_damped\", \"fdxb\" or \"fdbx\", not {other:?}"
            )));
        }
    };
    let held_rows = match reactive_limits {
        "off" => None,
        "return" => Some(HeldRows::Return),
        "stay" => Some(HeldRows::Stay),
        other => {
            return Err(PyValueError::new_err(format!(
                "reactive_limits has to be \"off\", \"return\" or \"stay\", not {other:?}"
            )));
        }
    };
    // said here too: what goes past `runpp` must not lose its limits without a word
    if held_rows.is_some() && (algorithm != "nr" || by_continuation) {
        return Err(PyValueError::new_err(
            "reactive limits are enforced with algorithm=\"nr\" and without a continuation",
        ));
    }
    if by_continuation && decoupling.is_some() {
        return Err(PyValueError::new_err(
            "init=\"continuation\" goes with Newton's method only",
        ));
    }
    let faults = faults
        .map(
            |(buses, kind, maximum, lv_tolerance_percent, r_fault_ohm, x_fault_ohm, flows)| {
                Ok::<_, PyErr>(Faults {
                    buses,
                    options: SuperpositionOptions {
                        kind: kind_of_fault(&kind)?,
                        maximum,
                        lv_tolerance_percent,
                        r_fault_ohm,
                        x_fault_ohm,
                    },
                    flows,
                })
            },
        )
        .transpose()?;
    let net = network_from(tables, f_hz, sn_mva, Purpose::PowerFlow)?;
    let compile_options = CompileOptions {
        no_load_current: if signed_i0 {
            NoLoadCurrent::Signed
        } else {
            NoLoadCurrent::Magnitude
        },
        load_shares: if shares_per_bus {
            LoadShares::PerBus
        } else {
            LoadShares::PerLoad
        },
        enforce_q_limits: held_rows.is_some(),
    };
    let options = NewtonOptions {
        tolerance_pu,
        max_iterations,
    };

    let how = How {
        dc_start,
        by_continuation,
        damped,
        decoupling,
        held_rows,
        options,
    };

    // Nothing below touches Python objects, so other Python threads may run.
    let run = py.detach(|| {
        let mut compiled = compile_with(&net, &compile_options)?;
        let mut caveats = compiled.caveats();
        let solved = match solve_network(&net, &mut compiled, &how, &mut caveats) {
            Ok(solved) => solved,
            // what is worth a word about the data may be why it failed
            Err(RunError::Solver(message)) => {
                return Ok(Run {
                    failure: Some(message),
                    caveats,
                    ..Run::default()
                });
            }
            Err(error) => return Err(error),
        };
        let mut run = Run {
            converged: solved.report.converged,
            iterations: solved.report.iterations,
            mismatch_pu: solved.report.mismatch_pu,
            level: solved.level,
            ..Run::default()
        };
        if run.converged {
            compiled.set_held_at_limits(&solved.at_limits);
            caveats.extend(compiled.caveats_of(&solved.voltages));
            if solved.in_doubt {
                caveats.extend(not_operated_at(&compiled, &solved, &how));
            }
            let flows = results(&net, &compiled, &solved.voltages);
            if let Some(faults) = &faults {
                match faults.solve(&net, &compiled, &solved.voltages, &flows) {
                    Ok((tables, more)) => {
                        run.fault_tables = tables;
                        caveats.extend(more);
                    }
                    // the power flow is what it is all the same
                    Err(error) => run.fault_failure = Some(error),
                }
            }
            run.tables = Some(flows);
        } else if let Some(found) = diagnose::<DefaultLu>(
            &compiled.problem,
            &solved.unsolved,
            &options,
            how.by_continuation,
        ) {
            let named = |miss: Miss| {
                let (name, bus) = (
                    compiled.name_of_row(miss.bus),
                    compiled.bus_beside(miss.bus),
                );
                (name, bus, miss.mismatch_pu)
            };
            let base_mva = compiled.problem.base_mva;
            let limits = compiled.reactive_limits(&net);
            let is_limited = |&row: &usize| {
                compiled.problem.bus_types[row] == BusType::Pv && limits[row].is_some()
            };
            run.has_limits = how.held_rows.is_some() && found.rows.iter().any(is_limited);
            run.limits_static = compiled.limits_static_generators(&net, &found.rows);
            run.is_a_part = !solved.unsolved.is_empty();
            run.solved_in = found.solved_in;
            let there = compiled.branches_at_rows();
            let there = there.at(&found.voltages, &found.rows);
            run.at_another_state = !there.odd_rows.is_empty();
            run.by_continuation = found.by_continuation;
            if found.solved_in.is_none() && !found.by_continuation {
                // with a tolerance above it rounding does not stop an iteration
                let why = as_good_as_zero(&compiled, &found.voltages, Some(&found.rows))
                    .filter(|why| why.rounding_mva > options.tolerance_pu * base_mva);
                let left = found.stuck_at.map_or(0.0, |miss| miss.mismatch_pu);
                run.rounding_is_all = why
                    .as_ref()
                    .is_some_and(|why| left * base_mva <= 10.0 * why.rounding_mva);
                run.as_good_as_zero = why.map(|why| (why.message, why.bus));
            }
            run.out_of_reach = found.out_of_reach && !found.by_continuation;
            run.stuck_at = found.stuck_at.map(named);
            run.at_start = found.at_start.map(named);
            // with limits it is a way for this part, whatever the others need
            let has_a_way = found.solved_in.is_some() || found.by_continuation;
            if has_a_way && run.is_a_part && how.held_rows.is_none() {
                let steps = steps_of_all(&mut compiled, &found, &options);
                run.is_no_way_for_all = steps.is_none();
                run.solved_in = run.solved_in.map(|own| steps.unwrap_or(own));
            }
        }
        run.caveats = caveats;
        Ok::<_, RunError>(run)
    })?;

    let out = PyDict::new(py);
    out.set_item("converged", run.converged)?;
    out.set_item("iterations", run.iterations)?;
    out.set_item("mismatch_pu", run.mismatch_pu)?;
    out.set_item("level", run.level)?;
    out.set_item("failure", run.failure)?;
    out.set_item("has_limits", run.has_limits)?;
    out.set_item("limits_static", run.limits_static)?;
    out.set_item("is_a_part", run.is_a_part)?;
    out.set_item("solved_in", run.solved_in)?;
    out.set_item("at_another_state", run.at_another_state)?;
    out.set_item("by_continuation", run.by_continuation)?;
    out.set_item("is_no_way_for_all", run.is_no_way_for_all)?;
    out.set_item("as_good_as_zero", run.as_good_as_zero)?;
    out.set_item("rounding_is_all", run.rounding_is_all)?;
    out.set_item("out_of_reach", run.out_of_reach)?;
    out.set_item("stuck_at", run.stuck_at)?;
    out.set_item("at_start", run.at_start)?;
    out.set_item("caveats", in_words(&run.caveats))?;
    let written = tables_to_python(py, run.tables.as_ref())?;
    out.set_item("tables", written)?;
    out.set_item(
        "fault_tables",
        fault_tables_to_python(py, &run.fault_tables)?,
    )?;
    let failure = run.fault_failure.map(PyErr::from);
    out.set_item(
        "fault_failure",
        failure.map(|error| error.into_value(py).into_any()),
    )?;
    Ok(out)
}

/// The faults asked for after a power flow.
struct Faults {
    buses: Vec<i64>,
    options: SuperpositionOptions,
    /// Whether what flows elsewhere in the network is written, which is
    /// for a fault at one bus.
    flows: bool,
}

impl Faults {
    fn solve(
        &self,
        net: &Network,
        compiled: &Compiled,
        voltages: &[Complex64],
        flows: &Results,
    ) -> Result<(Vec<ResultTable>, Vec<Caveat>), RunError> {
        let faulted =
            compile_superposition(net, compiled, voltages, flows, &self.buses, &self.options)?;
        let failed =
            |err: FaultError| RunError::Solver(err.message(|row| compiled.name_of_row(row)));
        let mut solver: LimitedFaultSolver<'_, DefaultLu> =
            LimitedFaultSolver::new(&faulted.problem).map_err(failed)?;
        let rows = faulted.rows_of(&self.buses);
        let found = rows
            .iter()
            .map(|&row| solver.solve(self.options.kind, row, &LimitedOptions::default()))
            .collect::<Result<Vec<_>, _>>()
            .map_err(failed)?;
        let at_row = |row: usize| found.get(rows.binary_search(&row).ok()?);
        let mut tables = vec![faulted.bus_results(&self.buses, &at_row)];
        if self.flows {
            tables.extend(faulted.flows(found.first()));
        }
        Ok((tables, faulted.caveats(&self.buses, &at_row)))
    }
}

/// How a power flow is to be solved.
struct How {
    dc_start: bool,
    by_continuation: bool,
    damped: bool,
    decoupling: Option<Decoupling>,
    held_rows: Option<HeldRows>,
    options: NewtonOptions,
}

/// Where an iteration stopped.
struct Solved {
    voltages: Vec<Complex64>,
    report: NewtonReport,
    /// The parts of the network that are not solved, if they are known; of a
    /// continuation those that it solved least of.
    unsolved: Vec<Part>,
    /// Share of the scheduled injections that was solved.
    level: f64,
    /// The rows whose machines ended at a reactive limit.
    at_limits: Vec<usize>,
    /// Whether it may be a solution that the network is not operated at.
    in_doubt: bool,
    /// The power flow that it is one of, if that is not the one compiled: the
    /// one with these rows held there.
    held: Option<PfProblem>,
}

/// What Python is told about a run.
#[derive(Default)]
struct Run {
    converged: bool,
    iterations: usize,
    mismatch_pu: f64,
    level: f64,
    tables: Option<Results>,
    caveats: Vec<Caveat>,
    /// Why the solver had to stop, if it had to.
    failure: Option<String>,
    /// For a run that did not converge, whether what follows is said of a part
    /// of the network that shares nothing but reference buses with the rest.
    is_a_part: bool,
    /// Whether it was to keep reactive limits of machines that hold a voltage
    /// there, and whether those of static generators change what they feed in.
    has_limits: bool,
    limits_static: bool,
    /// What an iteration with step control makes of it with every voltage
    /// held: the steps to a solution, and where the mismatch is largest: name,
    /// label of the bus, mismatch. And whether the voltage goes to nothing
    /// there under loads of a constant current that can take all of it.
    solved_in: Option<usize>,
    stuck_at: Option<(String, i64, f64)>,
    at_start: Option<(String, i64, f64)>,
    out_of_reach: bool,
    /// Whether a continuation in the load level finds a solution where step
    /// control finds none.
    by_continuation: bool,
    /// Whether the way that solves this part leaves another one unsolved.
    is_no_way_for_all: bool,
    /// Whether the solution that either found is one at which no network is
    /// operated.
    at_another_state: bool,
    /// What there is to say of an impedance that is as good as zero, and the
    /// bus it is at. And whether its rounding is all that is left.
    as_good_as_zero: Option<(String, i64)>,
    rounding_is_all: bool,
    /// The tables of the faults asked for after it.
    fault_tables: Vec<ResultTable>,
    /// Why there are none.
    fault_failure: Option<RunError>,
}

fn solve_network(
    net: &Network,
    compiled: &mut Compiled,
    how: &How,
    caveats: &mut Vec<Caveat>,
) -> Result<Solved, RunError> {
    // without them the start is as good as any
    if let Ok(magnitudes) = solve_dc::<DefaultLu>(&compiled.magnitude_problem()) {
        compiled.set_start_magnitudes(&magnitudes);
    }
    if how.by_continuation {
        return continued(compiled, &how.options);
    }
    if how.dc_start {
        dc_start(compiled, 1.0)?;
    }
    iterate(net, compiled, how, caveats)
}

/// Begins with the angles of a DC power flow, with the injections at `level`.
fn dc_start(compiled: &mut Compiled, level: f64) -> Result<(), RunError> {
    let angles = solve_dc::<DefaultLu>(&compiled.start_problem(level))
        .map_err(|err| start_failed(compiled, &err))?;
    compiled.set_start_angles(&angles);
    Ok(())
}

/// Newton's method with step control, for every part of the network by itself.
fn damped(compiled: &Compiled, options: &NewtonOptions) -> Result<Solved, RunError> {
    each_part(compiled, |part| step_controlled(&part.problem, options))
}

fn step_controlled(problem: &PfProblem, options: &NewtonOptions) -> Iterated {
    let mut solver: NewtonSolver = NewtonSolver::new(problem)?;
    let report = solver.solve_damped(problem, options)?;
    Ok(Ended::of(&solver, problem, report))
}

/// A continuation in the load level, for every part of the network by itself.
/// What it begins with last, the usual start, is the one of the problem
/// afterwards.
fn continued(compiled: &mut Compiled, options: &NewtonOptions) -> Result<Solved, RunError> {
    dc_start(compiled, 0.0)?;
    let unloaded = compiled.problem.v_start.clone();
    dc_start(compiled, 1.0)?;
    let mut levels = Vec::new();
    let mut found = each_part(compiled, |part| {
        let outcome = raised(part, &unloaded, options);
        let level = outcome.as_ref().map_or(f64::NAN, |&(level, _)| level);
        if level.is_nan() || level < 1.0 {
            levels.push(level);
        }
        outcome.map(|(_, ended)| ended)
    })?;
    // It came as far as with the part that it solved least of, and of that one
    // is to be told. A part without any level is behind all others.
    let is_behind = |a: &f64, b: &f64| a.is_nan().cmp(&b.is_nan()).then(b.total_cmp(a));
    let Some(lowest) = levels.iter().copied().max_by(is_behind) else {
        return Ok(found);
    };
    let mut levels = levels.iter();
    let is_lowest = |level: &f64| is_behind(level, &lowest).is_eq();
    found
        .unsolved
        .retain(|_| levels.next().is_some_and(is_lowest));
    Ok(Solved {
        level: lowest,
        ..found
    })
}

/// What a continuation comes to with one part of the network, and with which
/// share of its injections. It begins without any, which is not always the
/// easier network (large shunts, say). So if it solves nothing the direct way is
/// taken, with step control from the start of the part, and if it ends beyond a
/// limit of the network that is tried too.
fn raised(
    part: &Part,
    unloaded: &[Complex64],
    options: &NewtonOptions,
) -> Result<(f64, Ended), NewtonError> {
    let directly = || step_controlled(&part.problem, options);
    let reached = match solve_by_continuation::<DefaultLu>(&part.starting_from(unloaded), options) {
        Ok(reached) if !reached.level.is_nan() => reached,
        Ok(_) | Err(NewtonError::Diverged { .. }) => {
            let ended = directly()?;
            let level = if ended.report.converged {
                1.0
            } else {
                f64::NAN
            };
            return Ok((level, ended));
        }
        Err(err) => return Err(err),
    };
    if reached.is_beyond
        && let Ok(ended) = directly()
        && ended.report.converged
        && !is_beyond_a_limit(&part.problem, &ended.voltages)
    {
        return Ok((1.0, ended));
    }
    let report = NewtonReport {
        converged: reached.reached(),
        iterations: reached.iterations,
        mismatch_pu: reached.mismatch_pu,
    };
    let ended = Ended {
        voltages: reached.voltages,
        report,
        in_doubt: reached.is_beyond,
    };
    Ok((reached.level, ended))
}

/// Whether a solution of a problem is beyond a limit of its network.
fn is_beyond_a_limit(problem: &PfProblem, voltages: &[Complex64]) -> bool {
    let in_doubt = parts_in_doubt::<DefaultLu>(problem, voltages);
    in_doubt.iter().any(|found| found.is_beyond)
}

/// What there is to say of the parts of the network that are at a solution
/// which it is not operated at: whether there is another one, as a continuation
/// finds it.
fn not_operated_at(compiled: &Compiled, solved: &Solved, how: &How) -> Vec<Caveat> {
    let problem = solved.held.as_ref().unwrap_or(&compiled.problem);
    let in_doubt = parts_in_doubt::<DefaultLu>(problem, &solved.voltages);
    if in_doubt.is_empty() {
        return Vec::new();
    }
    // What is good enough for a large tolerance can be on the other side of a
    // limit, and is not what another way comes to.
    let options = NewtonOptions {
        tolerance_pu: how.options.tolerance_pu.min(1e-8),
        max_iterations: how.options.max_iterations.max(STEPS),
    };
    let mut voltages = solved.voltages.clone();
    for InDoubt { part, .. } in &in_doubt {
        let ended = step_controlled(&part.starting_from(&solved.voltages), &options);
        if let Ok(ended) = ended.as_ref()
            && ended.report.converged
        {
            for (&row, &v) in part.rows.iter().zip(&ended.voltages) {
                voltages[row] = v;
            }
        }
    }

    // the two starts of `continued`; without the angles any is as good
    let mut started = compiled.clone();
    let mut start = |level| {
        let _ = dc_start(&mut started, level);
        started.problem.v_start.clone()
    };
    let (unloaded, usual) = (start(0.0), start(1.0));
    let instead = |found: InDoubt| {
        let from_nothing = found.part.starting_from(&unloaded);
        let mut beyond = Beyond {
            rows: found.part.rows.clone(),
            level: f64::NAN,
            voltages: from_nothing.v_start.clone(),
        };
        if found.is_beyond && how.held_rows.is_some() {
            return Some(beyond);
        }
        let part = Part {
            problem: found.part.starting_from(&usual),
            ..found.part
        };
        let is_sound = |ended: &Ended| match found.is_beyond {
            true => !is_beyond_a_limit(&part.problem, &ended.voltages),
            // of two that are in doubt neither speaks against the other
            false => !ended.in_doubt,
        };
        if let Ok((level, ended)) = raised(&part, &unloaded, &options)
            && level >= 1.0
            && is_sound(&ended)
        {
            (beyond.level, beyond.voltages) = (level, ended.voltages);
        } else if let Ok(reached) = solve_up_to_a_limit::<DefaultLu>(&from_nothing, &options)
            && reached.level < 1.0
        {
            (beyond.level, beyond.voltages) = (reached.level, reached.voltages);
        }
        // if it is not beyond a limit only another solution speaks against it
        (found.is_beyond || beyond.level >= 1.0).then_some(beyond)
    };
    let in_doubt = parts_in_doubt::<DefaultLu>(problem, &voltages);
    let beyond: Vec<Beyond> = in_doubt.into_iter().filter_map(instead).collect();
    let limits = how.held_rows.map(|held_rows| match held_rows {
        HeldRows::Return => LimitsKept::BySearch,
        HeldRows::Stay => LimitsKept::ForGood,
    });
    compiled.caveats_not_operated_at(&voltages, &beyond, limits)
}

/// How many steps the part of the network takes that takes the most, if the
/// way that solves the one that was found solves them all.
fn steps_of_all(
    compiled: &mut Compiled,
    found: &Diagnosis,
    options: &NewtonOptions,
) -> Option<usize> {
    let with = |max_iterations| NewtonOptions {
        max_iterations,
        ..*options
    };
    let all = match found.solved_in {
        Some(_) => damped(compiled, &with(options.max_iterations.max(STEPS))),
        None => continued(compiled, &with(ITERATIONS)),
    };
    let report = all.ok()?.report;
    report.converged.then_some(report.iterations)
}

/// Where an iteration ended.
struct Ended {
    voltages: Vec<Complex64>,
    /// What it came to.
    report: NewtonReport,
    /// [`Solved::in_doubt`].
    in_doubt: bool,
}

type Iterated = Result<Ended, NewtonError>;

impl Ended {
    fn of(solver: &NewtonSolver, problem: &PfProblem, report: NewtonReport) -> Self {
        Self {
            voltages: solver.voltages().to_vec(),
            report,
            in_doubt: report.converged && solver.is_in_doubt(problem),
        }
    }
}

fn each_part(
    compiled: &Compiled,
    mut solve: impl FnMut(&Part) -> Iterated,
) -> Result<Solved, RunError> {
    let mut in_doubt = false;
    let found = solve_each_part(&compiled.problem, |part| {
        let ended = solve(part)?;
        in_doubt |= ended.in_doubt;
        Ok((ended.voltages, ended.report))
    });
    let found = found.map_err(|err| newton_failed(compiled, &err))?;
    Ok(Solved {
        voltages: found.voltages,
        report: found.report,
        unsolved: found.unsolved,
        level: 1.0,
        at_limits: Vec::new(),
        in_doubt,
        held: None,
    })
}

/// The same iteration for all parts of the network, which do not act on each
/// other in it. Which of them it does not solve is only asked if it has not
/// converged. If it solves every one by itself that is the solution: with a
/// large tolerance one that is within it at the start can leave it while the
/// others go on.
fn at_once(
    compiled: &Compiled,
    iterate: impl Fn(&PfProblem, Option<&Part>) -> Iterated,
) -> Result<Solved, RunError> {
    let found = stopped(compiled, iterate(&compiled.problem, None))?;
    if found.report.converged || parts(&compiled.problem).is_empty() {
        return Ok(found);
    }
    let alone = each_part(compiled, |part| {
        // whatever stops one, it is not solved
        let outcome = iterate(&part.problem, Some(part));
        outcome.map_err(|_| NewtonError::Diverged { iteration: 0 })
    })?;
    Ok(match alone.report.converged {
        true => alone,
        false => Solved {
            unsolved: alone.unsolved,
            ..found
        },
    })
}

/// What an iteration came to. One whose mismatch overflowed did not
/// converge, like one that ran out of steps.
fn stopped(compiled: &Compiled, outcome: Iterated) -> Result<Solved, RunError> {
    match outcome {
        Ok(ended) => Ok(Solved {
            voltages: ended.voltages,
            report: ended.report,
            unsolved: Vec::new(),
            level: 1.0,
            at_limits: Vec::new(),
            in_doubt: ended.in_doubt,
            held: None,
        }),
        Err(NewtonError::Diverged { iteration }) => Ok(Solved {
            voltages: compiled.problem.v_start.clone(),
            report: NewtonReport {
                converged: false,
                iterations: iteration,
                mismatch_pu: f64::INFINITY,
            },
            unsolved: Vec::new(),
            level: 1.0,
            at_limits: Vec::new(),
            in_doubt: false,
            held: None,
        }),
        Err(err) => Err(newton_failed(compiled, &err)),
    }
}

fn iterate(
    net: &Network,
    compiled: &Compiled,
    how: &How,
    caveats: &mut Vec<Caveat>,
) -> Result<Solved, RunError> {
    let options = &how.options;
    if how.damped {
        return damped(compiled, options);
    }
    if let Some(variant) = how.decoupling {
        let matrices = compiled.decoupled_matrices(variant)?;
        return at_once(compiled, |problem, part| {
            let of_part = part.map(|part| DecoupledMatrices {
                b_p: part.of_matrix(&matrices.b_p),
                b_q: part.of_matrix(&matrices.b_q),
            });
            let matrices = of_part.as_ref().unwrap_or(&matrices);
            let solved = solve_decoupled::<DefaultLu>(problem, matrices, options)?;
            Ok(Ended {
                voltages: solved.voltages,
                report: solved.report,
                // it has no Jacobian to tell
                in_doubt: true,
            })
        });
    }
    let Some(held_rows) = how.held_rows else {
        return at_once(compiled, |problem, _| {
            let mut solver: NewtonSolver = NewtonSolver::new(problem)?;
            let report = solver.solve(problem, options)?;
            Ok(Ended::of(&solver, problem, report))
        });
    };
    let counted: Vec<Option<CountedDemand>> = compiled
        .counted_reactive_demand()
        .into_iter()
        .map(|at_row| at_row.map(|(q_pu, q_per_v2_pu)| CountedDemand { q_pu, q_per_v2_pu }))
        .collect();
    let limits = ReactiveLimits {
        ranges: &compiled.reactive_limits(net),
        counted: &counted,
        magnitudes: Some(&compiled.magnitude_problem()),
    };
    let (mut at_limits, mut unsolved, mut held) = (Vec::new(), Vec::new(), None);
    let branches = compiled.branches_at_rows();
    let appraise = |voltages: &[Complex64], rows: &[usize]| {
        let there = branches.at(voltages, rows);
        Appraisal {
            odd_rows: there.odd_rows,
            losses_pu: there.lost_pu,
            fed_in_pu: there.fed_in_pu,
        }
    };
    let outcome = solve_with_reactive_limits::<DefaultLu>(
        &compiled.problem,
        &limits,
        held_rows,
        options,
        &appraise,
    );
    let outcome = outcome.map(|solved| {
        at_limits = solved.limited.iter().map(|limited| limited.row).collect();
        held = (solved.in_doubt).then(|| solved.of_problem(&compiled.problem));
        if !solved.against_setpoint.is_empty() {
            let bus_of_row = &compiled.provenance.bus_of_row;
            let rows = solved.against_setpoint.iter();
            caveats.push(Caveat::HeldAgainstSetpoint(
                rows.map(|&row| bus_of_row[row]).collect(),
            ));
        }
        unsolved = solved.unsolved;
        let mut report = solved.report;
        report.iterations = solved.iterations;
        Ended {
            voltages: solved.voltages,
            report,
            in_doubt: solved.in_doubt,
        }
    });
    Ok(Solved {
        at_limits,
        unsolved,
        held,
        ..stopped(compiled, outcome)?
    })
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("__version__", env!("CARGO_PKG_VERSION"))?;
    module.add("SolverError", module.py().get_type::<SolverError>())?;
    module.add("NetworkError", module.py().get_type::<NetworkError>())?;
    module.add(
        "NOT_MODELLED",
        perunit::io::pandapower::NOT_MODELLED.to_vec(),
    )?;
    module.add("FORMAT_MAJOR", perunit::io::pandapower::FORMAT_MAJOR)?;
    module.add(
        "RENAMED_COLUMNS",
        perunit::io::pandapower::RENAMED_COLUMNS.to_vec(),
    )?;
    module.add(
        "MISSING_TEXT",
        perunit::io::pandapower::MISSING_TEXT.to_vec(),
    )?;
    module.add(
        "CAPABILITY_CURVES",
        perunit::io::pandapower::CAPABILITY_CURVES.to_vec(),
    )?;
    module.add_function(wrap_pyfunction!(newton_pf, module)?)?;
    module.add_function(wrap_pyfunction!(schema, module)?)?;
    module.add_function(wrap_pyfunction!(defaults, module)?)?;
    module.add_function(wrap_pyfunction!(result_schema, module)?)?;
    module.add_function(wrap_pyfunction!(run_network, module)?)?;
    module.add_function(wrap_pyfunction!(run_dc, module)?)?;
    module.add_function(wrap_pyfunction!(run_short_circuit, module)?)?;
    module.add_function(wrap_pyfunction!(run_unbalanced_short_circuit, module)?)?;
    Ok(())
}

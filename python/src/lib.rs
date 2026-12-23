//! Python bindings of perunit.
//!
//! The Python package is `perunit`; this extension module is `perunit._native`
//! and is wrapped by pure-Python code that validates and converts arguments.

use numpy::{Complex64, PyArray1, PyReadonlyArray1};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use perunit::compile::{
    CompileError, CompileOptions, Decoupling, LoadShares, NoLoadCurrent, RESULT_TABLES,
    compile_with, dc_results, results,
};
use perunit::control::{CountedDemand, solve_with_reactive_limits};
use perunit::model::{
    Bus, Column, ColumnKind, Dcline, Earthing, ExtGrid, Fill, Gen, Impedance, Line, Load, Motor,
    Network, Sgen, Shunt, ShuntCharacteristic, Storage, Switch, Table, Trafo, Trafo3w,
    TrafoCharacteristic, Ward, Xward,
};
use perunit::numeric::{BusType, CscMatrix, PfProblem};
use perunit::solve::continuation::solve_by_continuation;
use perunit::solve::dc::{DcError, solve_dc};
use perunit::solve::decoupled::solve_decoupled;
use perunit::solve::linear::DefaultLu;
use perunit::solve::newton::{NewtonError, NewtonOptions, NewtonReport, NewtonSolver};

pyo3::create_exception!(
    _native,
    SolverError,
    PyRuntimeError,
    "The solver had to stop: singular Jacobian or divergence to non-finite values."
);

pyo3::create_exception!(
    _native,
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

/// One table of the model from a dictionary `{"index": int64 array, column: array, ...}`.
/// Columns the dictionary does not have take their default.
fn table_from<T: Table>(tables: &Bound<'_, PyDict>) -> PyResult<T> {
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

/// schema()
///
/// The tables and columns perunit reads: `{table: [(column, kind, required)]}`.
#[pyfunction]
fn schema(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    let schema = PyDict::new(py);
    schema.set_item(Bus::NAME, columns_of::<Bus>(py)?)?;
    schema.set_item(Line::NAME, columns_of::<Line>(py)?)?;
    schema.set_item(Trafo::NAME, columns_of::<Trafo>(py)?)?;
    schema.set_item(Load::NAME, columns_of::<Load>(py)?)?;
    schema.set_item(Sgen::NAME, columns_of::<Sgen>(py)?)?;
    schema.set_item(Gen::NAME, columns_of::<Gen>(py)?)?;
    schema.set_item(ExtGrid::NAME, columns_of::<ExtGrid>(py)?)?;
    schema.set_item(Shunt::NAME, columns_of::<Shunt>(py)?)?;
    schema.set_item(Switch::NAME, columns_of::<Switch>(py)?)?;
    schema.set_item(Trafo3w::NAME, columns_of::<Trafo3w>(py)?)?;
    schema.set_item(Impedance::NAME, columns_of::<Impedance>(py)?)?;
    schema.set_item(Ward::NAME, columns_of::<Ward>(py)?)?;
    schema.set_item(Xward::NAME, columns_of::<Xward>(py)?)?;
    schema.set_item(Storage::NAME, columns_of::<Storage>(py)?)?;
    schema.set_item(Motor::NAME, columns_of::<Motor>(py)?)?;
    schema.set_item(Dcline::NAME, columns_of::<Dcline>(py)?)?;
    schema.set_item(Earthing::NAME, columns_of::<Earthing>(py)?)?;
    schema.set_item(
        TrafoCharacteristic::NAME,
        columns_of::<TrafoCharacteristic>(py)?,
    )?;
    schema.set_item(
        ShuntCharacteristic::NAME,
        columns_of::<ShuntCharacteristic>(py)?,
    )?;
    Ok(schema)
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

/// What can go wrong between the tables and the voltages.
enum RunError {
    Compile(CompileError),
    Start(DcError),
    Newton(NewtonError),
}

impl From<CompileError> for RunError {
    fn from(err: CompileError) -> Self {
        RunError::Compile(err)
    }
}

impl From<DcError> for RunError {
    fn from(err: DcError) -> Self {
        RunError::Start(err)
    }
}

impl From<NewtonError> for RunError {
    fn from(err: NewtonError) -> Self {
        RunError::Newton(err)
    }
}

/// The network behind the tables Python hands over.
fn network_from(tables: &Bound<'_, PyDict>, f_hz: f64, sn_mva: f64) -> PyResult<Network> {
    Ok(Network {
        name: None,
        f_hz,
        sn_mva,
        buses: table_from(tables)?,
        lines: table_from(tables)?,
        trafos: table_from(tables)?,
        loads: table_from(tables)?,
        sgens: table_from(tables)?,
        gens: table_from(tables)?,
        ext_grids: table_from(tables)?,
        shunts: table_from(tables)?,
        switches: table_from(tables)?,
        trafo3ws: table_from(tables)?,
        impedances: table_from(tables)?,
        wards: table_from(tables)?,
        xwards: table_from(tables)?,
        storages: table_from(tables)?,
        motors: table_from(tables)?,
        dclines: table_from(tables)?,
        earthings: table_from(tables)?,
        trafo_characteristics: table_from(tables)?,
        shunt_characteristics: table_from(tables)?,
    })
}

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
) -> PyResult<Bound<'py, PyDict>> {
    let net = network_from(tables, f_hz, sn_mva)?;
    let options = CompileOptions {
        no_load_current: if signed_i0 {
            NoLoadCurrent::Signed
        } else {
            NoLoadCurrent::Magnitude
        },
        ..CompileOptions::default()
    };
    let outcome = py.detach(|| {
        let compiled = compile_with(&net, &options)?;
        let angles = solve_dc::<DefaultLu>(&compiled.dc_problem()?)?;
        Ok::<_, RunError>(dc_results(&net, &compiled, &angles))
    });
    match outcome {
        Ok(tables) => tables_to_python(py, Some(&tables)),
        Err(RunError::Compile(err)) => Err(NetworkError::new_err(err.to_string())),
        Err(RunError::Start(err)) => Err(SolverError::new_err(err.to_string())),
        Err(RunError::Newton(err)) => Err(SolverError::new_err(err.to_string())),
    }
}

/// run_short_circuit(tables, f_hz, sn_mva, buses, maximum, lv_tol_percent, kt_at_minimum, r_fault_ohm, x_fault_ohm, method, peak, thermal_s, branch_results)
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
    branch_results: bool,
) -> PyResult<Bound<'py, PyDict>> {
    use perunit::compile::short_circuit::{
        BranchFault, BranchResults, Fault, FaultValues, ShortCircuitOptions, Variant,
        compile_short_circuit,
    };
    use perunit::solve::fault::{FaultError, solve_faults};

    let net = network_from(tables, f_hz, sn_mva)?;
    let options = ShortCircuitOptions {
        fault: Fault {
            maximum,
            lv_tolerance_percent: lv_tol_percent,
            correct_transformers_at_minimum: kt_at_minimum,
        },
        r_fault_ohm,
        x_fault_ohm,
        variant: Variant::Outside,
    };
    let currents = fault_currents(method, peak, thermal_s)?;
    enum Failure {
        Compile(CompileError),
        Fault(FaultError),
    }
    let outcome = py.detach(|| {
        // A network with power station units is one network for the faults
        // outside them and one for each bus of a unit's generator: each is
        // compiled and solved for its own buses, and writes their rows.
        let outside = compile_short_circuit(&net, &options).map_err(Failure::Compile)?;
        let variants = outside.variants_of(&buses);
        let mut outside = Some(outside);
        let mut bus_table: Option<perunit::compile::ResultTable> = None;
        let mut branches: Option<BranchResults> = None;
        for variant in variants {
            let compiled = match (variant, outside.take()) {
                (Variant::Outside, Some(compiled)) => compiled,
                _ => {
                    let options = ShortCircuitOptions { variant, ..options };
                    compile_short_circuit(&net, &options).map_err(Failure::Compile)?
                }
            };
            let rows = compiled.rows_of(&buses);
            let study = solve_faults::<DefaultLu>(&compiled.problem, &rows, branch_results)
                .map_err(Failure::Fault)?;
            let at_row = |row: usize| {
                let k = rows.binary_search(&row).ok()?;
                let fault = &study.faults[k];
                Some(FaultValues {
                    impedance: fault.impedance,
                    from_voltage_source: fault.from_voltage_source,
                    from_current_sources: fault.from_current_sources,
                    r_over_x_equivalent_frequency: fault.r_over_x_equivalent_frequency,
                })
            };
            let table = compiled.bus_results(&net, &buses, &at_row, &currents);
            match bus_table.as_mut() {
                Some(merged) => merged.fill_from(&table),
                None => bus_table = Some(table),
            }
            // the branches for the one fault asked for, from its network
            if let (true, [fault]) = (branch_results, &study.faults[..]) {
                branches = Some(compiled.branch_results(
                    &net,
                    &BranchFault {
                        row: fault.row,
                        values: at_row(fault.row).expect("the row that was solved"),
                        transfer: fault.transfer.as_deref().expect("asked for"),
                        source_voltages: &study.source_voltages,
                    },
                    &currents,
                ));
            }
        }
        let mut tables = vec![bus_table.expect("at least one network")];
        if branch_results {
            // NaN if the bus of the fault has no voltage
            let branches =
                branches.unwrap_or_else(|| BranchResults::without_fault(&net, &currents));
            tables.extend([branches.lines, branches.trafos, branches.trafo3ws]);
        }
        Ok(tables)
    });
    let tables = match outcome {
        Ok(tables) => tables,
        Err(Failure::Compile(err)) => return Err(NetworkError::new_err(err.to_string())),
        Err(Failure::Fault(err)) => return Err(SolverError::new_err(err.to_string())),
    };
    fault_tables_to_python(py, &tables)
}

/// The tables of a short-circuit calculation as `{name: {"index", "columns"}}`.
fn fault_tables_to_python<'py>(
    py: Python<'py>,
    tables: &[perunit::compile::ResultTable],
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

/// How the peak and the thermal equivalent current are found.
fn fault_currents(
    method: &str,
    peak: bool,
    thermal_s: Option<f64>,
) -> PyResult<perunit::compile::short_circuit::Currents> {
    use perunit::compile::short_circuit::{Currents, PeakMethod};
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
    })
}

/// run_unbalanced_short_circuit(tables, f_hz, sn_mva, buses, kind, maximum, lv_tol_percent, kt_at_minimum, r_fault_ohm, x_fault_ohm, method, peak, thermal_s, branch_results)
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
    branch_results: bool,
) -> PyResult<Bound<'py, PyDict>> {
    use perunit::compile::sequence::compile_sequence_for;
    use perunit::compile::sequence_results::{
        SequenceBranchFault, SequenceBranchResults, SequenceFaultValues,
    };
    use perunit::compile::short_circuit::{Fault, ShortCircuitOptions, Variant};
    use perunit::numeric::FaultKind;
    use perunit::solve::fault::{FaultError, solve_unbalanced};

    let kind = match kind {
        "1ph" => FaultKind::LineToEarth,
        "2ph" => FaultKind::LineToLine,
        "2ph-g" => FaultKind::LineToLineToEarth,
        other => {
            return Err(PyValueError::new_err(format!(
                "unknown kind of fault {other:?}"
            )));
        }
    };
    let net = network_from(tables, f_hz, sn_mva)?;
    let options = ShortCircuitOptions {
        fault: Fault {
            maximum,
            lv_tolerance_percent: lv_tol_percent,
            correct_transformers_at_minimum: kt_at_minimum,
        },
        r_fault_ohm,
        x_fault_ohm,
        variant: Variant::Outside,
    };
    let currents = fault_currents(method, peak, thermal_s)?;
    enum Failure {
        Compile(CompileError),
        Fault(FaultError),
    }
    let outcome = py.detach(|| {
        let zero = kind != FaultKind::LineToLine;
        // one network for the faults outside power station units, one for
        // each bus of a unit's generator, as for three-phase faults
        let outside = compile_sequence_for(&net, &options, zero).map_err(Failure::Compile)?;
        let variants = outside.variants_of(&buses);
        let left_out = outside.positive.problem.current_sources.len();
        let mut outside = Some(outside);
        let mut bus_table: Option<perunit::compile::ResultTable> = None;
        let mut branches: Option<SequenceBranchResults> = None;
        for variant in variants {
            let compiled = match (variant, outside.take()) {
                (Variant::Outside, Some(compiled)) => compiled,
                _ => {
                    let options = ShortCircuitOptions { variant, ..options };
                    compile_sequence_for(&net, &options, zero).map_err(Failure::Compile)?
                }
            };
            let rows = compiled.rows_of(&buses);
            let faults =
                solve_unbalanced::<DefaultLu>(&compiled.problem(), kind, &rows, branch_results)
                    .map_err(Failure::Fault)?;
            let at_row = |row: usize| {
                let k = rows.binary_search(&row).ok()?;
                let fault = faults.get(k)?;
                Some(SequenceFaultValues {
                    kind,
                    z: fault.z,
                    z0: fault.z0,
                    i: fault.i,
                    r_over_x_equivalent_frequency: fault.r_over_x_equivalent_frequency,
                })
            };
            let table = compiled.bus_results(&net, &buses, kind, &at_row, &currents);
            match bus_table.as_mut() {
                Some(merged) => merged.fill_from(&table),
                None => bus_table = Some(table),
            }
            // the branches for the one fault asked for, from its network
            if let (true, [fault]) = (branch_results, &faults[..]) {
                let [zero, positive, negative] = fault.transfer.as_ref().expect("asked for");
                branches = Some(compiled.branch_results(
                    &net,
                    &SequenceBranchFault {
                        row: fault.row,
                        values: at_row(fault.row).expect("the row that was solved"),
                        transfer: [zero, positive, negative],
                    },
                    &currents,
                ));
            }
        }
        let mut tables = vec![bus_table.expect("at least one network")];
        if branch_results {
            // NaN if the bus of the fault has no voltage
            let branches =
                branches.unwrap_or_else(|| SequenceBranchResults::without_fault(&net, &currents));
            tables.extend([
                branches.lines,
                branches.trafos,
                branches.trafo3ws,
                branches.earthings,
                branches.voltages,
            ]);
        }
        Ok((tables, left_out))
    });
    match outcome {
        Ok((tables, left_out)) => {
            if left_out > 0 {
                PyErr::warn(
                    py,
                    &py.get_type::<pyo3::exceptions::PyUserWarning>(),
                    c"what converters feed into an unbalanced fault is not modelled: \
                      the static generators that are sources of current are left out, \
                      and the currents are lower than with them",
                    2,
                )?;
            }
            fault_tables_to_python(py, &tables)
        }
        Err(Failure::Compile(err)) => Err(NetworkError::new_err(err.to_string())),
        Err(Failure::Fault(err)) => Err(SolverError::new_err(err.to_string())),
    }
}

/// run_network(tables, f_hz, sn_mva, init, tolerance_pu, max_iterations, signed_i0, shares_per_bus, enforce_q_lims, algorithm)
///
/// Low-level entry point; use `perunit.runpp`.
#[pyfunction]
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
    enforce_q_lims: bool,
    algorithm: &str,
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
    let net = network_from(tables, f_hz, sn_mva)?;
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
        enforce_q_limits: enforce_q_lims,
    };
    let options = NewtonOptions {
        tolerance_pu,
        max_iterations,
    };

    // Nothing below touches Python objects, so other Python threads may run.
    let outcome = py.detach(|| {
        let mut compiled = compile_with(&net, &compile_options)?;
        if dc_start {
            // a continuation starts from the network without injections
            let level = if by_continuation { 0.0 } else { 1.0 };
            let angles = solve_dc::<DefaultLu>(&compiled.dc_problem_at(level)?)?;
            compiled.set_start_angles(&angles);
        }
        // Without limits every row is free, and this is one plain solve.
        let limits = if enforce_q_lims {
            compiled.reactive_limits(&net)
        } else {
            vec![None; compiled.problem.n_bus()]
        };
        let mut level = 1.0;
        let (voltages, report) = match decoupling {
            None if by_continuation => {
                let reached = solve_by_continuation::<DefaultLu>(&compiled.problem, &options)?;
                level = reached.level;
                if level.is_nan() {
                    // The network without injections is not always the
                    // easier one (large shunts, say). Then the direct way,
                    // with step control, from the usual start.
                    let angles = solve_dc::<DefaultLu>(&compiled.dc_problem()?)?;
                    compiled.set_start_angles(&angles);
                    let mut solver: NewtonSolver = NewtonSolver::new(&compiled.problem)?;
                    let report = solver.solve_damped(&compiled.problem, &options)?;
                    if report.converged {
                        level = 1.0;
                    }
                    (solver.voltages().to_vec(), report)
                } else {
                    let report = NewtonReport {
                        converged: reached.reached(),
                        iterations: reached.iterations,
                        mismatch_pu: reached.mismatch_pu,
                    };
                    (reached.voltages, report)
                }
            }
            None if damped => {
                let mut solver: NewtonSolver = NewtonSolver::new(&compiled.problem)?;
                let report = solver.solve_damped(&compiled.problem, &options)?;
                (solver.voltages().to_vec(), report)
            }
            Some(variant) => {
                let matrices = compiled.decoupled_matrices(variant);
                let solved = solve_decoupled::<DefaultLu>(&compiled.problem, &matrices, &options)?;
                (solved.voltages, solved.report)
            }
            None => {
                let counted: Vec<Option<CountedDemand>> = if enforce_q_lims {
                    compiled
                        .counted_reactive_demand()
                        .into_iter()
                        .map(|at_row| {
                            at_row.map(|(q_pu, q_per_v2_pu)| CountedDemand { q_pu, q_per_v2_pu })
                        })
                        .collect()
                } else {
                    Vec::new()
                };
                let solved = solve_with_reactive_limits::<DefaultLu>(
                    &compiled.problem,
                    &limits,
                    &counted,
                    &options,
                )?;
                let mut report = solved.report;
                report.iterations = solved.iterations;
                (solved.voltages, report)
            }
        };
        let tables = report
            .converged
            .then(|| results(&net, &compiled, &voltages));
        Ok::<_, RunError>((report, tables, level))
    });
    let (report, tables, level) = match outcome {
        Ok(done) => done,
        Err(RunError::Compile(err)) => return Err(NetworkError::new_err(err.to_string())),
        Err(RunError::Newton(
            err @ (NewtonError::Problem(_)
            | NewtonError::IsolatedBus { .. }
            | NewtonError::IslandWithoutReference { .. }),
        )) => {
            return Err(NetworkError::new_err(err.to_string()));
        }
        Err(RunError::Start(err)) => {
            return Err(SolverError::new_err(format!("the DC start failed: {err}")));
        }
        Err(RunError::Newton(err)) => return Err(SolverError::new_err(err.to_string())),
    };

    let out = PyDict::new(py);
    out.set_item("converged", report.converged)?;
    out.set_item("iterations", report.iterations)?;
    out.set_item("mismatch_pu", report.mismatch_pu)?;
    out.set_item("level", level)?;
    let written = tables_to_python(py, tables.as_ref())?;
    out.set_item("tables", written)?;
    Ok(out)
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
    module.add_function(wrap_pyfunction!(newton_pf, module)?)?;
    module.add_function(wrap_pyfunction!(schema, module)?)?;
    module.add_function(wrap_pyfunction!(result_schema, module)?)?;
    module.add_function(wrap_pyfunction!(run_network, module)?)?;
    module.add_function(wrap_pyfunction!(run_dc, module)?)?;
    module.add_function(wrap_pyfunction!(run_short_circuit, module)?)?;
    module.add_function(wrap_pyfunction!(run_unbalanced_short_circuit, module)?)?;
    Ok(())
}

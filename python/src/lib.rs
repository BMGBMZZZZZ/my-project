//! Python bindings of perunit.
//!
//! The Python package is `perunit`; this extension module is `perunit._native`
//! and is wrapped by pure-Python code that validates and converts arguments.

use numpy::{Complex64, PyArray1, PyReadonlyArray1};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;

use perunit::numeric::{BusType, CscMatrix, PfProblem};
use perunit::solve::newton::{NewtonError, NewtonOptions, NewtonSolver};

pyo3::create_exception!(
    _native,
    SolverError,
    PyRuntimeError,
    "The solver had to stop: singular Jacobian or divergence to non-finite values."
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

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("__version__", env!("CARGO_PKG_VERSION"))?;
    module.add("SolverError", module.py().get_type::<SolverError>())?;
    module.add_function(wrap_pyfunction!(newton_pf, module)?)?;
    Ok(())
}

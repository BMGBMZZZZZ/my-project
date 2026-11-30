//! Feasibility experiment: the perunit solver kernel as a WebAssembly module.
//!
//! Exposes the Newton kernel through a few C-ABI functions, with no
//! wasm-bindgen and no generated JavaScript, so that the module's import list
//! shows exactly what the kernel needs from its host (the answer should be:
//! nothing). `run.mjs` loads the module in Node, `run_browser.mjs` in Chromium;
//! both solve the pandapower reference cases and compare the voltages.
//!
//! This is a probe, not the future browser API.
#![allow(unsafe_code)]

use std::alloc::{Layout, alloc, dealloc};
use std::slice;

use perunit::numeric::{BusType, Complex64, CscMatrix, PfProblem};
use perunit::solve::newton::{NewtonError, NewtonOptions, NewtonSolver};

/// Alignment of every buffer handed out by [`pu_alloc`]: enough for `f64`.
const ALIGN: usize = 8;

/// The iteration limit was reached.
const NOT_CONVERGED: i32 = -1;
/// The arrays do not describe a valid problem.
const INVALID_INPUT: i32 = -2;
/// The solver stopped with an error (singular Jacobian, divergence).
const SOLVER_ERROR: i32 = -3;

/// Allocates `bytes` bytes inside the module's memory, aligned for `f64`.
/// Returns null if `bytes` is zero or the allocation fails.
#[unsafe(no_mangle)]
pub extern "C" fn pu_alloc(bytes: usize) -> *mut u8 {
    match Layout::from_size_align(bytes, ALIGN) {
        // SAFETY: the layout has a non-zero size.
        Ok(layout) if bytes > 0 => unsafe { alloc(layout) },
        _ => std::ptr::null_mut(),
    }
}

/// Frees a buffer obtained from [`pu_alloc`].
///
/// # Safety
///
/// `ptr` must come from `pu_alloc(bytes)` with the same `bytes` and must not
/// have been freed already.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pu_free(ptr: *mut u8, bytes: usize) {
    if let (false, Ok(layout)) = (ptr.is_null(), Layout::from_size_align(bytes, ALIGN)) {
        // SAFETY: guaranteed by the caller.
        unsafe { dealloc(ptr, layout) };
    }
}

/// Runs a Newton-Raphson power flow.
///
/// The admittance matrix is given in CSC form (`col_ptr` with `n + 1` entries,
/// `row_idx`, `y_re`, `y_im` with `nnz` entries each); `bus_type` holds 0 for a
/// reference bus, 1 for PV, 2 for PQ. `v_re` / `v_im` hold the start voltages
/// on entry and the solution on return.
///
/// The problem is solved `repeat` times with one solver object, which lets the
/// host time a solve with and without the one-off structure analysis.
///
/// Returns the number of Newton steps of the last solve, or a negative code:
/// -1 not converged, -2 invalid input, -3 solver error.
///
/// # Safety
///
/// Every pointer must be valid for the stated number of elements, `f64`
/// pointers must be 8-byte aligned and `u32` pointers 4-byte aligned.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pu_newton(
    n: usize,
    nnz: usize,
    col_ptr: *const u32,
    row_idx: *const u32,
    y_re: *const f64,
    y_im: *const f64,
    s_re: *const f64,
    s_im: *const f64,
    bus_type: *const u8,
    v_re: *mut f64,
    v_im: *mut f64,
    tolerance_pu: f64,
    max_iterations: u32,
    repeat: u32,
) -> i32 {
    // SAFETY: guaranteed by the caller.
    let (col_ptr, row_idx, y_re, y_im, s_re, s_im, bus_type, v_re, v_im) = unsafe {
        (
            slice::from_raw_parts(col_ptr, n + 1),
            slice::from_raw_parts(row_idx, nnz),
            slice::from_raw_parts(y_re, nnz),
            slice::from_raw_parts(y_im, nnz),
            slice::from_raw_parts(s_re, n),
            slice::from_raw_parts(s_im, n),
            slice::from_raw_parts(bus_type, n),
            slice::from_raw_parts_mut(v_re, n),
            slice::from_raw_parts_mut(v_im, n),
        )
    };

    let complex = |re: &[f64], im: &[f64]| -> Vec<Complex64> {
        re.iter()
            .zip(im)
            .map(|(&re, &im)| Complex64::new(re, im))
            .collect()
    };
    let Ok(ybus) = CscMatrix::try_new(
        n,
        n,
        col_ptr.iter().map(|&p| p as usize).collect(),
        row_idx.iter().map(|&r| r as usize).collect(),
        complex(y_re, y_im),
    ) else {
        return INVALID_INPUT;
    };
    let Some(bus_types) = bus_type
        .iter()
        .map(|&code| match code {
            0 => Some(BusType::Ref),
            1 => Some(BusType::Pv),
            2 => Some(BusType::Pq),
            _ => None,
        })
        .collect::<Option<Vec<_>>>()
    else {
        return INVALID_INPUT;
    };
    let problem = PfProblem {
        base_mva: 1.0,
        ybus,
        bus_types,
        s_sched: complex(s_re, s_im),
        v_start: complex(v_re, v_im),
        i_sched: Vec::new(),
    };

    let options = NewtonOptions {
        tolerance_pu,
        max_iterations: max_iterations as usize,
    };
    let mut solver: NewtonSolver = match NewtonSolver::new(&problem) {
        Ok(solver) => solver,
        Err(
            NewtonError::Problem(_)
            | NewtonError::IsolatedBus { .. }
            | NewtonError::IslandWithoutReference { .. },
        ) => return INVALID_INPUT,
        Err(_) => return SOLVER_ERROR,
    };
    let mut outcome = SOLVER_ERROR;
    for _ in 0..repeat.max(1) {
        outcome = match solver.solve(&problem, &options) {
            Ok(report) if report.converged => i32::try_from(report.iterations).unwrap_or(i32::MAX),
            Ok(_) => NOT_CONVERGED,
            Err(_) => SOLVER_ERROR,
        };
    }
    for (bus, v) in solver.voltages().iter().enumerate() {
        v_re[bus] = v.re;
        v_im[bus] = v.im;
    }
    outcome
}

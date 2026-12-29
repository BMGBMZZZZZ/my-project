//! Feasibility experiment: is a pure-Rust sparse LU good enough to be the
//! default linear solver of a power-flow engine?
//!
//! Measures, on the Newton Jacobians of the pandapower reference cases:
//! symbolic analysis, numeric factorization, solve and fill-in for several
//! faer configurations and (with `--features klu`) for KLU; then the whole
//! Newton kernel with either backend.
//!
//! ```text
//! cargo run --release --example exp-faer-sparse-lu --features klu
//! ```
//!
//! The write-up is in `experiments/faer-sparse-lu/README.md`.
#![allow(clippy::print_stdout)]

use std::hint::black_box;
use std::time::{Duration, Instant};

use faer::dyn_stack::{MemBuffer, MemStack, StackReq};
use faer::sparse::linalg::lu::{self, LuRef, LuSymbolicParams, NumericLu, SymbolicLu};
use faer::sparse::{SparseColMatRef, SymbolicSparseColMat};
use faer::{Conj, MatMut, Par};

use perunit::numeric::CscMatrix;
use perunit::solve::linear::{FaerLu, FaerOrdering, LinearError, Pattern, SparseLu};
use perunit::solve::newton::{NewtonOptions, NewtonSolver};
use perunit_testkit::{ReferenceCase, VoltageDeviation, load_all};

/// Wall time of one call to `f`, in microseconds: the fastest of 30 batches.
///
/// The minimum, not the median, because this runs on shared machines where
/// other tenants add noise but never make code faster.
fn time_us<F: FnMut()>(mut f: F) -> f64 {
    let mut reps = 1u32;
    loop {
        let start = Instant::now();
        for _ in 0..reps {
            f();
        }
        if start.elapsed() >= Duration::from_millis(3) || reps >= 1 << 22 {
            break;
        }
        reps *= 2;
    }
    (0..30)
        .map(|_| {
            let start = Instant::now();
            for _ in 0..reps {
                f();
            }
            start.elapsed().as_secs_f64() * 1e6 / f64::from(reps)
        })
        .fold(f64::INFINITY, f64::min)
}

/// faer's general-purpose pipeline: COLAMD column ordering, then a supernodal
/// or simplicial factorization as faer sees fit. Lives here and not in the
/// library because the measurements below speak against it for our matrices.
struct FaerColamd {
    pattern: SymbolicSparseColMat<usize>,
    symbolic: SymbolicLu<usize>,
    numeric: NumericLu<usize, f64>,
    workspace: MemBuffer,
}

impl SparseLu for FaerColamd {
    const NAME: &'static str = "faer-colamd";

    fn analyze(pattern: Pattern<'_>) -> Result<Self, LinearError> {
        let n = pattern.n;
        let pattern = SymbolicSparseColMat::<usize>::new_checked(
            n,
            n,
            pattern.col_ptr.to_vec(),
            None,
            pattern.row_idx.to_vec(),
        );
        let symbolic = lu::factorize_symbolic_lu(pattern.as_ref(), LuSymbolicParams::default())
            .map_err(|_| LinearError::Backend("symbolic factorization failed"))?;
        let workspace = MemBuffer::new(StackReq::any_of(&[
            symbolic.factorize_numeric_lu_scratch::<f64>(Par::Seq, Default::default()),
            symbolic.solve_in_place_scratch::<f64>(1, Par::Seq),
            symbolic.solve_transpose_in_place_scratch::<f64>(1, Par::Seq),
        ]));
        Ok(Self {
            pattern,
            symbolic,
            numeric: NumericLu::new(),
            workspace,
        })
    }

    fn factorize(&mut self, values: &[f64]) -> Result<(), LinearError> {
        let matrix = SparseColMatRef::<'_, usize, f64>::new(self.pattern.as_ref(), values);
        self.symbolic
            .factorize_numeric_lu(
                &mut self.numeric,
                matrix,
                Par::Seq,
                MemStack::new(&mut self.workspace),
                Default::default(),
            )
            .map(|_| ())
            .map_err(|_| LinearError::Singular { column: None })
    }

    fn solve_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError> {
        let n = rhs.len();
        LuRef::new_unchecked(&self.symbolic, &self.numeric).solve_in_place_with_conj(
            Conj::No,
            MatMut::from_column_major_slice_mut(rhs, n, 1),
            Par::Seq,
            MemStack::new(&mut self.workspace),
        );
        Ok(())
    }

    fn solve_transpose_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError> {
        let n = rhs.len();
        LuRef::new_unchecked(&self.symbolic, &self.numeric).solve_transpose_in_place_with_conj(
            Conj::No,
            MatMut::from_column_major_slice_mut(rhs, n, 1),
            Par::Seq,
            MemStack::new(&mut self.workspace),
        );
        Ok(())
    }
}

/// `FaerLu` without a fill-reducing ordering, to show what the ordering buys.
struct FaerNatural(FaerLu);

impl SparseLu for FaerNatural {
    const NAME: &'static str = "faer-natural";

    fn analyze(pattern: Pattern<'_>) -> Result<Self, LinearError> {
        FaerLu::analyze_with(pattern, FaerOrdering::Natural).map(Self)
    }
    fn factorize(&mut self, values: &[f64]) -> Result<(), LinearError> {
        self.0.factorize(values)
    }
    fn solve_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError> {
        self.0.solve_in_place(rhs)
    }
    fn solve_transpose_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError> {
        self.0.solve_transpose_in_place(rhs)
    }
    fn factor_nnz(&self) -> Option<usize> {
        self.0.factor_nnz()
    }
}

struct LuRow {
    label: &'static str,
    analyze: f64,
    factor: f64,
    refactor: Option<f64>,
    solve: f64,
    fill: Option<usize>,
    residual: f64,
}

fn pattern_of(matrix: &CscMatrix<f64>) -> Pattern<'_> {
    Pattern {
        n: matrix.ncols(),
        col_ptr: matrix.col_ptr(),
        row_idx: matrix.row_idx(),
    }
}

/// Largest entry of `|A x - b|` for `b = A * ones`, as a sanity check that the
/// timed factorization is a correct one.
fn residual<L: SparseLu>(lu: &mut L, matrix: &CscMatrix<f64>) -> f64 {
    let n = matrix.ncols();
    let mut b = vec![0.0; n];
    for col in 0..n {
        for p in matrix.col_range(col) {
            b[matrix.row_idx()[p]] += matrix.values()[p];
        }
    }
    lu.solve_in_place(&mut b).expect("factorized");
    b.iter().map(|x| (x - 1.0).abs()).fold(0.0, f64::max)
}

fn measure<L: SparseLu>(label: &'static str, matrix: &CscMatrix<f64>) -> LuRow {
    let values = matrix.values();
    let analyze = time_us(|| {
        black_box(L::analyze(pattern_of(matrix)).expect("analysis succeeds"));
    });
    let mut lu = L::analyze(pattern_of(matrix)).expect("analysis succeeds");
    lu.factorize(values).expect("regular matrix");
    let factor = time_us(|| lu.factorize(black_box(values)).expect("regular matrix"));
    let mut rhs = vec![1.0; matrix.ncols()];
    let solve = time_us(|| {
        rhs.fill(1.0);
        lu.solve_in_place(black_box(&mut rhs)).expect("factorized");
    });
    let fill = lu.factor_nnz();
    let residual = residual(&mut lu, matrix);
    LuRow {
        label,
        analyze,
        factor,
        refactor: None,
        solve,
        fill,
        residual,
    }
}

#[cfg(feature = "klu")]
fn measure_klu(matrix: &CscMatrix<f64>) -> LuRow {
    use perunit::solve::linear::KluLu;

    let values = matrix.values();
    let mut row = measure::<KluLu>("klu", matrix);
    // `measure` timed `factorize`, which after the first call is KLU's
    // refactorization with the remembered pivot order.
    row.refactor = Some(row.factor);
    let mut lu = KluLu::analyze(pattern_of(matrix)).expect("analysis succeeds");
    row.factor = time_us(|| {
        lu.factorize_with_pivoting(black_box(values))
            .expect("regular matrix")
    });
    row
}

fn opt<T: std::fmt::Display>(value: Option<T>) -> String {
    value.map_or_else(|| "-".to_owned(), |v| v.to_string())
}

fn lu_table(cases: &[ReferenceCase]) {
    println!("## Sparse LU on the Newton Jacobian (at the solution)\n");
    println!(
        "Times are in microseconds (fastest of 30 batches), single thread. `fill` is nnz(L+U) / nnz(J).\n"
    );
    println!(
        "| case | dim | nnz(J) | backend | analyze | factor | refactor | solve | nnz(L+U) | fill | residual |"
    );
    println!("|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|");
    for case in cases {
        let mut solver = NewtonSolver::<FaerLu>::new(&case.problem).expect("valid case");
        let jacobian = solver
            .jacobian_at(&case.problem, &case.v_ref)
            .expect("valid case")
            .clone();

        #[allow(unused_mut)]
        let mut rows = vec![
            measure::<FaerLu>("faer-amd (default)", &jacobian),
            measure::<FaerColamd>("faer-colamd", &jacobian),
            measure::<FaerNatural>("faer-natural", &jacobian),
        ];
        #[cfg(feature = "klu")]
        rows.push(measure_klu(&jacobian));

        for row in rows {
            println!(
                "| {} | {} | {} | {} | {:.1} | {:.1} | {} | {:.2} | {} | {} | {:.0e} |",
                case.name,
                jacobian.ncols(),
                jacobian.nnz(),
                row.label,
                row.analyze,
                row.factor,
                opt(row.refactor.map(|t| format!("{t:.1}"))),
                row.solve,
                opt(row.fill),
                opt(row
                    .fill
                    .map(|f| format!("{:.2}", f as f64 / jacobian.nnz() as f64))),
                row.residual,
            );
        }
    }
    println!();
}

struct KernelRow {
    iterations: usize,
    cold: f64,
    warm: f64,
    deviation: VoltageDeviation,
}

fn measure_kernel<L: SparseLu>(case: &ReferenceCase, options: &NewtonOptions) -> KernelRow {
    let cold = time_us(|| {
        let mut solver = NewtonSolver::<L>::new(&case.problem).expect("valid case");
        black_box(solver.solve(&case.problem, options).expect("solvable"));
    });
    let mut solver = NewtonSolver::<L>::new(&case.problem).expect("valid case");
    let report = solver.solve(&case.problem, options).expect("solvable");
    assert!(report.converged, "{}: {report:?}", case.name);
    let warm = time_us(|| {
        black_box(
            solver
                .solve(black_box(&case.problem), options)
                .expect("solvable"),
        );
    });
    let deviation = VoltageDeviation::between(solver.voltages(), &case.v_ref);
    KernelRow {
        iterations: report.iterations,
        cold,
        warm,
        deviation,
    }
}

fn kernel_table(cases: &[ReferenceCase]) {
    let options = NewtonOptions::default();
    println!("## Newton kernel, pandapower's start vector, tolerance 1e-8 p.u.\n");
    println!(
        "`cold` builds the solver (Jacobian pattern, symbolic analysis) and solves once; \
         `warm` solves again with an existing solver. Microseconds (fastest of 30 batches), single thread.\n"
    );
    println!("| case | buses | backend | steps | cold | warm | max dVm (p.u.) | max dVa (deg) |");
    println!("|---|---:|---|---:|---:|---:|---:|---:|");
    for case in cases {
        #[allow(unused_mut)]
        let mut rows = vec![("faer", measure_kernel::<FaerLu>(case, &options))];
        #[cfg(feature = "klu")]
        rows.push((
            "klu",
            measure_kernel::<perunit::solve::linear::KluLu>(case, &options),
        ));
        for (label, row) in rows {
            println!(
                "| {} | {} | {} | {} | {:.1} | {:.1} | {:.1e} | {:.1e} |",
                case.name,
                case.problem.n_bus(),
                label,
                row.iterations,
                row.cold,
                row.warm,
                row.deviation.vm_pu,
                row.deviation.va_degree,
            );
        }
    }
    println!();
}

fn cpu_model() -> String {
    std::fs::read_to_string("/proc/cpuinfo")
        .ok()
        .and_then(|text| {
            text.lines()
                .find(|line| line.starts_with("model name"))
                .and_then(|line| line.split(':').nth(1))
                .map(|name| name.trim().to_owned())
        })
        .unwrap_or_else(|| "unknown CPU".to_owned())
}

fn main() {
    let cases = load_all();
    println!("# faer sparse LU feasibility\n");
    println!(
        "Host: {} ({} logical cores), {}-{}. KLU rows: {}.\n",
        cpu_model(),
        std::thread::available_parallelism().map_or(0, usize::from),
        std::env::consts::OS,
        std::env::consts::ARCH,
        if cfg!(feature = "klu") {
            "included"
        } else {
            "not built (add `--features klu`)"
        },
    );
    lu_table(&cases);
    kernel_table(&cases);
}

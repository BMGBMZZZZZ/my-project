//! Criterion benchmarks of the sparse LU backends on the Newton Jacobians of
//! the pandapower reference cases, evaluated at the solution.
//!
//! ```text
//! cargo bench --bench sparse_lu                 # faer
//! cargo bench --bench sparse_lu --features klu  # faer and KLU
//! ```
//!
//! For KLU, `factorize` measures the refactorization with a remembered pivot
//! order, which is what repeated calls do.

use std::hint::black_box;

use criterion::{BenchmarkId, Criterion, criterion_group, criterion_main};
use perunit::numeric::CscMatrix;
use perunit::solve::linear::{Pattern, SparseLu};
use perunit::solve::newton::NewtonSolver;
use perunit_testkit::load_all;

fn pattern_of(matrix: &CscMatrix<f64>) -> Pattern<'_> {
    Pattern {
        n: matrix.ncols(),
        col_ptr: matrix.col_ptr(),
        row_idx: matrix.row_idx(),
    }
}

fn bench_backend<L: SparseLu>(c: &mut Criterion, jacobians: &[(String, CscMatrix<f64>)]) {
    let mut group = c.benchmark_group(format!("sparse_lu/{}", L::NAME));
    for (name, jacobian) in jacobians {
        group.bench_with_input(
            BenchmarkId::new("analyze", name),
            jacobian,
            |b, jacobian| {
                b.iter(|| black_box(L::analyze(pattern_of(jacobian)).expect("valid pattern")));
            },
        );

        let mut lu = L::analyze(pattern_of(jacobian)).expect("valid pattern");
        lu.factorize(jacobian.values()).expect("regular matrix");
        group.bench_with_input(
            BenchmarkId::new("factorize", name),
            jacobian,
            |b, jacobian| {
                b.iter(|| {
                    lu.factorize(black_box(jacobian.values()))
                        .expect("regular matrix")
                });
            },
        );

        let mut rhs = vec![1.0; jacobian.ncols()];
        group.bench_with_input(BenchmarkId::new("solve", name), jacobian, |b, _| {
            b.iter(|| {
                rhs.fill(1.0);
                lu.solve_in_place(black_box(&mut rhs)).expect("factorized");
            });
        });
    }
    group.finish();
}

fn sparse_lu(c: &mut Criterion) {
    let jacobians: Vec<(String, CscMatrix<f64>)> = load_all()
        .into_iter()
        .map(|case| {
            let mut solver: NewtonSolver = NewtonSolver::new(&case.problem).expect("valid case");
            let jacobian = solver
                .jacobian_at(&case.problem, &case.v_ref)
                .expect("valid case")
                .clone();
            (case.name, jacobian)
        })
        .collect();
    #[cfg(feature = "faer")]
    bench_backend::<perunit::solve::linear::FaerLu>(c, &jacobians);
    #[cfg(feature = "klu")]
    bench_backend::<perunit::solve::linear::KluLu>(c, &jacobians);
}

criterion_group!(benches, sparse_lu);
criterion_main!(benches);

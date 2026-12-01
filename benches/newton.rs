//! Criterion benchmarks of the Newton kernel on the pandapower reference cases.
//!
//! `cold` builds a solver (Jacobian pattern, symbolic analysis) and solves
//! once; `warm` solves with an existing solver, which is what a time series or
//! a contingency sweep pays per solve.
//!
//! ```text
//! cargo bench --bench newton                 # faer
//! cargo bench --bench newton --features klu  # faer and KLU
//! ```

use std::hint::black_box;

use criterion::{BenchmarkId, Criterion, criterion_group, criterion_main};
use perunit::solve::linear::SparseLu;
use perunit::solve::newton::{NewtonOptions, NewtonSolver};
use perunit_testkit::{ReferenceCase, load_all};

fn bench_backend<L: SparseLu>(c: &mut Criterion, cases: &[ReferenceCase]) {
    let options = NewtonOptions::default();
    let mut group = c.benchmark_group(format!("newton/{}", L::NAME));
    for case in cases {
        group.bench_with_input(BenchmarkId::new("cold", &case.name), case, |b, case| {
            b.iter(|| {
                let mut solver = NewtonSolver::<L>::new(&case.problem).expect("valid case");
                black_box(solver.solve(&case.problem, &options).expect("solvable"))
            });
        });
        let mut solver = NewtonSolver::<L>::new(&case.problem).expect("valid case");
        group.bench_with_input(BenchmarkId::new("warm", &case.name), case, |b, case| {
            b.iter(|| {
                black_box(
                    solver
                        .solve(black_box(&case.problem), &options)
                        .expect("solvable"),
                )
            });
        });
    }
    group.finish();
}

fn newton(c: &mut Criterion) {
    let cases = load_all();
    #[cfg(feature = "faer")]
    bench_backend::<perunit::solve::linear::FaerLu>(c, &cases);
    #[cfg(feature = "klu")]
    bench_backend::<perunit::solve::linear::KluLu>(c, &cases);
}

criterion_group!(benches, newton);
criterion_main!(benches);

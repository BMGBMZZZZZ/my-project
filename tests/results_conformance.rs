//! End-to-end conformance (ADR-0003): from a pandapower network file to
//! result tables, against the tables pandapower wrote for the same network.

#![cfg(any(feature = "faer", feature = "klu"))]

use perunit::compile::{CompileOptions, compile_with, results};
use perunit::io::pandapower::read_file;
use perunit::solve::dc::solve_dc;
use perunit::solve::linear::DefaultLu;
use perunit::solve::newton::{NewtonOptions, NewtonSolver};
use perunit_testkit::{load_result_tables, reference_dir};

const CASES: [&str; 8] = [
    "case9",
    "case14",
    "case30",
    "case118",
    "case300",
    "case1354pegase",
    "mv_oberrhein",
    "example_multivoltage",
];

/// The stopping rule the reference was generated with.
const OPTIONS: NewtonOptions = NewtonOptions {
    tolerance_pu: 1e-10,
    max_iterations: 30,
};

/// The largest difference of every column of every table over all cases,
/// absolute where the reference is below 1 and relative above.
fn largest_differences() -> Vec<(String, f64, String)> {
    let mut worst: Vec<(String, f64, String)> = Vec::new();
    for case in CASES {
        let (net, _) = read_file(reference_dir().join(case).join("net.json")).unwrap();
        let mut compiled = compile_with(&net, &CompileOptions::pandapower()).unwrap();
        let angles = solve_dc::<DefaultLu>(&compiled.dc_problem().unwrap()).unwrap();
        compiled.set_start_angles(&angles);
        let mut solver: NewtonSolver = NewtonSolver::new(&compiled.problem).unwrap();
        assert!(
            solver.solve(&compiled.problem, &OPTIONS).unwrap().converged,
            "{case}"
        );
        let ours = results(&net, &compiled, solver.voltages());

        for theirs in load_result_tables(case) {
            let table = ours
                .tables()
                .into_iter()
                .find(|table| table.name == theirs.name)
                .unwrap_or_else(|| panic!("{case}: no table {}", theirs.name));
            assert_eq!(table.index, theirs.index, "{case}: rows of {}", theirs.name);
            let our_columns: Vec<&str> = table.column_names().collect();
            assert_eq!(
                our_columns, theirs.columns,
                "{case}: columns of {}",
                theirs.name
            );
            for column in &theirs.columns {
                let (a, b) = (table.column(column).unwrap(), theirs.column(column));
                let mut largest = 0.0_f64;
                for row in 0..b.len() {
                    assert_eq!(
                        a[row].is_nan(),
                        b[row].is_nan(),
                        "{case}: {}[{}].{column} is {} here, {} in pandapower",
                        theirs.name,
                        theirs.index[row],
                        a[row],
                        b[row]
                    );
                    if !b[row].is_nan() {
                        largest = largest.max((a[row] - b[row]).abs() / b[row].abs().max(1.0));
                    }
                }
                let key = format!("{}.{column}", theirs.name);
                match worst.iter_mut().find(|(name, _, _)| *name == key) {
                    Some(entry) if entry.1 < largest => *entry = (key, largest, case.to_owned()),
                    Some(_) => {}
                    None => worst.push((key, largest, case.to_owned())),
                }
            }
        }
    }
    worst
}

#[test]
fn result_tables_are_pandapowers() {
    let worst = largest_differences();
    assert_eq!(
        worst.len(),
        // every table but res_ward, which no reference case has rows of
        4 + 2 + 4 + 14 + 2 + 2 + 3 + 13 + 6 + 20 + 8 + 5,
        "every column of every table was compared"
    );
    for (column, difference, case) in &worst {
        eprintln!("{column:32} {difference:.2e}  ({case})");
    }
    for (column, difference, case) in &worst {
        assert!(
            *difference < 1e-6,
            "{column}: differs by {difference:.2e} on {case}"
        );
    }
}

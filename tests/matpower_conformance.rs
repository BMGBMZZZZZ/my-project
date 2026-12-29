//! A MATPOWER case, read and compiled, is MATPOWER's model of it: the
//! admittance matrix equals the one MATPOWER's formulas give for the same
//! matrices, entry by entry.
//!
//! The case is written for this test. For real case files see
//! `examples/matpower.rs`; `docs/reports` records how 24 of them compare
//! with an independent implementation of MATPOWER's model.

#![cfg(any(feature = "faer", feature = "klu"))]

use perunit::compile::compile;
use perunit::io::matpower::read_str;
use perunit::numeric::{BusType, Complex64};
use perunit::solve::dc::solve_dc;
use perunit::solve::linear::DefaultLu;
use perunit::solve::newton::{NewtonOptions, NewtonSolver};

/// `[from, to, r, x, b, ratio, shift in degrees, status]`
const BRANCHES: [[f64; 8]; 5] = [
    [1.0, 2.0, 0.01, 0.08, 0.20, 0.0, 0.0, 1.0],
    [2.0, 3.0, 0.02, 0.10, 0.10, 0.0, 0.0, 1.0],
    [1.0, 3.0, 0.02, 0.12, 0.10, 0.0, 0.0, 0.0],
    [3.0, 4.0, 0.005, 0.06, 0.04, 0.97, -3.0, 1.0],
    [1.0, 4.0, 0.004, 0.05, 0.0, 1.03, 0.0, 1.0],
];

fn case() -> String {
    let mut text = String::from(
        "function mpc = four\nmpc.version = '2';\nmpc.baseMVA = 100;\nmpc.bus = [\n\
         1 3 0 0 0 0 1 1.02 0 230 1 1.1 0.9;\n\
         2 2 20 5 0 0 1 1.01 0 230 1 1.1 0.9;\n\
         3 1 90 30 2 -15 1 1 0 230 1 1.1 0.9;\n\
         4 1 40 10 0 0 1 1 0 110 1 1.1 0.9;\n];\n\
         mpc.gen = [\n1 0 0 300 -300 1.02 100 1 250 10;\n2 80 0 300 -300 1.01 100 1 250 10;\n];\n\
         mpc.branch = [\n",
    );
    for b in BRANCHES {
        text += &format!(
            "{} {} {} {} {} 0 0 0 {} {} {};\n",
            b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7]
        );
    }
    text + "];\n"
}

#[test]
fn the_admittance_matrix_is_matpowers() {
    let (net, _) = read_str(&case()).unwrap();
    let compiled = compile(&net).unwrap();
    assert_eq!(compiled.provenance.bus_of_row, [1, 2, 3, 4]);

    // MATPOWER's makeYbus, written out: an ideal transformer at the
    // from-side, then a pi section; shunts on the diagonal.
    let mut expected = [[Complex64::ZERO; 4]; 4];
    for b in BRANCHES.iter().filter(|b| b[7] > 0.0) {
        let (f, t) = (b[0] as usize - 1, b[1] as usize - 1);
        let ys = Complex64::new(b[2], b[3]).inv();
        let tap = Complex64::from_polar(if b[5] == 0.0 { 1.0 } else { b[5] }, b[6].to_radians());
        let ytt = ys + Complex64::new(0.0, b[4] / 2.0);
        expected[f][f] += ytt / tap.norm_sqr();
        expected[f][t] += -ys / tap.conj();
        expected[t][f] += -ys / tap;
        expected[t][t] += ytt;
    }
    expected[2][2] += Complex64::new(2.0, -15.0) / 100.0;

    let ybus = &compiled.problem.ybus;
    for row in 0..4 {
        for col in 0..4 {
            let ours = ybus
                .position(row, col)
                .map_or(Complex64::ZERO, |p| ybus.values()[p]);
            assert!(
                (ours - expected[row][col]).norm() < 1e-12,
                "Ybus[{row}][{col}] is {ours}, MATPOWER has {}",
                expected[row][col]
            );
        }
    }
    assert_eq!(
        compiled.problem.bus_types,
        [BusType::Ref, BusType::Pv, BusType::Pq, BusType::Pq]
    );
    // generation less load, per unit
    let s = &compiled.problem.s_sched;
    assert!((s[1] - Complex64::new(0.6, -0.05)).norm() < 1e-15);
    assert!((s[3] - Complex64::new(-0.4, -0.1)).norm() < 1e-15);
}

#[test]
fn the_dc_power_flow_is_matpowers() {
    let (net, _) = read_str(&case()).unwrap();
    let ours = compile(&net).unwrap().dc_problem().unwrap();

    // MATPOWER's makeBdc and what rundcpf puts on the right-hand side: the
    // ratio and the shift of a branch are in it, its resistance and charging
    // are not. Generation less load less the conductance of shunts, per unit.
    let mut b = [[0.0; 4]; 4];
    let mut p = [0.0, 0.6, -0.92, -0.4];
    for branch in BRANCHES.iter().filter(|b| b[7] > 0.0) {
        let (f, t) = (branch[0] as usize - 1, branch[1] as usize - 1);
        let ratio = if branch[5] == 0.0 { 1.0 } else { branch[5] };
        let value = 1.0 / branch[3] / ratio;
        for (row, col, sign) in [(f, f, 1.0), (t, t, 1.0), (f, t, -1.0), (t, f, -1.0)] {
            b[row][col] += sign * value;
        }
        p[f] += value * branch[6].to_radians();
        p[t] -= value * branch[6].to_radians();
    }
    for row in 0..4 {
        for col in 0..4 {
            let value = ours
                .b
                .position(row, col)
                .map_or(0.0, |k| ours.b.values()[k]);
            assert!((value - b[row][col]).abs() < 1e-12, "B[{row}][{col}]");
        }
        // the reference bus takes what is left
        assert!(row == 0 || (ours.p[row] - p[row]).abs() < 1e-12, "P[{row}]");
    }
}

#[test]
fn a_branch_to_an_isolated_bus_is_out() {
    // MATPOWER's ext2int takes a branch out if either of its buses is of
    // type 4. A line that stays, open at that end, would charge.
    for (ratio, elsewhere) in [(0.0, "a line"), (0.97, "an impedance")] {
        for turned in [false, true] {
            let ends = if turned { "9 3" } else { "3 9" };
            let with = |kind: u8, status: u8| {
                let text = case()
                    .replace(
                        "];\nmpc.gen",
                        &format!("9 {kind} 0 0 0 0 1 1 0 230 1 1.1 0.9;\n];\nmpc.gen"),
                    )
                    .replace(
                        "mpc.branch = [\n",
                        &format!("mpc.branch = [\n{ends} 0.02 0.1 0.4 0 0 0 {ratio} 0 {status};\n"),
                    );
                let (net, _) = read_str(&text).unwrap();
                compile(&net).unwrap()
            };
            let (isolated, out) = (with(4, 1), with(1, 0));
            assert_eq!(isolated.provenance.bus_of_row, [1, 2, 3, 4]);
            assert_eq!(isolated.problem, out.problem, "{elsewhere}, {ends}");
            // connected, the branch does charge
            assert_ne!(isolated.problem.ybus, with(1, 1).problem.ybus);
        }
    }
}

#[test]
fn the_case_solves_and_the_tables_balance() {
    let (net, _) = read_str(&case()).unwrap();
    let mut compiled = compile(&net).unwrap();
    let angles = solve_dc::<DefaultLu>(&compiled.dc_problem().unwrap()).unwrap();
    compiled.set_start_angles(&angles);
    let mut solver: NewtonSolver = NewtonSolver::new(&compiled.problem).unwrap();
    let report = solver
        .solve(&compiled.problem, &NewtonOptions::default())
        .unwrap();
    assert!(report.converged);
    let tables = perunit::compile::results(&net, &compiled, solver.voltages());
    // what is fed in is what is taken plus the losses
    let sum = |table: &perunit::compile::ResultTable, column: &str| -> f64 {
        table.column(column).unwrap().iter().sum()
    };
    let fed_in = sum(&tables.ext_grids, "p_mw") + sum(&tables.gens, "p_mw");
    let taken = sum(&tables.loads, "p_mw") + sum(&tables.shunts, "p_mw");
    let losses = sum(&tables.lines, "pl_mw") + sum(&tables.impedances, "pl_mw");
    assert!((fed_in - taken - losses).abs() < 1e-6);
    assert!(losses > 0.0);
}

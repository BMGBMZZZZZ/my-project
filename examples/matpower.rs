//! Reads MATPOWER case files, solves them and compares the voltages with
//! those stored in each file (for most cases a solved power flow).
//!
//! ```text
//! cargo run --release --example matpower -- case118.m case300.m
//! ```
//!
//! With `PERUNIT_VOLTAGES` set, the voltage of every bus is printed too
//! (`V bus vm_pu va_degree`), for comparison with another tool.

#![allow(clippy::print_stdout)]

use std::process::ExitCode;

use perunit::compile::compile;
use perunit::io::matpower::read_file;
use perunit::model::Table;
use perunit::numeric::{BusType, Complex64};
use perunit::solve::dc::solve_dc;
use perunit::solve::linear::DefaultLu;
use perunit::solve::newton::{NewtonOptions, NewtonSolver};

fn run(path: &str) -> Result<String, Box<dyn std::error::Error>> {
    let (net, report) = read_file(path)?;
    let mut compiled = compile(&net)?;
    // MATPOWER starts from the voltages the file stores, with the setpoints
    // where there are any. Where that is a flat profile, a DC start serves better.
    let flat = report.stored_va_degree.iter().all(|&angle| angle == 0.0);
    if flat {
        let angles = solve_dc::<DefaultLu>(&compiled.dc_problem()?)?;
        compiled.set_start_angles(&angles);
    } else {
        for (position, &bus) in net.buses.index.iter().enumerate() {
            let Some(row) = compiled.provenance.row_of_bus(bus) else {
                continue;
            };
            let held = compiled.problem.bus_types[row] != BusType::Pq;
            let magnitude = if held {
                compiled.problem.v_start[row].norm()
            } else {
                report.stored_vm_pu[position]
            };
            let angle = if compiled.problem.bus_types[row] == BusType::Ref {
                compiled.problem.v_start[row].arg()
            } else {
                report.stored_va_degree[position].to_radians()
            };
            compiled.problem.v_start[row] = Complex64::from_polar(magnitude, angle);
        }
    }
    let mut solver: NewtonSolver = NewtonSolver::new(&compiled.problem)?;
    let solved = solver.solve(
        &compiled.problem,
        &NewtonOptions {
            tolerance_pu: 1e-8,
            max_iterations: 30,
        },
    )?;
    // against what the file stores, bus by bus
    let (mut d_vm, mut d_va) = (0.0f64, 0.0f64);
    for (position, &bus) in net.buses.index.iter().enumerate() {
        if let Some(row) = compiled.provenance.row_of_bus(bus) {
            let v = solver.voltages()[row];
            d_vm = d_vm.max((v.norm() - report.stored_vm_pu[position]).abs());
            let mut d = v.arg().to_degrees() - report.stored_va_degree[position];
            d -= 360.0 * (d / 360.0).round();
            d_va = d_va.max(d.abs());
        }
    }
    if std::env::var_os("PERUNIT_VOLTAGES").is_some() {
        for &bus in &net.buses.index {
            if let Some(row) = compiled.provenance.row_of_bus(bus) {
                let v = solver.voltages()[row];
                println!("V {bus} {:.12} {:.10}", v.norm(), v.arg().to_degrees());
            }
        }
    }
    Ok(format!(
        "{:>6} buses, {:>5} branches ({} as impedances){}: {} in {} steps; against the stored voltages |dVm| {:.1e} p.u., |dVa| {:.1e} deg",
        net.buses.len(),
        net.lines.len() + net.impedances.len(),
        report.branches_as_impedances,
        if report.dc_lines > 0 {
            ", DC lines not read"
        } else {
            ""
        },
        if solved.converged {
            "converged"
        } else {
            "NOT converged"
        },
        solved.iterations,
        d_vm,
        d_va
    ))
}

fn main() -> ExitCode {
    let mut failed = false;
    for path in std::env::args().skip(1) {
        match run(&path) {
            Ok(line) => println!("{path}: {line}"),
            Err(error) => {
                failed = true;
                println!("{path}: {error}");
            }
        }
    }
    if failed {
        ExitCode::FAILURE
    } else {
        ExitCode::SUCCESS
    }
}

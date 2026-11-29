//! Solves one of the pandapower reference cases with the Newton kernel and
//! compares the result with what pandapower computed for the same numbers.
//!
//! ```text
//! cargo run --release --example kernel              # case118
//! cargo run --release --example kernel -- case300
//! ```
#![allow(clippy::print_stdout)]

use std::time::Instant;

use perunit::solve::newton::{NewtonOptions, NewtonSolver};
use perunit_testkit::{VoltageDeviation, case_names, load_case};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let name = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "case118".to_owned());
    if !case_names().contains(&name) {
        return Err(format!(
            "unknown case `{name}`; available: {}",
            case_names().join(", ")
        )
        .into());
    }
    let case = load_case(&name);
    let problem = &case.problem;

    let start = Instant::now();
    let mut solver: NewtonSolver = NewtonSolver::new(problem)?;
    let analysed = start.elapsed();
    let report = solver.solve(problem, &NewtonOptions::default())?;
    let solved = start.elapsed() - analysed;

    println!(
        "{name}: {} buses, {} unknowns",
        problem.n_bus(),
        solver.dimension()
    );
    println!(
        "  structure analysis  {:>9.1} us",
        analysed.as_secs_f64() * 1e6
    );
    println!(
        "  Newton solve        {:>9.1} us  ({} steps)",
        solved.as_secs_f64() * 1e6,
        report.iterations
    );
    let history: Vec<String> = solver
        .mismatch_history()
        .iter()
        .map(|m| format!("{m:.1e}"))
        .collect();
    println!("  mismatch per step   {} p.u.", history.join(" -> "));

    let deviation = VoltageDeviation::between(solver.voltages(), &case.v_ref);
    println!(
        "  against pandapower  |dVm| <= {:.1e} p.u., |dVa| <= {:.1e} deg",
        deviation.vm_pu, deviation.va_degree
    );
    println!(
        "  (reference: pandapower solved to 1e-10 p.u. in {} steps; this run stops at 1e-8)",
        case.iterations
    );
    if !report.converged || !deviation.within_tolerance() {
        return Err("result does not agree with pandapower".into());
    }
    Ok(())
}

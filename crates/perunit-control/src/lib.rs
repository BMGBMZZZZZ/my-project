//! The controller layer of perunit.
//!
//! Controls that sit around the power flow: today the reactive limits of
//! generators ([`solve_with_reactive_limits`]); tap changers and voltage
//! regulation later. Like the batch layer this is orchestration on top of
//! the compile and solve layers.
//!
//! Contract: may depend on every lower layer; nothing depends on it except
//! the batch layer and the API layer. It hands the solve layer nothing but
//! numeric problems.

use perunit_numeric::{BusType, Complex64, PfProblem};
use perunit_solve::linear::SparseLu;
use perunit_solve::newton::{NewtonError, NewtonOptions, NewtonReport, NewtonSolver};

/// A row that reached a reactive limit.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Limited {
    /// The row of the problem.
    pub row: usize,
    /// The reactive power its machines are held at, per unit.
    pub q_pu: f64,
}

/// A power flow with reactive limits.
#[derive(Debug, Clone, PartialEq)]
pub struct LimitedSolution {
    /// The voltages, per unit. Those of the last solve if it did not converge.
    pub voltages: Vec<Complex64>,
    /// The report of the last solve.
    pub report: NewtonReport,
    /// Newton steps of all solves together.
    pub iterations: usize,
    /// The rows that reached a limit, in the order they did.
    pub limited: Vec<Limited>,
    /// How many solves before the last did not converge and were followed
    /// by another all the same, because rows exceeded limits at the voltages
    /// they stopped at.
    pub unconverged_rounds: usize,
}

/// The reactive power counted as taken at a row when its machines are held
/// against their limits, where that is not what the problem schedules there:
/// `q_pu + q_per_v2_pu * |V|^2`, per unit.
///
/// It exists for pandapower's reading of voltage-dependent loads, in which
/// the reactive power written for a generator, and tested against its
/// limits, is the one for the demand at rated voltage.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CountedDemand {
    /// The part that does not follow the voltage.
    pub q_pu: f64,
    /// The part that follows the square of the voltage magnitude.
    pub q_per_v2_pu: f64,
}

/// Solves `problem`, holding the reactive power that the machines of every
/// voltage-controlled row feed in within `limits`.
///
/// `limits[row]` is the lowest and the highest reactive power, per unit,
/// that the machines at that row can feed in together, or `None` for a row
/// without limits. Limits at reference rows are not enforced: something has
/// to balance the network. `counted` is empty, or has for every row `None`
/// or the reactive demand to count there in place of the scheduled one
/// ([`CountedDemand`]).
///
/// The power flow is solved; every voltage-controlled row whose machines
/// would have to exceed a limit gives up its voltage and feeds in the limit
/// instead; the power flow is solved again from the voltages just found,
/// until no row exceeds a limit. A row that has given up its voltage does
/// not take it back, which is also what pandapower does. A row is held as
/// soon as it is beyond a limit at all, by however little.
///
/// A solve on the way that does not converge does not end this, as long as
/// rows exceed limits at the voltages it stopped at: those rows are held and
/// the next solve starts from there. pandapower does the same, and a network
/// that has no solution with all its voltages held may have one without
/// some. Such rounds are counted in `unconverged_rounds`; whether the result
/// is a solution is what the last solve's `report.converged` says. `problem` itself is
/// not changed: its schedule stays the one without limits, so that what the
/// machines feed in can be read from the voltages returned.
///
/// # Errors
///
/// Whatever the Newton solver reports. Not converging is not an error; see
/// `report.converged`.
///
/// # Panics
///
/// Panics if `limits` does not have one entry per row, or `counted` is
/// neither empty nor has one.
pub fn solve_with_reactive_limits<L: SparseLu>(
    problem: &PfProblem,
    limits: &[Option<(f64, f64)>],
    counted: &[Option<CountedDemand>],
    options: &NewtonOptions,
) -> Result<LimitedSolution, NewtonError> {
    assert_eq!(limits.len(), problem.n_bus(), "one entry per row");
    assert!(
        counted.is_empty() || counted.len() == problem.n_bus(),
        "no entries or one per row"
    );
    let mut current = problem.clone();
    let mut limited: Vec<Limited> = Vec::new();
    let mut iterations = 0;
    let mut unconverged_rounds = 0;
    loop {
        let mut solver: NewtonSolver<L> = NewtonSolver::new(&current)?;
        let report = solver.solve(&current, options)?;
        iterations += report.iterations;
        let voltages = solver.voltages().to_vec();
        // What the machines of every row feed in: what the network takes
        // there less what is scheduled there.
        let mut flows = vec![Complex64::ZERO; voltages.len()];
        current.ybus.mul_vec_into(&voltages, &mut flows);
        let mut changed = false;
        for row in 0..voltages.len() {
            let (BusType::Pv, Some((lowest, highest))) = (current.bus_types[row], limits[row])
            else {
                continue;
            };
            let taken = match counted.get(row).copied().flatten() {
                Some(demand) => demand.q_pu + demand.q_per_v2_pu * voltages[row].norm_sqr(),
                None => {
                    let mut scheduled = current.s_sched[row].im;
                    if let Some(per_volt) = current.i_sched.get(row) {
                        scheduled += per_volt.im * voltages[row].norm();
                    }
                    -scheduled
                }
            };
            let q = (voltages[row] * flows[row].conj()).im + taken;
            let held = if q > highest {
                highest
            } else if q < lowest {
                lowest
            } else {
                continue;
            };
            current.bus_types[row] = BusType::Pq;
            current.s_sched[row].im += held;
            limited.push(Limited { row, q_pu: held });
            changed = true;
        }
        if !changed {
            return Ok(LimitedSolution {
                voltages,
                report,
                iterations,
                limited,
                unconverged_rounds,
            });
        }
        if !report.converged {
            unconverged_rounds += 1;
        }
        current.v_start = voltages;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use perunit_numeric::CscMatrix;
    use perunit_solve::linear::DefaultLu;

    /// A reference bus, a load bus and a generator bus in a row.
    fn chain(load: Complex64) -> PfProblem {
        let y = Complex64::new(1.0, -10.0);
        PfProblem {
            base_mva: 100.0,
            ybus: CscMatrix::from_triplets(
                3,
                3,
                &[
                    (0, 0, y),
                    (0, 1, -y),
                    (1, 0, -y),
                    (1, 1, y + y),
                    (1, 2, -y),
                    (2, 1, -y),
                    (2, 2, y),
                ],
            ),
            bus_types: vec![BusType::Ref, BusType::Pq, BusType::Pv],
            s_sched: vec![Complex64::ZERO, -load, Complex64::new(0.2, 0.0)],
            v_start: vec![Complex64::ONE, Complex64::ONE, Complex64::new(1.03, 0.0)],
            i_sched: Vec::new(),
        }
    }

    fn fed_in(problem: &PfProblem, v: &[Complex64], row: usize) -> Complex64 {
        let mut flows = vec![Complex64::ZERO; v.len()];
        problem.ybus.mul_vec_into(v, &mut flows);
        v[row] * flows[row].conj()
    }

    #[test]
    fn a_generator_within_its_limits_holds_its_voltage() {
        let problem = chain(Complex64::new(0.5, 0.2));
        let limits = [None, None, Some((-1.0, 1.0))];
        let solved = solve_with_reactive_limits::<DefaultLu>(
            &problem,
            &limits,
            &[],
            &NewtonOptions::default(),
        )
        .unwrap();
        assert!(solved.report.converged && solved.limited.is_empty());
        assert!((solved.voltages[2].norm() - 1.03).abs() < 1e-12);
    }

    #[test]
    fn a_generator_at_its_limit_gives_up_its_voltage() {
        let problem = chain(Complex64::new(0.5, 0.2));
        let free = solve_with_reactive_limits::<DefaultLu>(
            &problem,
            &[None; 3],
            &[],
            &NewtonOptions::default(),
        )
        .unwrap();
        let wanted = fed_in(&problem, &free.voltages, 2).im;
        assert!(wanted > 0.1);

        let limits = [None, None, Some((-0.05, 0.05))];
        let solved = solve_with_reactive_limits::<DefaultLu>(
            &problem,
            &limits,
            &[],
            &NewtonOptions::default(),
        )
        .unwrap();
        assert!(solved.report.converged);
        assert_eq!(solved.limited, [Limited { row: 2, q_pu: 0.05 }]);
        assert!(solved.voltages[2].norm() < 1.03);
        let s = fed_in(&problem, &solved.voltages, 2);
        assert!((s.im - 0.05).abs() < 1e-8 && (s.re - 0.2).abs() < 1e-8);
        assert!(solved.iterations > solved.report.iterations);

        // exactly on a limit is within it: nothing is held
        let limits = [None, None, Some((-1.0, wanted))];
        let solved = solve_with_reactive_limits::<DefaultLu>(
            &problem,
            &limits,
            &[],
            &NewtonOptions::default(),
        )
        .unwrap();
        assert!(solved.limited.is_empty());

        // a limit at the reference row is not enforced
        let limits = [Some((0.0, 0.0)), None, None];
        let solved = solve_with_reactive_limits::<DefaultLu>(
            &problem,
            &limits,
            &[],
            &NewtonOptions::default(),
        )
        .unwrap();
        assert!(solved.limited.is_empty());
    }
}

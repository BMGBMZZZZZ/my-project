//! A network that falls apart at its reference rows.
//!
//! The voltage of a reference row is given, whatever is taken from it. So the
//! feeders from one busbar of an external grid do not act on each other, no
//! more than two islands do: each of them has its own power flow.

use std::ops::AddAssign;

use perunit_numeric::{BusType, Complex64, CscMatrix, PfProblem};

use crate::newton::{NewtonError, NewtonReport, larger};

/// Some rows of a network that share nothing with the others but reference
/// rows, as a problem of its own.
#[derive(Debug, Clone, PartialEq)]
pub struct Part {
    /// Which rows of the network its rows are, in ascending order: its own,
    /// and the reference rows it hangs on, which other parts can hang on too.
    pub rows: Vec<usize>,
    /// The power flow of these rows.
    pub problem: PfProblem,
}

impl Part {
    /// A network that hangs together, as its only part.
    pub(crate) fn whole(problem: &PfProblem) -> Self {
        Self {
            rows: (0..problem.n_bus()).collect(),
            problem: problem.clone(),
        }
    }

    /// Its rows without the reference rows.
    pub fn its_own(&self) -> Vec<usize> {
        let types = self.problem.bus_types.iter();
        let rows = self.rows.iter().zip(types);
        rows.filter(|&(_, bus_type)| *bus_type != BusType::Ref)
            .map(|(&row, _)| row)
            .collect()
    }

    /// What there is for its rows of something that has an entry for every
    /// row of the network, or none.
    pub fn of_rows<T: Copy>(&self, whole: &[T]) -> Vec<T> {
        of_rows(whole, &self.rows)
    }

    /// Its power flow from other voltages than those of the network's start,
    /// given for every row of the network.
    pub fn starting_from(&self, voltages: &[Complex64]) -> PfProblem {
        PfProblem {
            v_start: self.of_rows(voltages),
            ..self.problem.clone()
        }
    }

    /// A matrix of the network as far as its rows go, like the admittance
    /// matrix of [`problem`](Self::problem).
    pub fn of_matrix<T: Copy + AddAssign>(&self, whole: &CscMatrix<T>) -> CscMatrix<T> {
        between(whole, &self.rows, &self.problem.bus_types)
    }
}

/// Takes a network apart at its reference rows. None are given for one that
/// hangs together without them, which is its only part.
pub fn parts(problem: &PfProblem) -> Vec<Part> {
    let groups = joined(problem);
    if groups.len() < 2 {
        return Vec::new();
    }
    groups.into_iter().map(|rows| part(problem, rows)).collect()
}

/// What became of a network of which every part was solved by itself.
#[derive(Debug, Clone, PartialEq)]
pub struct EachPart {
    /// The voltages, per unit: those that every part ended at, or began with
    /// if its numbers overflowed.
    pub voltages: Vec<Complex64>,
    /// It has converged if every part has, and has the most steps and the
    /// largest mismatch of them all. Otherwise it has those of the parts that
    /// have not.
    pub report: NewtonReport,
    /// The parts that are not solved, of a network that has several.
    pub unsolved: Vec<Part>,
}

/// Solves every part of a network by itself: `solve` returns the voltages of
/// one and what its iteration came to. A network that hangs together is its
/// only part.
///
/// Parts do not act on each other, but in one iteration for all of them they
/// can: step control takes the same share of every step for all, which is
/// what the part with the greatest trouble allows, and stops all of them
/// where that one gets no further.
///
/// # Errors
///
/// What `solve` reports of a part, said of the network. A part whose numbers
/// overflowed is not solved, which is no error.
pub fn solve_each_part(
    problem: &PfProblem,
    mut solve: impl FnMut(&Part) -> Result<(Vec<Complex64>, NewtonReport), NewtonError>,
) -> Result<EachPart, NewtonError> {
    let mut each = parts(problem);
    let has_several = !each.is_empty();
    if !has_several {
        each.push(Part::whole(problem));
    }
    let mut voltages = problem.v_start.clone();
    let of_none = |converged| NewtonReport {
        converged,
        iterations: 0,
        mismatch_pu: 0.0,
    };
    let (mut solved, mut not_solved) = (of_none(true), of_none(false));
    let mut unsolved = Vec::new();
    for part in each {
        let report = match solve(&part) {
            Ok((found, report)) => {
                for (&row, v) in part.rows.iter().zip(found) {
                    voltages[row] = v;
                }
                report
            }
            Err(NewtonError::Diverged { iteration }) => NewtonReport {
                converged: false,
                iterations: iteration,
                mismatch_pu: f64::INFINITY,
            },
            Err(err) => return Err(err.at(|row| part.rows[row])),
        };
        let all = match report.converged {
            true => &mut solved,
            false => &mut not_solved,
        };
        all.iterations = all.iterations.max(report.iterations);
        all.mismatch_pu = larger(all.mismatch_pu, report.mismatch_pu);
        if !report.converged {
            unsolved.push(part);
        }
    }
    let report = match unsolved.is_empty() {
        true => solved,
        false => not_solved,
    };
    if !has_several {
        unsolved.clear();
    }
    Ok(EachPart {
        voltages,
        report,
        unsolved,
    })
}

/// The rows that are not reference rows, in groups that hang together without
/// these.
pub(crate) fn joined(problem: &PfProblem) -> Vec<Vec<usize>> {
    let ybus = &problem.ybus;
    let mut is_free: Vec<bool> = (problem.bus_types.iter())
        .map(|bus_type| *bus_type != BusType::Ref)
        .collect();
    let mut groups = Vec::new();
    for first in 0..is_free.len() {
        if !std::mem::take(&mut is_free[first]) {
            continue;
        }
        let mut group = vec![first];
        let mut at = 0;
        while let Some(&row) = group.get(at) {
            let others = ybus.col_range(row).map(|p| ybus.row_idx()[p]);
            group.extend(others.filter(|&other| std::mem::take(&mut is_free[other])));
            at += 1;
        }
        groups.push(group);
    }
    groups
}

/// The part that consists of these rows and the reference rows beside them.
fn part(problem: &PfProblem, mut rows: Vec<usize>) -> Part {
    let ybus = &problem.ybus;
    let is_given = |row: &usize| problem.bus_types[*row] == BusType::Ref;
    let beside = |&row: &usize| ybus.col_range(row).map(|p| ybus.row_idx()[p]);
    let given: Vec<usize> = rows.iter().flat_map(beside).filter(is_given).collect();
    rows.extend(given);
    rows.sort_unstable();
    rows.dedup();
    let bus_types = of_rows(&problem.bus_types, &rows);
    let problem = PfProblem {
        base_mva: problem.base_mva,
        ybus: between(ybus, &rows, &bus_types),
        s_sched: of_rows(&problem.s_sched, &rows),
        v_start: of_rows(&problem.v_start, &rows),
        i_sched: of_rows(&problem.i_sched, &rows),
        bus_types,
    };
    Part { rows, problem }
}

/// What is there for these rows, or nothing if it is for none.
fn of_rows<T: Copy>(whole: &[T], rows: &[usize]) -> Vec<T> {
    let rows = rows.iter().filter(|_| !whole.is_empty());
    rows.map(|&row| whole[row]).collect()
}

/// What a matrix has between these rows, but for what it has between two of
/// which the voltages are given: that belongs to the other parts as well, and
/// no equation asks for it.
fn between<T: Copy + AddAssign>(
    matrix: &CscMatrix<T>,
    rows: &[usize],
    bus_types: &[BusType],
) -> CscMatrix<T> {
    let place = |row: usize| rows.binary_search(&row).expect("what is beside is there");
    let is_given = |at: usize| bus_types[at] == BusType::Ref;
    let mut entries = Vec::new();
    for (at, &row) in rows.iter().enumerate().filter(|&(at, _)| !is_given(at)) {
        for p in matrix.col_range(row) {
            let beside = matrix.row_idx()[p];
            let other = place(beside);
            entries.push((other, at, matrix.values()[p]));
            // the column of a reference row can have entries for all parts
            if let Some(p) = matrix.position(row, beside).filter(|_| is_given(other)) {
                entries.push((at, other, matrix.values()[p]));
            }
        }
    }
    CscMatrix::from_triplets(rows.len(), rows.len(), &entries)
}

#[cfg(test)]
mod tests {
    use perunit_numeric::Complex64;

    use super::*;

    /// Six rows, the first and the last with a given voltage, and branches of
    /// which no two are alike, nor their two directions.
    fn network(branches: &[(usize, usize)]) -> PfProblem {
        let mut entries = Vec::new();
        for (k, &(from, to)) in branches.iter().enumerate() {
            let y = |a: f64| Complex64::new(a + k as f64, -10.0 - a);
            let rows = [(from, from), (from, to), (to, from), (to, to)];
            entries.extend((1..).zip(rows).map(|(a, (r, c))| (r, c, y(f64::from(a)))));
        }
        let of_a_row = |row: u8| Complex64::from_polar(1.0 + 0.1 * f64::from(row), 0.2);
        let (of_rows, free) = ((0..6).map(of_a_row).collect::<Vec<_>>(), BusType::Pq);
        PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(6, 6, &entries),
            bus_types: vec![BusType::Ref, BusType::Pv, free, free, free, BusType::Ref],
            s_sched: of_rows.iter().map(|s| -s).collect(),
            v_start: of_rows,
            i_sched: Vec::new(),
        }
    }

    fn currents(problem: &PfProblem, voltages: &[Complex64]) -> Vec<Complex64> {
        let mut out = vec![Complex64::ZERO; voltages.len()];
        problem.ybus.mul_vec_into(voltages, &mut out);
        out
    }

    #[test]
    fn a_network_falls_apart_at_its_reference_rows() {
        // 1 - 0 - 2 - 3 - 5 - 4, and the two that are given are joined as well
        let whole = network(&[(0, 1), (0, 2), (2, 3), (3, 5), (5, 4), (0, 5)]);
        let parts = parts(&whole);
        let rows: Vec<_> = parts.iter().map(|part| part.rows.clone()).collect();
        assert_eq!(rows, [vec![0, 1], vec![0, 2, 3, 5], vec![4, 5]]);
        let its_own: Vec<_> = parts.iter().map(Part::its_own).collect();
        assert_eq!(its_own, [vec![1], vec![2, 3], vec![4]]);
        for part in &parts {
            // what its own rows draw at some voltages is what they draw in all
            let (of_all, of_part) = (
                currents(&whole, &whole.v_start),
                currents(&part.problem, &part.of_rows(&whole.v_start)),
            );
            for row in part.its_own() {
                let at = part.rows.binary_search(&row).unwrap();
                assert!((of_part[at] - of_all[row]).norm() < 1e-12);
            }
            assert_eq!(part.problem.bus_types, part.of_rows(&whole.bus_types));
            assert_eq!(part.problem.s_sched, part.of_rows(&whole.s_sched));
            assert_eq!(part.problem.v_start, part.of_rows(&whole.v_start));
            assert!(part.problem.i_sched.is_empty());
            assert_eq!(part.of_matrix(&whole.ybus), part.problem.ybus);
        }
    }

    #[test]
    fn a_network_that_hangs_together_is_not_taken_apart() {
        let whole = network(&[(0, 1), (1, 2), (2, 3), (3, 5), (5, 4), (4, 1)]);
        assert!(parts(&whole).is_empty());
        // it is its only part then
        let mut asked = Vec::new();
        let found = solve_each_part(&whole, |part| {
            asked.push(part.clone());
            Ok((vec![Complex64::I; 6], after(7, 0.5)))
        });
        let found = found.unwrap();
        assert_eq!(asked.len(), 1);
        assert_eq!(asked[0].rows, [0, 1, 2, 3, 4, 5]);
        assert_eq!(asked[0].problem, whole);
        assert_eq!(found.voltages, [Complex64::I; 6]);
        assert_eq!((found.report, found.unsolved), (after(7, 0.5), Vec::new()));
    }

    /// What an iteration came to that has converged, if so little is left.
    fn after(iterations: usize, mismatch_pu: f64) -> NewtonReport {
        NewtonReport {
            converged: mismatch_pu < 1e-3,
            iterations,
            mismatch_pu,
        }
    }

    #[test]
    fn every_part_is_solved_by_itself() {
        // three of them: 1, 2 and 3, 4
        let whole = network(&[(0, 1), (0, 2), (2, 3), (3, 5), (5, 4)]);
        let all_with = |reports: [NewtonReport; 3]| {
            let mut asked = 0;
            let found = solve_each_part(&whole, |part| {
                asked += 1;
                if reports[asked - 1].mismatch_pu.is_infinite() {
                    return Err(NewtonError::Diverged { iteration: 3 });
                }
                let v = Complex64::new(asked as f64, 0.0);
                Ok((vec![v; part.rows.len()], reports[asked - 1]))
            });
            found.unwrap()
        };
        let found = all_with([after(4, 1e-9), after(2, 1e-4), after(3, 0.0)]);
        // the reference rows 0 and 5 belong to two of them, and are given
        let of_rows = [1, 2, 2, 3].map(|part| Complex64::new(f64::from(part), 0.0));
        assert_eq!(found.voltages[1..5], of_rows);
        assert_eq!((found.report, found.unsolved), (after(4, 1e-4), Vec::new()));
        // what is said is said of those that are not solved
        let found = all_with([after(9, 0.0), after(2, 0.1), after(5, 0.3)]);
        assert_eq!(found.report, after(5, 0.3));
        assert_eq!(found.unsolved, parts(&whole)[1..]);
        // with the voltages of the start where there are none
        let overflow = after(3, f64::INFINITY);
        let found = all_with([after(9, 0.0), overflow, after(2, 0.3)]);
        assert_eq!(found.report, overflow);
        assert_eq!(found.voltages[2..4], whole.v_start[2..4]);
        assert_eq!(found.voltages[4], of_rows[3]);
        // an error is one of the network, at a row of the network
        let failed = solve_each_part(&whole, |part| match part.its_own()[..] {
            [2, 3] => Err(NewtonError::IsolatedBus { bus: 1 }),
            _ => Ok((part.problem.v_start.clone(), after(1, 0.0))),
        });
        assert_eq!(failed, Err(NewtonError::IsolatedBus { bus: 2 }));
    }
}

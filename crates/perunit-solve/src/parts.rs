//! A network that falls apart at its reference rows.
//!
//! The voltage of a reference row is given, whatever is taken from it. So the
//! feeders from one busbar of an external grid do not act on each other, no
//! more than two islands do: each of them has its own power flow.

use std::ops::AddAssign;

use perunit_numeric::{BusType, CscMatrix, PfProblem};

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

/// The rows that are not reference rows, in groups that hang together without
/// these.
fn joined(problem: &PfProblem) -> Vec<Vec<usize>> {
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

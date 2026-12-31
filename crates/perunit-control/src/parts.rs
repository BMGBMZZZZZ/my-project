//! A network that falls apart at its reference rows.
//!
//! The voltage of a reference row is given, whatever is taken from it. So the
//! feeders from one busbar of an external grid do not act on each other, no
//! more than two islands do: each of them has its own power flow.

use std::ops::AddAssign;

use perunit_numeric::{BusType, CscMatrix, DcProblem, PfProblem};

use crate::{CountedDemand, ReactiveLimits};

/// Some rows of a network that share nothing with the others but reference
/// rows, as a problem of its own.
#[derive(Debug)]
pub(crate) struct Part {
    /// Which rows of the network its rows are, the reference rows it hangs on
    /// among them.
    pub(crate) rows: Vec<usize>,
    /// The same without the reference rows, which other parts can hang on too.
    pub(crate) its_own: Vec<usize>,
    pub(crate) problem: PfProblem,
    ranges: Vec<Option<(f64, f64)>>,
    counted: Vec<Option<CountedDemand>>,
    magnitudes: Option<DcProblem>,
}

impl Part {
    pub(crate) fn limits(&self) -> ReactiveLimits<'_> {
        ReactiveLimits {
            ranges: &self.ranges,
            counted: &self.counted,
            magnitudes: self.magnitudes.as_ref(),
        }
    }
}

/// Not a row of a part, or not in one yet.
const NONE: usize = usize::MAX;

/// Takes a network apart at its reference rows. The parts in which no machine
/// has a choice (`has_a_choice`) are one: there is nothing to look for in them
/// but a power flow.
pub(crate) fn parts(
    problem: &PfProblem,
    limits: &ReactiveLimits<'_>,
    has_a_choice: impl Fn(usize) -> bool,
) -> Vec<Part> {
    let mut with_a_choice = Vec::new();
    let mut without = Vec::new();
    for rows in joined(problem) {
        if rows.iter().any(|&row| has_a_choice(row)) {
            with_a_choice.push(rows);
        } else {
            without.extend(rows);
        }
    }
    if !without.is_empty() {
        with_a_choice.push(without);
    }
    let mut place = vec![NONE; problem.n_bus()];
    let of = |rows| part(problem, limits, rows, &mut place);
    with_a_choice.into_iter().map(of).collect()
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
/// `place` is for this function to work with.
fn part(
    problem: &PfProblem,
    limits: &ReactiveLimits<'_>,
    mut rows: Vec<usize>,
    place: &mut [usize],
) -> Part {
    let ybus = &problem.ybus;
    let is_given = |row: usize| problem.bus_types[row] == BusType::Ref;
    let beside = |&row: &usize| ybus.col_range(row).map(|p| ybus.row_idx()[p]);
    let given: Vec<usize> = (rows.iter().flat_map(beside))
        .filter(|&row| is_given(row))
        .collect();
    rows.sort_unstable();
    let its_own = rows.clone();
    rows.extend(given);
    rows.sort_unstable();
    rows.dedup();
    for (at, &row) in rows.iter().enumerate() {
        place[row] = at;
    }
    let magnitudes = limits.magnitudes.map(|whole| DcProblem {
        b: between(&whole.b, &rows, place, is_given),
        p: of_rows(&whole.p, &rows),
        reference: of_rows(&whole.reference, &rows),
    });
    let problem = PfProblem {
        base_mva: problem.base_mva,
        ybus: between(ybus, &rows, place, is_given),
        bus_types: of_rows(&problem.bus_types, &rows),
        s_sched: of_rows(&problem.s_sched, &rows),
        v_start: of_rows(&problem.v_start, &rows),
        i_sched: of_rows(&problem.i_sched, &rows),
    };
    for &row in &rows {
        place[row] = NONE;
    }
    Part {
        problem,
        ranges: of_rows(limits.ranges, &rows),
        counted: of_rows(limits.counted, &rows),
        magnitudes,
        its_own,
        rows,
    }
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
    place: &[usize],
    is_given: impl Fn(usize) -> bool,
) -> CscMatrix<T> {
    let mut entries = Vec::new();
    for &row in rows.iter().filter(|&&row| !is_given(row)) {
        for p in matrix.col_range(row) {
            let other = matrix.row_idx()[p];
            entries.push((place[other], place[row], matrix.values()[p]));
            // the column of a reference row can have entries for all parts
            if let Some(p) = matrix.position(row, other).filter(|_| is_given(other)) {
                entries.push((place[row], place[other], matrix.values()[p]));
            }
        }
    }
    CscMatrix::from_triplets(rows.len(), rows.len(), &entries)
}

//! Whether a network is operated at some voltages, and what it loses at them.

use std::collections::BTreeMap;

use perunit_numeric::Complex64;

use crate::Compiled;
use crate::caveat::{HIGHEST_PU, LOWEST_PU};
use crate::elements::Branch;

/// The lines, transformers and series impedances of a network by the rows at
/// which they end ([`Compiled::branches_at_rows`]), to look at a part of it
/// without a look at the rest.
#[derive(Debug)]
pub struct BranchesAtRows<'a> {
    branches: &'a [Branch],
    /// For every row the branches that end there, by position, each with the
    /// one of its two ends that does.
    ends: Vec<Vec<(usize, usize)>>,
}

/// What a network does at some voltages: [`BranchesAtRows::at`].
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Operated {
    /// Whether a network is operated so, which it is where
    /// [`Compiled::caveats_of`] has nothing to say.
    pub is_usual: bool,
    /// The real power that goes into the branches and does not come out
    /// again, per unit. Of two solutions of a power flow the one a network is
    /// operated at is the one with less.
    pub lost_pu: f64,
    /// The real power that goes into the branches at the rows at which more
    /// goes in than comes out, per unit.
    pub fed_in_pu: f64,
}

impl Compiled {
    /// The branches by the rows at which they end.
    pub fn branches_at_rows(&self) -> BranchesAtRows<'_> {
        let mut ends = vec![Vec::new(); self.problem.n_bus()];
        for (k, branch) in self.branches.iter().enumerate() {
            ends[branch.from].push((k, 0));
            ends[branch.to].push((k, 1));
        }
        BranchesAtRows {
            branches: &self.branches,
            ends,
        }
    }
}

impl BranchesAtRows<'_> {
    /// What these rows, in ascending order, and the branches that end at one
    /// of them do at these voltages.
    pub fn at(&self, voltages: &[Complex64], rows: &[usize]) -> Operated {
        let mut is_usual = true;
        let mut into_branches = Vec::with_capacity(rows.len());
        // at the other ends that are at none of these rows
        let mut beside: BTreeMap<usize, f64> = BTreeMap::new();
        for &row in rows {
            is_usual &= (LOWEST_PU..=HIGHEST_PU).contains(&voltages[row].norm());
            let mut here = 0.0;
            for &(k, end) in &self.ends[row] {
                let branch = &self.branches[k];
                let at = [branch.from, branch.to];
                let currents = branch.currents(voltages);
                let into = |end: usize| (voltages[at[end]] * currents[end].conj()).re;
                here += into(end);
                let other = 1 - end;
                let ends_beside = rows.binary_search(&at[other]).is_err();
                if ends_beside {
                    *beside.entry(at[other]).or_default() += into(other);
                }
                // once for each
                if (end == 0 || ends_beside) && branch.turned_across(voltages).re < 0.0 {
                    is_usual = false;
                }
            }
            into_branches.push(here);
        }
        into_branches.extend(beside.into_values());
        Operated {
            is_usual,
            lost_pu: into_branches.iter().sum(),
            fed_in_pu: into_branches.iter().filter(|p| **p > 0.0).sum(),
        }
    }
}

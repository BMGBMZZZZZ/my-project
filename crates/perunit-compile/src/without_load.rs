//! The voltages of a network without load, which the method of the
//! equivalent voltage source knows as multiples of the one at the fault.

use perunit_numeric::Complex64;

use crate::elements::Branch;
use crate::topology::Joints;

/// The voltages of a network in which no current flows: they differ by the
/// ratios of the transformers on the way, and by nothing where all of these
/// are nominal. Vector groups are left out here.
///
/// If the ratios around a loop do not multiply to one, or a phase shifter
/// turns the voltage in it, a current flows in it without any load, and it
/// depends on what the method leaves out. Between two rows with such a loop
/// on the way the ratio is not known. (Not for a ten-thousandth, which is
/// what is left of a ratio written into an impedance element with five
/// digits.)
pub(crate) struct WithoutLoad {
    /// For every row the first one that the branches join it to.
    island: Vec<usize>,
    /// For every row the first of those with a known ratio to it.
    part: Vec<usize>,
    /// The voltage as a multiple of that of the first row of the part.
    voltage: Vec<Complex64>,
    /// The same by some way from the first row of the island, whatever other
    /// ways there are.
    by_some_way: Vec<Complex64>,
}

impl WithoutLoad {
    /// Of a network with a row for every one of `joints`, and these branches.
    pub(crate) fn of(joints: &Joints, branches: &[Branch]) -> Self {
        let every = follow(joints, branches, |_| true);
        let taps = || branches.iter().map(Branch::tap);
        // the loops with a current of their own
        let mut closed = vec![false; branches.len()];
        for (k, (branch, tap)) in branches.iter().zip(taps()).enumerate() {
            let expected = every.1[branch.to] * tap;
            let found = every.1[branch.from];
            // not so if either is NaN
            let consistent = (found - expected).norm() <= 1e-4 * expected.norm();
            closed[joints.loop_of[k]] |= !consistent;
        }
        let known = if closed.contains(&true) {
            follow(joints, branches, |k| !closed[joints.loop_of[k]])
        } else {
            every.clone()
        };
        Self {
            island: joints.island.clone(),
            part: known.0,
            voltage: known.1,
            by_some_way: every.1,
        }
    }

    /// The voltage of `row` as a multiple of that of `reference`; `None` if it
    /// is not known, and if nothing joins the two.
    pub(crate) fn ratio(&self, row: usize, reference: usize) -> Option<Complex64> {
        (self.part[row] == self.part[reference])
            .then(|| self.voltage[row] / self.voltage[reference])
    }

    /// The same by some way between the two, whatever other ways there are.
    pub(crate) fn ratio_by_some_way(&self, row: usize, reference: usize) -> Complex64 {
        self.by_some_way[row] / self.by_some_way[reference]
    }

    /// The voltages in every row as multiples of that at `row`. NaN where
    /// that is not known. In another part of the network it is 1 if all the
    /// ratios there are nominal, and else nothing says what its voltage is.
    pub(crate) fn as_multiples_of(&self, row: usize) -> Vec<Complex64> {
        const UNKNOWN: Complex64 = Complex64::new(f64::NAN, f64::NAN);
        let n = self.island.len();
        // the islands in which some ratio is not nominal
        let mut off = vec![false; n];
        for k in 0..n {
            let nominal = (self.voltage[k] - Complex64::ONE).norm() < 1e-9;
            off[self.island[k]] |= !nominal || self.part[k] != self.island[k];
        }
        let known = |other: usize| match self.ratio(other, row) {
            Some(ratio) => ratio,
            None if self.island[other] == self.island[row] || off[self.island[other]] => UNKNOWN,
            None => Complex64::ONE,
        };
        (0..n).map(known).collect()
    }
}

/// For every row the first one that the branches wanted join it to, and its
/// voltage as a multiple of that one's by the first way found.
fn follow(
    joints: &Joints,
    branches: &[Branch],
    wanted: impl Fn(usize) -> bool,
) -> (Vec<usize>, Vec<Complex64>) {
    let n = joints.neighbours.len();
    let mut first = vec![usize::MAX; n];
    let mut voltage = vec![Complex64::ONE; n];
    for start in 0..n {
        if first[start] != usize::MAX {
            continue;
        }
        first[start] = start;
        let mut found = vec![start];
        let mut next = 0;
        while let Some(&here) = found.get(next) {
            next += 1;
            for &(there, k) in &joints.neighbours[here] {
                if first[there] != usize::MAX || !wanted(k) {
                    continue;
                }
                let tap = branches[k].tap();
                voltage[there] = voltage[here]
                    * if branches[k].from == here {
                        tap.inv()
                    } else {
                        tap
                    };
                first[there] = start;
                found.push(there);
            }
        }
    }
    (first, voltage)
}

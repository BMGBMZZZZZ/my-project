//! Whether the d.c. components of a network decay.
//!
//! That of one resistance and one inductance does if both are positive. In a
//! network it is a sum of exponentials, and all of them decay if the
//! resistances and the inductances that the network has over its loops are
//! positive definite matrices. Not every branch needs positive ones for that:
//! the star that stands for a three-winding transformer often has a negative
//! reactance, and what lies in a loop with the negative resistance of an
//! equivalent can make up for it. Where it does not, what is called a d.c.
//! component grows without end. It has no peak, makes no heat that can be
//! told, and nothing of it is left. In a large network that is a matter of
//! what is near the loop: a fault far away from it sees next to nothing of it,
//! and has the d.c. component of all the others.
//!
//! At a real number for the complex frequency, `p`, every branch is a
//! resistance `R + p L`, and all of them are positive over the loops when the
//! admittance matrix has as many negative pivots as there are negative
//! branches: the two matrices are what is left of one and the same when it is
//! reduced in two ways, and the signs of its eigenvalues are known from
//! either. None negative at a very low and at a very high `p` means none of
//! the resistances and none of the inductances.

use std::collections::{BTreeMap, BTreeSet};
use std::iter::zip;
use std::sync::OnceLock;

use perunit_model::{ElementRef, Kind};
use perunit_numeric::Complex64;

use crate::Branch;
use crate::short_circuit::Feed;

/// The numbers `p` at which the loops are looked at, as multiples of
/// `2 pi f`. What grows by less than three per cent in a second passes for
/// what does not grow, and a reactance of less than a ten-thousandth of the
/// resistance for none. They are no round numbers: at one of these, those of
/// a table could make nothing of `R + p L`.
const AT: [f64; 3] = [0.97e-4, 0.83, 1.03e4];

/// What a fault or a source may see of the negative resistances and
/// reactances for the growth to be no matter there: by how much its impedance
/// would be another one, as a share, if they were positive. What is left of a
/// d.c. component is then off by a few times as much of its first peak.
const UNSEEN: f64 = 1e-4;

/// The least that a pivot may be as a share of what is beside it, as long as
/// there is one that is more.
const LEAST_PIVOT: f64 = 0.1;

/// The loops of a network that has an element with a negative resistance or
/// reactance.
#[derive(Debug, Clone)]
pub(crate) struct Loops {
    /// It at every `p`.
    network: [Conductances; 3],
    /// The same if those resistances and reactances were positive.
    if_positive: [Conductances; 3],
    /// The impedance of a fault at every row.
    through: Vec<Complex64>,
    /// Whether that of a fault at a row decays, where it was asked for.
    decays: Vec<OnceLock<bool>>,
    /// Whether that of a source at any row does in a fault at a row.
    of_sources: Vec<OnceLock<Vec<bool>>>,
    /// The elements with a negative resistance or reactance, each with a row.
    negative: Vec<(usize, ElementRef)>,
}

impl Loops {
    /// `None` if no element has a negative resistance or reactance: in such a
    /// network every d.c. component decays. The impedances of `feeds`, given
    /// by `of`, are positive always. An impedance element that is not the same
    /// either way counts with its mean.
    pub(crate) fn of(
        branches: &[Branch],
        feeds: &[Feed],
        of: fn(&Feed) -> Complex64,
        through: &[Complex64],
    ) -> Option<Self> {
        let negative = negative_elements(branches);
        if negative.is_empty() {
            return None;
        }
        let n = through.len();
        let network = |p: f64, positive: bool| {
            let resistance = |branch: &Branch| {
                let z = branch.series_admittance().inv();
                match positive && negative.contains(&branch.element) {
                    true => z.re.abs() + p * z.im.abs(),
                    false => z.re + p * z.im,
                }
            };
            let of_feed = |feed: &Feed| (feed.row, of(feed).re + p * of(feed).im);
            Conductances::of(branches, resistance, feeds.iter().map(of_feed), n)
        };
        let place = |b: &&Branch| negative.contains(&b.element);
        Some(Self {
            network: AT.map(|p| network(p, false)),
            if_positive: AT.map(|p| network(p, true)),
            through: through.to_vec(),
            decays: vec![OnceLock::new(); n],
            of_sources: vec![OnceLock::new(); n],
            negative: { branches.iter().filter(place) }
                .map(|b| (b.from, b.element))
                .collect(),
        })
    }

    /// Whether the d.c. component of a fault at `row` decays, or all that it
    /// has of one that grows is next to nothing.
    pub(crate) fn decay(&self, row: usize) -> bool {
        *self.decays[row].get_or_init(|| self.are_positive(row) || self.are_unseen(row))
    }

    /// The same of what a source at the row `source` has of a fault at `row`.
    pub(crate) fn decay_of_a_source(&self, row: usize, source: usize) -> bool {
        let of_sources = || {
            let mut unseen = vec![true; self.through.len()];
            if !self.are_positive(row) {
                for (is, would) in zip(&self.network, &self.if_positive) {
                    let [is, would] = [is, would].map(|network| network.voltages(row));
                    for (unseen, (is, would)) in zip(&mut unseen, zip(is, would)) {
                        *unseen &= is_the_same(is, would);
                    }
                }
            }
            unseen
        };
        self.decay(row) && (source == row || self.of_sources[row].get_or_init(of_sources)[source])
    }

    /// Whether all loops in the part of the network around `row` are
    /// positive, that which a fault there closes among them. In between two
    /// `p` they are where they are at both.
    fn are_positive(&self, row: usize) -> bool {
        let mut at = zip(AT, &self.network).step_by(2);
        at.all(|(p, network)| {
            let through = self.through[row].re + p * self.through[row].im;
            network.has_positive_loops(row) && network.impedance(row) + through > 0.0
        })
    }

    /// Whether a fault at `row` would see the same if no element had a
    /// negative resistance or reactance.
    fn are_unseen(&self, row: usize) -> bool {
        zip(&self.network, &self.if_positive).all(|(is, would)| {
            let [is, would] = [is, would].map(|network| network.impedance(row));
            is_the_same(is.into(), would.into())
        })
    }

    /// The elements with a negative resistance or reactance in the part of
    /// the network that `row` is in.
    pub(crate) fn negative_around(&self, row: usize) -> Vec<ElementRef> {
        let [network, ..] = &self.network;
        let part = network.part_of(row);
        let there = |&&(at, _): &&(usize, ElementRef)| network.part_of(at) == part;
        let mut out: Vec<_> = self.negative.iter().filter(there).map(|n| n.1).collect();
        out.sort_unstable();
        out.dedup();
        out
    }
}

fn is_the_same(is: Complex64, would: Complex64) -> bool {
    is == would || (is - would).norm() <= UNSEEN * would.norm()
}

/// The elements that have a negative resistance or reactance. A three-winding
/// transformer often has one in a branch of the star that stands for it, and
/// is an element with positive ones all the same: between its terminals.
fn negative_elements(branches: &[Branch]) -> BTreeSet<ElementRef> {
    let mut stars: BTreeMap<ElementRef, Vec<&Branch>> = BTreeMap::new();
    let mut out = BTreeSet::new();
    for branch in branches {
        let z = branch.series_admittance().inv();
        if branch.element.kind == Kind::Trafo3w {
            stars.entry(branch.element).or_default().push(branch);
        } else if z.re < 0.0 || z.im < 0.0 {
            out.insert(branch.element);
        }
    }
    out.extend(stars.into_iter().filter_map(|(element, legs)| {
        // at the voltage of the star point, which the first of them ends at
        // or all begin at
        let ends = legs[1..].iter().all(|leg| leg.from == legs[0].to);
        let at_star = |(k, leg): (usize, &&Branch)| {
            let turns = if k == 0 && ends { 1.0 } else { leg.ratio };
            leg.series_admittance().inv() * turns * turns
        };
        let z: Vec<_> = legs.iter().enumerate().map(at_star).collect();
        let [r, x] = [|z: &Complex64| z.re, |z: &Complex64| z.im];
        let positive = |part: fn(&Complex64) -> f64| is_positive_star(z.iter().map(part).collect());
        (!positive(r) || !positive(x)).then_some(element)
    }));
    out
}

/// Whether whatever flows between the ends of a star loses in it, or stores:
/// whether no leg is negative, or a single one by no more than all others have
/// in parallel.
fn is_positive_star(mut legs: Vec<f64>) -> bool {
    legs.sort_unstable_by(f64::total_cmp);
    let (least, others) = legs.split_first().expect("it has legs");
    let parallel = others.iter().map(|z| z.recip()).sum::<f64>().recip();
    let makes_up = others.iter().all(|&z| z > 0.0) && -least <= parallel;
    *least >= 0.0 || others.is_empty() || makes_up
}

/// A row of a matrix that is being eliminated.
#[derive(Default, Clone)]
struct Row {
    /// Its entries but that on the diagonal.
    beside: BTreeMap<usize, Complex64>,
    /// The sum of all its entries, in place of that on the diagonal: what
    /// goes to earth. Where all conductances are positive nothing is taken
    /// from anything in the elimination then, and rounding cannot turn a sign
    /// beside a very small impedance.
    sum: Complex64,
}

impl Row {
    fn diagonal(&self) -> f64 {
        self.sum.re - self.beside.values().map(|y| y.re).sum::<f64>()
    }

    /// How large the diagonal is against what is beside it.
    fn pivot_share(&self) -> f64 {
        let largest = self.beside.values().map(|y| y.norm()).fold(0.0, f64::max);
        match self.beside.is_empty() {
            true => f64::INFINITY,
            false => self.diagonal().abs() / largest,
        }
    }
}

/// The elimination of one row.
#[derive(Debug, Clone)]
struct Step {
    pivot: f64,
    /// What was beside it then, in the columns of rows that came later.
    beside: Vec<(usize, Complex64)>,
}

/// The admittance matrix of a network at a real `p`, eliminated row by row.
#[derive(Debug, Clone)]
struct Conductances {
    /// Which number every row had in that.
    place: Vec<usize>,
    /// By that number, as are the rows in them.
    steps: Vec<Step>,
    /// By that number: the last of the same part of the network.
    last: Vec<usize>,
    /// At the last of every part: how many negative branches there are in it
    /// more than negative pivots.
    excess: Vec<isize>,
}

impl Conductances {
    /// Of `n` rows. `resistance` is `R + p L` of a branch, and the `sources`
    /// have the row and that of each.
    fn of(
        branches: &[Branch],
        resistance: impl Fn(&Branch) -> f64,
        sources: impl Iterator<Item = (usize, f64)>,
        n: usize,
    ) -> Self {
        let mut rows = vec![Row::default(); n];
        let mut negative = vec![0_isize; n];
        for branch in branches {
            let (from, to, tap) = (branch.from, branch.to, branch.tap());
            if from == to && tap == Complex64::ONE {
                continue; // both ends at one row: no current of the others is in it
            }
            let g = resistance(branch).recip();
            negative[from] += isize::from(g < 0.0);
            if from != to {
                *rows[from].beside.entry(to).or_default() -= g / tap.conj();
                *rows[to].beside.entry(from).or_default() -= g / tap;
            }
            // nothing without a ratio
            rows[from].sum += g / tap.conj() * (tap.inv() - 1.0);
            rows[to].sum += g * (1.0 - tap.inv());
        }
        for (row, resistance) in sources {
            rows[row].sum += resistance.recip();
        }
        let (place, steps) = eliminate(rows);
        // the elimination makes a tree of every part of the network, whose
        // root is the last of it
        let next = |k: usize| steps[k].beside.iter().map(|&(later, _)| later).min();
        let mut excess = vec![0; n];
        for (row, count) in negative.into_iter().enumerate() {
            excess[place[row]] += count;
        }
        for k in 0..n {
            excess[k] -= isize::from(steps[k].pivot < 0.0);
            if let Some(next) = next(k) {
                excess[next] += excess[k];
            }
        }
        let mut last: Vec<usize> = (0..n).collect();
        for k in (0..n).rev() {
            last[k] = next(k).map_or(k, |next| last[next]);
        }
        Self {
            place,
            steps,
            last,
            excess,
        }
    }

    /// The part of the network that a row is in, by a number of its own.
    fn part_of(&self, row: usize) -> usize {
        self.last[self.place[row]]
    }

    /// Whether none of the loops around `row` is negative, without a fault.
    fn has_positive_loops(&self, row: usize) -> bool {
        self.excess[self.part_of(row)] <= 0
    }

    /// What a fault at `row` sees of the network: infinite where nothing
    /// feeds it.
    fn impedance(&self, row: usize) -> f64 {
        let mut left = BTreeMap::from([(self.place[row], Complex64::ONE)]);
        let mut z = 0.0;
        while let Some((k, share)) = left.pop_first() {
            let Step { pivot, beside } = &self.steps[k];
            z += share.norm_sqr() / pivot;
            for &(later, y) in beside {
                *left.entry(later).or_default() -= y.conj() * share / pivot;
            }
        }
        z
    }

    /// The voltages at all rows if a unit of current flows in at `row`.
    fn voltages(&self, row: usize) -> Vec<Complex64> {
        let mut v = vec![Complex64::ZERO; self.steps.len()];
        v[self.place[row]] = Complex64::ONE;
        for (k, Step { pivot, beside }) in self.steps.iter().enumerate() {
            let share = v[k] / pivot;
            for &(later, y) in beside {
                v[later] -= y.conj() * share;
            }
        }
        for (k, Step { pivot, beside }) in self.steps.iter().enumerate().rev() {
            let others: Complex64 = beside.iter().map(|&(later, y)| y * v[later]).sum();
            v[k] = (v[k] - others) / pivot;
        }
        self.place.iter().map(|&k| v[k]).collect()
    }
}

/// The number of every row in the elimination, and by that its steps. Every
/// time it is a row with few others beside it whose diagonal is no small part
/// of them.
fn eliminate(mut rows: Vec<Row>) -> (Vec<usize>, Vec<Step>) {
    let mut place = vec![0; rows.len()];
    let mut steps: Vec<Step> = Vec::with_capacity(rows.len());
    let queue = rows.iter().enumerate();
    let mut queue: BTreeSet<(usize, usize)> =
        queue.map(|(row, of)| (of.beside.len(), row)).collect();
    loop {
        let share = |&&(_, row): &&(usize, usize)| rows[row].pivot_share();
        let mut good = queue.iter().filter(|at| share(at) >= LEAST_PIVOT);
        let best = || { queue.iter() }.max_by(|a, b| share(a).total_cmp(&share(b)));
        let Some(&(others, row)) = good.next().or_else(best) else {
            break;
        };
        queue.remove(&(others, row));
        let pivot = rows[row].diagonal();
        let Row { beside, sum } = std::mem::take(&mut rows[row]);
        for (&there, y) in &beside {
            let to = &mut rows[there];
            queue.remove(&(to.beside.len(), there));
            to.beside.remove(&row);
            let share = y.conj() / pivot;
            for (&other, y) in beside.iter().filter(|&(&other, _)| other != there) {
                *to.beside.entry(other).or_default() -= share * y;
            }
            to.sum -= share * sum;
            queue.insert((to.beside.len(), there));
        }
        place[row] = steps.len();
        let beside = beside.into_iter().collect();
        steps.push(Step { pivot, beside });
    }
    for (at, _) in steps.iter_mut().flat_map(|step| &mut step.beside) {
        *at = place[*at];
    }
    (place, steps)
}

#[cfg(test)]
mod tests {
    use super::*;

    const N: usize = 5;

    fn way(element: (Kind, i64), from: usize, to: usize, z: Complex64, ratio: f64) -> Branch {
        let y = z.inv();
        Branch {
            element: ElementRef::new(element.0, element.1),
            from,
            to,
            y: [y / (ratio * ratio), -y / ratio, -y / ratio, y],
            x: z.im,
            ratio,
            shift: 0.0,
            tap_shift: 0.0,
            windings: [1.0; 2],
            to_earth: None,
        }
    }

    /// Lines between two rows each, by resistance and reactance.
    fn lines(of: &[(usize, usize, f64, f64)]) -> Vec<Branch> {
        let line = |(k, &(from, to, r, x)): (usize, &_)| {
            way((Kind::Line, k as i64), from, to, Complex64::new(r, x), 1.0)
        };
        of.iter().enumerate().map(line).collect()
    }

    /// Of a network of `N` rows with sources at some of them, for bolted
    /// faults.
    fn loops(branches: &[Branch], sources: &[(usize, f64, f64)]) -> Option<Loops> {
        let feed = |&(row, r, x): &(usize, f64, f64)| Feed {
            element: ElementRef::new(Kind::ExtGrid, row as i64),
            position: 0,
            row,
            z: Complex64::new(r, x),
            for_peak: None,
            machine: None,
        };
        let feeds: Vec<_> = sources.iter().map(feed).collect();
        Loops::of(branches, &feeds, |feed| feed.z, &[Complex64::ZERO; N])
    }

    fn decays(loops: &Option<Loops>) -> [bool; N] {
        let loops = loops.as_ref().expect("something is negative");
        std::array::from_fn(|row| loops.decay(row))
    }

    #[test]
    fn a_ring_decays_if_what_is_in_it_makes_up_for_the_negative_part() {
        // A fault at row 1 sees 0.05 beside 0.05 - 0.0583, which is -0.00995,
        // and the 0.01 of the source. Of the reactances, 0.1 beside -0.05 are
        // -0.1, as much as the source has.
        for (r, x, all) in [
            (-0.0583, 0.1, true),
            (-0.0584, 0.1, false),
            (0.02, -0.1499, true),
            (0.02, -0.1501, false),
            (-0.1001, 0.1, false),
        ] {
            let ring = lines(&[(0, 1, 0.05, 0.1), (1, 2, r, x), (2, 0, 0.05, 0.1)]);
            let loops = loops(&ring, &[(0, 0.01, 0.1)]);
            // a fault at the source drives nothing through the ring
            assert_eq!(decays(&loops)[..3], [true, all, all], "{r} {x}");
            let named = loops.unwrap().negative_around(0);
            assert_eq!(named, [ElementRef::new(Kind::Line, 1)]);
        }
        let sound = lines(&[(0, 1, 0.0, 0.1), (0, 1, 0.02, 0.0)]);
        assert!(loops(&sound, &[(0, 0.01, 0.1)]).is_none());
    }

    #[test]
    fn in_a_dead_end_only_the_faults_behind_it_see_a_negative_resistance() {
        let ways = lines(&[(0, 1, 0.02, 0.1), (1, 2, -0.05, 0.1), (2, 3, 0.1, 0.1)]);
        let behind = loops(&ways, &[(0, 0.01, 0.1)]);
        // 0.03 - 0.05 is negative, and 0.1 more makes up for it; nothing is at row 4
        assert_eq!(decays(&behind), [true, true, false, true, true]);
        // a source at the other end does not help a fault in between
        let from_both = loops(&ways, &[(0, 0.01, 0.1), (3, 0.01, 0.1)]);
        assert_eq!(decays(&from_both)[..4], [true, true, false, true]);
        // and closes a loop that grows if what is there does not make up for it
        let from_both = loops(&ways[..2], &[(0, 0.01, 0.1), (2, 0.01, 0.1)]);
        assert_eq!(decays(&from_both)[..3], [false; 3]);
    }

    #[test]
    fn what_grows_by_next_to_nothing_does_not_grow() {
        // R/L in terms of 2 pi f: at 50 Hz by 1.6 and 6 % within a second
        for (r, all) in [(-1e-5, true), (-4e-5, false)] {
            let at = decays(&loops(&lines(&[(0, 1, r, 0.1)]), &[(0, 0.0, 0.1)]));
            assert_eq!(at[1], all, "{r}");
        }
    }

    #[test]
    fn a_star_with_a_negative_leg_is_positive_as_three_windings_are() {
        let legs = |z: [f64; 3], ratio: f64| {
            let leg = |k: usize, from, to| {
                let z = Complex64::new(0.001, z[k]);
                // the star point has the voltage of the first winding
                let (z, ratio) = if k == 1 {
                    (z / (ratio * ratio), ratio)
                } else {
                    (z, 1.0)
                };
                way((Kind::Trafo3w, 7), from, to, z, ratio)
            };
            vec![leg(0, 0, 4), leg(1, 4, 1), leg(2, 4, 2)]
        };
        let star = BTreeSet::from([ElementRef::new(Kind::Trafo3w, 7)]);
        for ratio in [1.0, 1.3, 0.7] {
            // 10.5, 6.5 and 17.5 % between the windings
            assert!(negative_elements(&legs([0.1075, -0.0025, 0.0675], ratio)).is_empty());
            // 15 % in parallel with 15 % are 7.5
            assert!(negative_elements(&legs([0.15, -0.0749, 0.15], ratio)).is_empty());
            assert_eq!(negative_elements(&legs([0.15, -0.0751, 0.15], ratio)), star);
            assert_eq!(negative_elements(&legs([-0.0751, 0.15, 0.15], ratio)), star);
        }
        // two of the windings: what lies between them counts
        let two = |z| legs(z, 1.0)[1..].to_vec();
        assert!(negative_elements(&two([0.0, -0.01, 0.02])).is_empty());
        assert_eq!(negative_elements(&two([0.0, -0.03, 0.02])), star);
        // and one leads nowhere
        assert!(negative_elements(&legs([-0.1, 0.0, 0.0], 1.0)[..1]).is_empty());
    }

    #[test]
    fn a_connection_of_next_to_nothing_and_one_to_itself_change_no_sign() {
        for tiny in [1e-6, 1e-12, 1e-18] {
            for (r, all) in [(-0.0583, true), (-0.0584, false)] {
                let ways = [
                    (0, 1, 0.05, 0.1),
                    (1, 2, r, 0.1),
                    (2, 0, 0.05, 0.1),
                    (1, 3, tiny, 0.0),
                    (2, 4, 0.0, tiny),
                    (3, 3, -1.0, -1.0),
                ];
                let at = decays(&loops(&lines(&ways), &[(0, 0.01, 0.1)]));
                assert_eq!(at, [true, all, all, all, all], "{tiny} {r}");
            }
        }
    }

    #[test]
    fn a_fault_that_sees_nothing_of_what_grows_has_what_decays() {
        // a loop that grows between the rows 0 and 1, and the rows 2 and 3
        // behind lines, each with a source that holds the voltage
        let sources = [0, 1, 2, 3].map(|row| (row, 0.01, 0.1));
        let ways = |x: f64| lines(&[(0, 1, -0.08, 0.1), (1, 2, 0.1 * x, x), (2, 3, 0.1 * x, x)]);
        assert_eq!(decays(&loops(&ways(0.1), &sources))[..4], [false; 4]);
        let far = loops(&ways(1.0), &sources);
        assert_eq!(decays(&far)[..4], [false, false, false, true]);
        // of that fault all sources but the one beside it have a part that
        // grows, and next to nothing of the fault
        let far = far.unwrap();
        let of_sources = |row| [0, 1, 2, 3].map(|source| far.decay_of_a_source(row, source));
        assert_eq!(of_sources(3), [false, false, false, true]);
        assert_eq!(of_sources(0), [false; 4]);
    }

    #[test]
    fn the_voltages_are_those_of_the_impedance_and_balance_the_currents() {
        let mut ways = lines(&[(0, 1, 0.02, 0.1), (1, 2, -0.05, 0.2), (2, 0, 0.1, 0.3)]);
        ways.push(way((Kind::Trafo, 0), 2, 3, Complex64::new(0.01, 0.1), 1.05));
        ways[1].y[1] *= Complex64::I;
        ways[1].y[2] *= -Complex64::I;
        ways[1].shift = std::f64::consts::FRAC_PI_2;
        let loops = loops(&ways, &[(0, 0.01, 0.1), (3, 0.02, 0.3)]).unwrap();
        for (p, network) in zip(AT, &loops.network) {
            for row in 0..4 {
                let v = network.voltages(row);
                assert!((v[row].re / network.impedance(row) - 1.0).abs() < 1e-12);
                let mut out = [Complex64::ZERO; N];
                out[0] += v[0] / (0.01 + p * 0.1);
                out[3] += v[3] / (0.02 + p * 0.3);
                for way in &ways {
                    let z = way.series_admittance().inv();
                    let i = (v[way.from] / way.tap() - v[way.to]) / (z.re + p * z.im);
                    out[way.from] += i / way.tap().conj();
                    out[way.to] -= i;
                }
                out[row] -= 1.0;
                assert!(out.iter().all(|i| i.norm() < 1e-9), "{p} {row} {out:?}");
            }
        }
    }
}

//! What is left of a three-phase fault when a circuit breaker opens: the
//! symmetrical breaking current `Ib` and the d.c. component (IEC
//! 60909-0:2016, clauses 9 and 10).
//!
//! The current of a machine near the fault decays within the first tenths
//! of a second, by the factor `mu` for a synchronous machine and by `mu q`
//! for an asynchronous one; a network feeder and a converter keep theirs.
//! How that adds up at the fault depends on how the sources reach it
//! ([`Ways`]).
//!
//! The d.c. component is solved for, not estimated from a ratio `R/X`; the
//! module `decay` says how.
//!
//! The text of the standard was not at hand. `docs/reports/M2S.md`
//! ("Breaking current") says where the numbers here come from and what they
//! were checked against.

use std::collections::BTreeMap;
use std::f64::consts::TAU;

use perunit_numeric::{Complex64, r_over_x};

use crate::decay::Decay;
use crate::shares::Seen;
use crate::short_circuit::{Feed, ShortCircuit};
use crate::topology::{Joints, Side};
use crate::without_load::WithoutLoad;

/// When a circuit breaker opens, and how the sources reach the fault.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Breaking {
    /// The minimum time delay in seconds: from the beginning of the fault
    /// until the contacts of the first pole part. The standard has factors
    /// from 0.02 s on; before that nothing is taken to have decayed but the
    /// d.c. component.
    pub delay_s: f64,
    /// How the sources reach the fault.
    pub ways: Ways,
}

impl Breaking {
    /// By what angle a network of `f_hz` has turned when the breaker opens.
    pub(crate) fn angle(&self, f_hz: f64) -> f64 {
        TAU * f_hz * self.delay_s
    }
}

/// How the sources reach a fault, which decides how what is left of their
/// currents adds up there. Where that comes to more than the initial current,
/// it is the initial current that is left.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Ways {
    /// As the network has it: [`Common`](Ways::Common) if some part of the
    /// network without the faulted bus holds more than one source, or if
    /// several feed a fault that has an impedance itself, and
    /// [`Own`](Ways::Own) otherwise. What is less than a hundredth of the
    /// fault does not decide: a source by its current, an impedance on the
    /// way that all sources have in common by its size. The d.c. component is
    /// that of the network.
    OfTheNetwork,
    /// Each by a way of its own. The current of every source at the fault
    /// decays for itself, `Ib = sum mu q I"k` of the magnitudes. The d.c.
    /// component is that of the network.
    Own,
    /// By common ones. When a machine there has less to give, the others
    /// give more: the standard's formula for meshed networks takes
    /// `dU" / (c Un / sqrt(3)) (1 - mu q) I"k` of every machine from the
    /// initial current, with the voltage `dU"` across its reactance. The
    /// d.c. component is what method C of the standard makes of it, by one
    /// `R/X` at an equivalent frequency.
    Common,
}

/// What of a source's data decides how its current decays.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Machine {
    /// Its rated current, per unit of the base current at its row.
    pub(crate) rated: f64,
    /// Of an asynchronous machine, its rated active power per pair of poles
    /// in MW.
    pub(crate) mw_per_pole_pair: Option<f64>,
}

/// The delays in seconds for which the standard has a curve of `mu` and one
/// of `q`. The last holds for longer delays too.
const DELAYS: [f64; 4] = [0.02, 0.05, 0.10, 0.25];

/// What single precision or a difference of two times may leave of a delay is
/// taken for the delay.
const ROUNDED: f64 = 1.0 + 1e-6;

/// What the curves say for `delay_s`, linear between two of them.
fn between(delay_s: f64, curve: impl Fn(usize) -> f64) -> f64 {
    match DELAYS.iter().position(|&delay| delay_s * ROUNDED < delay) {
        None => curve(DELAYS.len() - 1),
        Some(0) => 1.0,
        Some(k) => {
            let share = (delay_s - DELAYS[k - 1]) / (DELAYS[k] - DELAYS[k - 1]);
            (1.0 - share) * curve(k - 1) + share * curve(k)
        }
    }
}

/// `mu`, the share of its initial current that a machine has left which fed
/// `ratio` times its rated current in the beginning.
fn mu(ratio: f64, delay_s: f64) -> f64 {
    const CURVES: [[f64; 3]; 4] = [
        [0.84, 0.26, 0.26],
        [0.71, 0.51, 0.30],
        [0.62, 0.72, 0.32],
        [0.56, 0.94, 0.38],
    ];
    between(delay_s, |k| {
        let [a, b, c] = CURVES[k];
        (a + b * (-c * ratio).exp()).min(1.0)
    })
}

/// `q`, the further decay of an asynchronous machine, from its rated active
/// power per pair of poles. That of a small one is over soon.
fn q(mw_per_pole_pair: f64, delay_s: f64) -> f64 {
    const CURVES: [[f64; 2]; 4] = [[1.03, 0.12], [0.79, 0.12], [0.57, 0.12], [0.26, 0.10]];
    between(delay_s, |k| {
        let [a, b] = CURVES[k];
        (a + b * mw_per_pole_pair.ln()).clamp(0.0, 1.0)
    })
}

impl Machine {
    /// The share of its initial current that the machine has left, `mu` or
    /// `mu q`. All of it if that was twice the rated current or less: such a
    /// fault is far from the machine.
    fn keeps(&self, current: f64, delay_s: f64) -> f64 {
        let ratio = current / self.rated;
        if ratio <= 2.0 {
            return 1.0;
        }
        mu(ratio, delay_s) * self.mw_per_pole_pair.map_or(1.0, |m| q(m, delay_s))
    }
}

/// `fc / f` of method C for the d.c. component `f t` periods after the
/// beginning of the fault. The standard's bands are "less than": at an edge
/// the next one holds, whose lower frequency goes with the slower decay.
pub(crate) fn dc_frequency_ratio(periods: f64) -> f64 {
    match periods * ROUNDED {
        f if f < 1.0 => 0.27,
        f if f < 2.5 => 0.15,
        f if f < 5.0 => 0.092,
        _ => 0.055,
    }
}

/// What the breaking currents of several faults have in common.
pub(crate) struct Opening<'a> {
    network: &'a ShortCircuit,
    breaking: Breaking,
    /// `2 pi f t`.
    angle: f64,
    decay: Decay<'a>,
    joints: Joints,
    without_load: WithoutLoad,
}

/// What is left of a three-phase fault when the breaker opens, as shares of
/// the current that the equivalent voltage source drives in the beginning.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Left {
    /// `Ib` as a share of `I"k`.
    pub(crate) symmetrical: f64,
    /// The d.c. component as a share of `sqrt(2) I"k`; NaN where the
    /// impedances are not those of resistances and inductances.
    pub(crate) dc: f64,
}

/// What a source feeds into a fault in the beginning.
struct Share {
    row: usize,
    /// On the voltage level of the fault, per unit there.
    current: Complex64,
    /// Whether its angle and magnitude there are known, or the ratio is one
    /// of several that differ.
    known: bool,
    /// The share of it that is left when the breaker opens.
    keeps: f64,
}

/// What is less than this share of a fault does not decide how its current is
/// added up.
const NEGLIGIBLE: f64 = 0.01;

impl<'a> Opening<'a> {
    /// For the faults of `network`, or `None` if it was not compiled for
    /// their breaking currents.
    pub(crate) fn of(network: &'a ShortCircuit, f_hz: f64) -> Option<Self> {
        let breaking = network.options.currents.breaking?;
        let angle = breaking.angle(f_hz);
        let joints = network.joints();
        Some(Self {
            network,
            breaking,
            angle,
            decay: Decay::of(
                &network.problem,
                network.growth.opening.as_ref(),
                angle,
                network.places.opening?,
                network.places.both,
            ),
            without_load: WithoutLoad::of(&joints, &network.branches),
            joints,
        })
    }

    /// When the breaker opens.
    pub(crate) fn delay_s(&self) -> f64 {
        self.breaking.delay_s
    }

    /// The share of its current that `feed` has left which fed in `current`
    /// per unit in the beginning.
    pub(crate) fn keeps(&self, feed: &Feed, current: Complex64) -> f64 {
        let machine = feed.machine.as_ref();
        machine.map_or(1.0, |m| m.keeps(current.norm(), self.breaking.delay_s))
    }

    /// What is left of the three-phase fault that sees `seen`.
    pub(crate) fn left(&self, seen: Seen<'_>) -> Left {
        let row = seen.row;
        let c = self.network.problem.voltage_factor[row];
        let first = c / seen.z;
        let mut shares = Vec::new();
        let mut common = first;
        for feed in &self.network.feeds {
            // what it feeds into the network; nothing where no way leads to the fault
            let current = self.transfer(feed, seen) * first / feed.z;
            if current == Complex64::ZERO {
                continue;
            }
            let keeps = self.keeps(feed, current);
            let drop = Complex64::new(0.0, feed.z.im) * current / c;
            common -= drop * (1.0 - keeps) * current;
            let known = self.without_load.ratio(feed.row, row);
            let ratio = known.unwrap_or_else(|| self.without_load.ratio_by_some_way(feed.row, row));
            shares.push(Share {
                row: feed.row,
                current: current * ratio.conj(),
                known: known.is_some(),
                keeps,
            });
        }
        let by_common_ways = match self.breaking.ways {
            Ways::Own => false,
            Ways::Common => true,
            Ways::OfTheNetwork => self.by_common_ways(seen, first.norm(), &shares),
        };
        let left = if by_common_ways {
            common.norm()
        } else {
            sum_of_what_is_left(first, &shares)
        };
        // Either sum can come to more than the current itself: magnitudes of
        // unlike angles add to more, and behind a line of much resistance
        // the other formula adds what it is to take away. `min` would hide a
        // NaN.
        let share = left / first.norm();
        Left {
            symmetrical: if share > 1.0 { 1.0 } else { share },
            dc: self.dc(seen),
        }
    }

    /// What is left of what `feed` has of that fault. Of a source elsewhere
    /// than at the fault the d.c. component is known only if the
    /// [flows](crate::short_circuit::ShortCircuitOptions::flows) are asked
    /// for.
    pub(crate) fn left_of(&self, feed: &Feed, seen: Seen<'_>) -> Left {
        let c = self.network.problem.voltage_factor[seen.row];
        let share = self.transfer(feed, seen) / (seen.z * feed.z);
        Left {
            symmetrical: self.keeps(feed, share * c),
            dc: self.decay.of_a_source(seen, feed.row, feed.z, share),
        }
    }

    /// What a unit of the current of the fault takes from the voltage at
    /// `feed`.
    fn transfer(&self, feed: &Feed, seen: Seen<'_>) -> Complex64 {
        let observed = &self.network.problem.observed;
        let position = observed.binary_search(&feed.row);
        seen.transfer[position.expect("the rows of the sources are observed")]
    }

    /// Whether several of the sources have a way in common to the fault that
    /// sees `seen` and draws `all` per unit, by the rule of
    /// [`Ways::OfTheNetwork`].
    fn by_common_ways(&self, seen: Seen<'_>, all: f64, shares: &[Share]) -> bool {
        let (matters, long) = (NEGLIGIBLE * all, NEGLIGIBLE * seen.z.norm());
        let mut here = seen.row;
        // what lies between the fault and `here`, where all go through
        let mut between = self.network.problem.fault_impedance[here].norm();
        loop {
            // the sources in each part of the network without `here`: all
            // together, and the largest
            let mut parts: BTreeMap<usize, (f64, f64)> = BTreeMap::new();
            for share in shares {
                if let Side::Part(number) = self.joints.side(here, share.row) {
                    let (sum, largest) = parts.entry(number).or_default();
                    let magnitude = share.current.norm();
                    *sum += magnitude;
                    *largest = largest.max(magnitude);
                }
            }
            let everything: f64 = shares.iter().map(|share| share.current.norm()).sum();
            let largest = shares.iter().map(|share| share.current.norm());
            if everything - largest.fold(0.0, f64::max) <= matters {
                return false; // there is but one
            }
            if between > long {
                return true;
            }
            let with_several = |(_, (sum, largest)): &(usize, (f64, f64))| sum - largest > matters;
            let Some((number, (sum, _))) = parts.into_iter().find(with_several) else {
                return false;
            };
            // they are in one part of it. If the others are nothing beside
            // them and one row is the way there, it may be next to this one.
            let mut beside = self.joints.neighbours[here].iter().copied();
            let mut ways = beside
                .by_ref()
                .filter(|&(there, _)| self.joints.side(here, there) == Side::Part(number));
            let Some((next, way)) = ways.next() else {
                return true;
            };
            let mut admittance = self.network.branches[way].series_admittance();
            for (there, way) in ways {
                if there != next {
                    return true;
                }
                admittance += self.network.branches[way].series_admittance();
            }
            if everything - sum > matters {
                return true;
            }
            between += admittance.inv().norm();
            here = next;
        }
    }

    /// The d.c. component that is left of a fault, as a share of its first
    /// peak. NaN where it is not defined.
    fn dc(&self, seen: Seen<'_>) -> f64 {
        match self.network.places.method_c {
            Some(place) if self.decay.is_defined(seen.row) => {
                let ratio = self.network.problem.other_frequencies[place].ratio.re;
                (-self.angle * r_over_x(seen.at[place].impedance) * ratio).exp()
            }
            Some(_) => f64::NAN,
            None => self.decay.of_the_fault(seen),
        }
    }
}

/// What is left of a fault that drew `first` in the beginning if each of its
/// sources reaches it by a way of its own: the sum of the magnitudes.
///
/// Where the ratio between a source and the fault is one of several, as
/// behind unlike transformers in parallel, its share at the fault is known up
/// to those few per cent. All shares together are the current of the fault,
/// which corrects them.
fn sum_of_what_is_left(first: Complex64, shares: &[Share]) -> f64 {
    let sum = |known: bool| -> Complex64 {
        let of_these = shares.iter().filter(|share| share.known == known);
        of_these.map(|share| share.current).sum()
    };
    let unknown = sum(false);
    let correction = if unknown == Complex64::ZERO {
        1.0
    } else {
        ((first - sum(true)) / unknown).norm()
    };
    let left = shares.iter().map(|share| {
        let magnitude = share.keeps * share.current.norm();
        if share.known {
            magnitude
        } else {
            magnitude * correction
        }
    });
    left.sum()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_factors_are_the_standards_and_linear_between_its_delays() {
        // mu for 5 times the rated current, q for 1 MW per pair of poles
        for (delay, by_mu, by_q) in [
            (0.02, 0.84 + 0.26 * (-1.3_f64).exp(), 1.0),
            (0.05, 0.71 + 0.51 * (-1.5_f64).exp(), 0.79),
            (0.10, 0.62 + 0.72 * (-1.6_f64).exp(), 0.57),
            (0.25, 0.56 + 0.94 * (-1.9_f64).exp(), 0.26),
        ] {
            assert!((mu(5.0, delay) - by_mu).abs() < 1e-15, "{delay}");
            assert!((q(1.0, delay) - by_q).abs() < 1e-15, "{delay}");
        }
        assert_eq!(mu(5.0, 3.0), mu(5.0, 0.25));
        let half = (mu(5.0, 0.10) + mu(5.0, 0.25)) / 2.0;
        assert!((mu(5.0, 0.175) - half).abs() < 1e-15);
        // nothing decays before the first curve begins
        assert_eq!((mu(9.0, 0.019), q(0.01, 0.0)), (1.0, 1.0));
        // which a delay in single precision is not
        let rounded = f64::from(0.02_f32);
        assert!(rounded < 0.02 && (mu(5.0, rounded) - mu(5.0, 0.02)).abs() < 1e-7);
        // neither grows, and what a small motor feeds in ends at nothing
        assert_eq!(
            (mu(1.0, 0.25), q(40.0, 0.02), q(0.05, 0.25)),
            (1.0, 1.0, 0.0)
        );
    }

    #[test]
    fn a_machine_far_from_the_fault_keeps_its_current() {
        let synchronous = Machine {
            rated: 0.5,
            mw_per_pole_pair: None,
        };
        let asynchronous = Machine {
            mw_per_pole_pair: Some(1.0),
            ..synchronous
        };
        assert_eq!(synchronous.keeps(1.0, 0.1), 1.0);
        assert_eq!(asynchronous.keeps(1.0, 0.1), 1.0);
        assert_eq!(synchronous.keeps(2.5, 0.1), mu(5.0, 0.1));
        assert_eq!(asynchronous.keeps(2.5, 0.1), mu(5.0, 0.1) * 0.57);
    }

    #[test]
    fn the_equivalent_frequency_falls_with_the_time() {
        let at = |t: f64, f: f64| dc_frequency_ratio(f * t);
        assert_eq!((at(0.019, 50.0), at(0.02, 50.0)), (0.27, 0.15));
        assert_eq!((at(0.049, 50.0), at(0.05, 50.0)), (0.15, 0.092));
        assert_eq!((at(0.099, 50.0), at(0.10, 50.0)), (0.092, 0.055));
        assert_eq!((at(0.25, 50.0), at(3.0, 50.0)), (0.055, 0.055));
        // an edge that rounding has moved: both are below it
        assert_eq!(at(0.3 - 0.2, 50.0), 0.055);
        assert_eq!(at(f64::from(0.02_f32), 50.0), 0.15);
    }
}

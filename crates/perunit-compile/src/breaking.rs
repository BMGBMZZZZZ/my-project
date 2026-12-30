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
//! The text of the standard was not at hand. `docs/reports/M2S.md`
//! ("Breaking current") says where the numbers here come from and what they
//! were checked against.

use std::f64::consts::TAU;

use perunit_numeric::{Complex64, r_over_x};

use crate::short_circuit::{Feed, ShortCircuit};
use crate::topology::sources_behind;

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

/// How the sources reach a fault, which decides how what is left of their
/// currents adds up there.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Ways {
    /// As the network has it: [`Common`](Ways::Common) if some part of the
    /// network without the faulted bus holds more than one source, or if
    /// several feed a fault that has an impedance itself, and
    /// [`Own`](Ways::Own) otherwise.
    OfTheNetwork,
    /// Each by a way of its own. The current of every source at the fault
    /// decays for itself, `Ib = sum mu q I"k` of the magnitudes, and so does
    /// its d.c. component, by `R/X` of its own way.
    Own,
    /// By common ones. When a machine there has less to give, the others
    /// give more: the standard's formula for meshed networks takes
    /// `dU" / (c Un / sqrt(3)) (1 - mu q) I"k` of every machine from the
    /// initial current, with the voltage `dU"` across its reactance. The
    /// d.c. component goes by method C.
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

/// What the curves say for `delay_s`, linear between two of them.
fn between(delay_s: f64, curve: impl Fn(usize) -> f64) -> f64 {
    match DELAYS.iter().position(|&delay| delay_s < delay) {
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
    // 0.1 s at 50 Hz is an edge, whatever rounding makes of the product
    match periods * (1.0 + 1e-9) {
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
    /// For every row its voltage without load, as a multiple of that of one
    /// row of its part of the network.
    without_load: Vec<Complex64>,
    /// For every row the most sources that a part of the network without it
    /// holds.
    behind: Vec<usize>,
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

impl<'a> Opening<'a> {
    /// For the faults of `network`, or `None` if it was not compiled for
    /// their breaking currents.
    pub(crate) fn of(network: &'a ShortCircuit, f_hz: f64) -> Option<Self> {
        let breaking = network.options.currents.breaking?;
        let mut at_row = vec![0; network.problem.n_bus()];
        for feed in &network.feeds {
            at_row[feed.row] += 1;
        }
        let ends = network.branches.iter().map(|b| (b.from, b.to));
        Some(Self {
            network,
            breaking,
            angle: TAU * f_hz * breaking.delay_s,
            without_load: network.without_load().1,
            behind: sources_behind(&at_row, ends),
        })
    }

    /// The share of its current that `feed` has left which fed in `current`
    /// per unit in the beginning.
    pub(crate) fn keeps(&self, feed: &Feed, current: Complex64) -> f64 {
        let machine = feed.machine.as_ref();
        machine.map_or(1.0, |m| m.keeps(current.norm(), self.breaking.delay_s))
    }

    /// What is left of a three-phase fault at `row` that drew `first` per
    /// unit from the equivalent voltage source, from the column of the
    /// impedance matrix at the observed rows and the ratios `R/X` at the
    /// equivalent frequencies.
    pub(crate) fn left(
        &self,
        row: usize,
        first: Complex64,
        transfer: &[Complex64],
        ratios: &[f64],
    ) -> Left {
        let problem = &self.network.problem;
        let c = problem.voltage_factor[row];
        let mut feeding = 0;
        let (mut own, mut own_dc, mut common) = (0.0, 0.0, first);
        for feed in &self.network.feeds {
            let at = problem.observed.binary_search(&feed.row);
            let at = at.expect("the rows of the sources are observed");
            // what it feeds into the network; nothing where no way leads to the fault
            let current = transfer[at] * first / feed.z;
            if current == Complex64::ZERO {
                continue;
            }
            feeding += 1;
            let keeps = self.keeps(feed, current);
            let drop = Complex64::new(0.0, feed.z.im) * current / c;
            common -= drop * (1.0 - keeps) * current;
            // what of it is the fault's, on the voltage level there; NaN if
            // that depends on the way, as with unlike transformers in parallel
            let ratio = self.without_load[feed.row] / self.without_load[row];
            let share = current * ratio.conj();
            own += keeps * share.norm();
            own_dc += share.norm() * (-self.angle * r_over_x(share.inv())).exp();
        }
        let by_common_ways = match self.breaking.ways {
            Ways::Own => false,
            Ways::Common => true,
            Ways::OfTheNetwork => {
                let through_impedance = problem.fault_impedance[row] != Complex64::ZERO;
                self.behind[row] > 1 || through_impedance && feeding > 1
            }
        };
        // Where nothing says what the current of a source is at the fault, or
        // what the impedance between them, the other way does without.
        let share_of = |own: f64, common: f64| {
            let share = if by_common_ways || own.is_nan() {
                common
            } else {
                own / first.norm()
            };
            // The magnitudes of the shares can add to more than the current
            // itself, which nothing makes grow. `min` would hide a NaN.
            if share > 1.0 { 1.0 } else { share }
        };
        let method_c = ratios
            .last()
            .map_or(f64::NAN, |ratio| (-self.angle * ratio).exp());
        Left {
            symmetrical: share_of(own, common.norm() / first.norm()),
            dc: share_of(own_dc, method_c),
        }
    }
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
        // whole periods at 60 Hz, which no binary fraction hits
        assert_eq!((at(1.0 / 60.0, 60.0), at(5.0 / 60.0, 60.0)), (0.15, 0.055));
    }
}

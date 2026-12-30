//! What a single source has of a fault, and what becomes of it: its peak, its
//! heat, and what is left of it when a circuit breaker opens.
//!
//! The current of one source has a d.c. component of its own. That of a
//! generator with a way of its own to the fault lasts longer than that of the
//! whole fault; and where other sources feed in on the way, they hold the
//! voltages at another angle than reactances alone would, and the component
//! can be gone at once or even grow at first. The factors of the whole fault
//! can miss those of one source by half.

use std::f64::consts::PI;

use perunit_numeric::{AtOtherFrequency, Complex64, FaultCurrent, UnbalancedFault, r_over_x};

use crate::breaking::{Left, Opening};
use crate::decay::{Decay, HALF_A_PERIOD};
use crate::short_circuit::{Currents, Factors, Feed, ShortCircuit, kappa, thermal_m};

/// What a three-phase fault sees of a network.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Seen<'a> {
    pub(crate) row: usize,
    /// The impedance that the driving voltage sees.
    pub(crate) z: Complex64,
    /// What a unit of its current takes from the voltages at the observed
    /// rows.
    pub(crate) transfer: &'a [Complex64],
    /// Both at the other frequencies of the problem.
    pub(crate) at: &'a [AtOtherFrequency],
}

impl<'a> From<&'a FaultCurrent> for Seen<'a> {
    fn from(fault: &'a FaultCurrent) -> Self {
        Self {
            row: fault.row,
            z: fault.impedance,
            transfer: &fault.transfer,
            at: &fault.at_other_frequencies,
        }
    }
}

/// The three-phase fault at the same row, whose factors an unbalanced one has.
impl<'a> From<&'a UnbalancedFault> for Seen<'a> {
    fn from(fault: &'a UnbalancedFault) -> Self {
        Self {
            row: fault.row,
            z: fault.z[0],
            transfer: &fault.transfer[1],
            at: &fault.at_other_frequencies,
        }
    }
}

/// What becomes of the current of one source during a fault.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Course {
    factors: Factors,
    /// What is left when the breaker opens, if that is asked for.
    left: Option<Left>,
}

impl Course {
    /// The values of [`Currents::columns`] for a source. `with(x)` is its
    /// current in kA if the part that has a d.c. component counts `x` times;
    /// `decaying` is that part alone. What current sources add to it has none.
    pub(crate) fn values(
        &self,
        currents: &Currents,
        with: impl Fn(f64) -> f64,
        decaying: f64,
    ) -> Vec<f64> {
        let sqrt2 = 2.0_f64.sqrt();
        let mut values = Vec::new();
        if currents.peak {
            values.push(sqrt2 * with(self.factors.peak));
        }
        if let Some(m) = self.factors.m {
            values.push(with(1.0).hypot(m.sqrt() * decaying));
        }
        if let Some(Left { symmetrical, dc }) = self.left {
            values.extend([with(symmetrical), sqrt2 * dc * decaying]);
        }
        values
    }

    /// That of a converter, whose current has no d.c. component and does not
    /// decay.
    pub(crate) fn of_a_converter(currents: &Currents) -> Self {
        Self {
            factors: Factors {
                peak: 1.0,
                m: currents.thermal_s.map(|_| 0.0),
            },
            left: currents.breaking.map(|_| Left {
                symmetrical: 1.0,
                dc: 0.0,
            }),
        }
    }
}

/// The shares that the sources of a network have of one fault.
pub(crate) struct Shares<'a> {
    network: &'a ShortCircuit,
    seen: Seen<'a>,
    f_hz: f64,
    of_the_fault: Factors,
    /// The d.c. components after half a period, and the place of the
    /// frequency of the network among the others.
    half_a_period: Option<(Decay<'a>, usize)>,
    opening: Option<Opening<'a>>,
    /// The lowest `R/X` of an element. No d.c. component of a network of
    /// resistances and inductances decays more slowly than that of this
    /// element alone.
    lowest: f64,
}

impl<'a> Shares<'a> {
    /// Of a fault that is observed in every row.
    pub(crate) fn of(network: &'a ShortCircuit, seen: Seen<'a>, f_hz: f64) -> Self {
        let sources = network.feeds.iter().map(Feed::z_for_peak);
        let branches = network.branches.iter();
        let ratios = sources
            .chain(branches.map(|branch| branch.series_admittance().inv()))
            .chain([network.problem.fault_impedance[seen.row]])
            // NaN where there is none, or a negative one
            .map(r_over_x)
            .filter(|ratio| !ratio.is_nan());
        let of_the_peaks = |place| {
            let decay = Decay::of(
                &network.problem,
                HALF_A_PERIOD,
                place + 1,
                network.places.both,
            );
            (decay, place)
        };
        Self {
            network,
            seen,
            f_hz,
            of_the_fault: network.factors_at(seen, &network.options.currents, f_hz),
            half_a_period: network.places.half_a_period.map(of_the_peaks),
            opening: Opening::of(network, f_hz),
            lowest: ratios.fold(f64::INFINITY, f64::min),
        }
    }

    /// What becomes of the current that `feed` has of the fault. In an
    /// unbalanced fault (not `balanced`) the symmetrical current of a machine
    /// does not decay.
    pub(crate) fn course(&self, feed: &Feed, balanced: bool) -> Course {
        let left = self.opening.as_ref().map(|opening| {
            let left = opening.left_of(feed, self.seen);
            Left {
                symmetrical: if balanced { left.symmetrical } else { 1.0 },
                ..left
            }
        });
        Course {
            factors: self.factors(feed),
            left,
        }
    }

    /// The factors of the peak and of the thermal equivalent current of what
    /// `feed` has of the fault.
    ///
    /// The standard's factor, `1.02 + 0.98 exp(-3 R/X)`, is one of the d.c.
    /// component after half a period, `exp(-pi R/X)` of one resistance and
    /// one inductance. Here that component is solved for, and stands for the
    /// `R/X` that a source of its own would have. The angle by which it can
    /// have turned until then is left out, which makes the factor rather too
    /// high than too low.
    ///
    /// The heat goes by the same ratio, but the d.c. component is not taken
    /// to be gone before that of the element with the lowest one: what is
    /// left of it after the first half period is what decays slowly.
    ///
    /// Where a network is none of resistances and inductances, the factors
    /// are those of the whole fault.
    fn factors(&self, feed: &Feed) -> Factors {
        let Some((decay, place)) = &self.half_a_period else {
            return self.of_the_fault;
        };
        let own = feed.z_for_peak();
        let now = decay.share_of_a_source(self.seen, feed.row, own, *place);
        if now == Complex64::ZERO || !decay.is_defined(self.seen) {
            return self.of_the_fault;
        }
        let left = decay.of_a_source(self.seen, feed.row, own, now);
        // no less than what the solution is good for
        let ratio = -left.max(1e-7).ln() / PI;
        let duration = self.network.options.currents.thermal_s;
        Factors {
            peak: kappa(ratio),
            m: duration.map(|s| thermal_m(kappa(ratio.max(self.lowest)), self.f_hz, s)),
        }
    }
}

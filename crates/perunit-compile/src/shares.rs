//! What a single source has of a fault, and what becomes of it: its peak, its
//! heat, and what is left of it when a circuit breaker opens.
//!
//! The current of one source has a d.c. component of its own. That of a
//! generator with a way of its own to the fault lasts longer than that of the
//! whole fault; and where other sources feed in on the way, they hold the
//! voltages at another angle than reactances alone would, and the component
//! can be gone at once or even grow at first. The factors of the whole fault
//! can miss those of one source by half.

use perunit_numeric::{AtOtherFrequency, Complex64, FaultCurrent, UnbalancedFault, r_over_x};

use crate::breaking::{Left, Opening};
use crate::decay::{has_a_decay, share_of_a_source, with_a_way_of_its_own};
use crate::one_loop::OneLoop;
use crate::short_circuit::{Currents, Factors, Feed, ShortCircuit};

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
        let mut values = Vec::new();
        if currents.peak {
            values.push(self.factors.peak_of(&with));
        }
        if let Some(m) = self.factors.m {
            values.push(with(1.0).hypot(m.sqrt() * decaying));
        }
        if let Some(Left { symmetrical, dc }) = self.left {
            values.extend([with(symmetrical), 2.0_f64.sqrt() * dc * decaying]);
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
    of_the_fault: Factors,
    /// What finds the factors of single sources, and the place of the
    /// frequency of the network among the others: if they are asked for.
    one_loop: Option<(OneLoop, usize)>,
    /// Whether the fault sees a network of resistances and inductances, in
    /// which every d.c. component decays.
    decays: bool,
    opening: Option<Opening<'a>>,
}

impl<'a> Shares<'a> {
    /// Of a fault that is observed in every row.
    pub(crate) fn of(network: &'a ShortCircuit, seen: Seen<'a>, f_hz: f64) -> Self {
        let currents = &network.options.currents;
        let one_loop = network
            .places
            .one_loop
            .map(|place| (OneLoop::of(currents, f_hz), place));
        let decays = one_loop.as_ref().is_none_or(|(one_loop, place)| {
            let mut there = seen.at[place + 1..].iter().zip(one_loop.points());
            !r_over_x(seen.z).is_nan() && there.all(|(there, s)| has_a_decay(there.impedance, s))
        });
        Self {
            network,
            seen,
            of_the_fault: network.factors_at(seen, currents, f_hz),
            one_loop,
            decays,
            opening: Opening::of(network, f_hz),
        }
    }

    /// Whether some source that feeds the fault has no factors, because its
    /// d.c. component does not decay as in a network of resistances and
    /// inductances.
    pub(crate) fn lack_factors(&self) -> bool {
        let lacks = |feed: &Feed| {
            let current = self.share(feed, 0).unwrap_or_default();
            current != Complex64::ZERO && !self.decays_from(feed)
        };
        !self.decays && self.network.feeds.iter().any(lacks)
    }

    /// Whether the d.c. component of what `feed` has of the fault decays: in
    /// a network of resistances and inductances, and where nothing of the
    /// network is on its way.
    fn decays_from(&self, feed: &Feed) -> bool {
        let problem = &self.network.problem;
        self.decays || with_a_way_of_its_own(problem, self.seen, feed.row, feed.z_for_peak())
    }

    /// What `feed` has of the fault at the frequency of the network (`k` is
    /// zero) or at one of those for the factors of single sources, if they are
    /// asked for.
    fn share(&self, feed: &Feed, k: usize) -> Option<Complex64> {
        let (_, place) = self.one_loop.as_ref()?;
        let (problem, own) = (&self.network.problem, feed.z_for_peak());
        let share = share_of_a_source(problem, self.seen, feed.row, own, place + k);
        Some(share)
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
    /// `feed` has of the fault: the standard's for the loop of one resistance
    /// and one inductance whose current has the same peak, and for that whose
    /// d.c. component makes the same heat.
    ///
    /// Where a network is none of resistances and inductances there are none,
    /// but for a source that has a way of its own to the fault.
    fn factors(&self, feed: &Feed) -> Factors {
        let Some((one_loop, _)) = &self.one_loop else {
            return self.of_the_fault;
        };
        let share = |k: usize| self.share(feed, k).expect("they are asked for");
        let now = share(0);
        if now == Complex64::ZERO {
            return self.of_the_fault;
        }
        if !self.decays_from(feed) {
            return Factors {
                peak: f64::NAN,
                m: self.of_the_fault.m.map(|_| f64::NAN),
            };
        }
        // Without the conjugate frequencies nothing in the network turns the
        // phases, and what a source has there is the conjugate.
        let points = one_loop.points().count();
        one_loop.factors(now, |k| {
            let above = share(1 + k);
            let below = match self.network.places.both {
                true => share(1 + points + k),
                false => above.conj(),
            };
            [above, below]
        })
    }
}

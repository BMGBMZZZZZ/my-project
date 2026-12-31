//! What a single source has of a fault, and what becomes of it: its peak, its
//! heat, and what is left of it when a circuit breaker opens.
//!
//! The current of one source has a d.c. component of its own. That of a
//! generator with a way of its own to the fault lasts longer than that of the
//! whole fault; and where other sources feed in on the way, they hold the
//! voltages at another angle than reactances alone would, and the component
//! can be gone at once or even grow at first. The factors of the whole fault
//! can miss those of one source by half.

use perunit_numeric::{AtOtherFrequency, Complex64, FaultCurrent, UnbalancedFault};

use crate::breaking::{Left, Opening};
use crate::decay::{share_of_a_source, with_a_way_of_its_own};
use crate::loops::Loops;
use crate::one_loop::OneLoop;
use crate::short_circuit::{Currents, Factors, Feed, ShortCircuit, larger};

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
    /// current in kA if the part that has a d.c. component counts `x` times,
    /// the largest of the phases; what current sources add to it has none. For
    /// every phase that is not like another `phases` has all of the current and
    /// that part alone: the largest of either need not be in the same one.
    pub(crate) fn values(
        &self,
        currents: &Currents,
        with: impl Fn(f64) -> f64,
        phases: &[[f64; 2]],
    ) -> Vec<f64> {
        let largest = |value: &dyn Fn([f64; 2]) -> f64| {
            let values = phases.iter().map(|&phase| value(phase));
            values.fold(0.0, larger)
        };
        let mut values = Vec::new();
        if currents.peak {
            values.push(self.factors.peak_of(&with));
        }
        if let Some(m) = self.factors.m {
            values.push(largest(&|[whole, decaying]| {
                whole.hypot(m.sqrt() * decaying)
            }));
        }
        if let Some(Left { symmetrical, dc }) = self.left {
            let decaying = largest(&|[_, decaying]| decaying);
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
    /// Where the d.c. components may not decay, if the factors are asked for.
    loops: Option<&'a Loops>,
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
        let loops = network.growth.for_peak.as_ref();
        Self {
            network,
            seen,
            of_the_fault: network.factors_at(seen, currents, f_hz),
            loops: loops.filter(|_| one_loop.is_some()),
            one_loop,
            opening: Opening::of(network, f_hz),
        }
    }

    /// Whether some source that feeds the fault has no factors, because its
    /// d.c. component need not decay.
    pub(crate) fn lack_factors(&self) -> bool {
        let lacks = |feed: &Feed| {
            let current = self.share(feed, 0).unwrap_or_default();
            current != Complex64::ZERO && !self.decays_from(feed)
        };
        self.network.feeds.iter().any(lacks)
    }

    /// Whether the d.c. component of what `feed` has of the fault decays.
    fn decays_from(&self, feed: &Feed) -> bool {
        let decays = |loops: &Loops| loops.decay_of_a_source(self.seen.row, feed.row);
        self.loops.is_none_or(decays)
            || with_a_way_of_its_own(&self.network.problem, self.seen, feed.row)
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
    /// Where a d.c. component can grow there are none, but for a source that has
    /// a way of its own to the fault.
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

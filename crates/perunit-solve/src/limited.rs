//! Faults in a network whose sources can carry a limited current only.
//!
//! What is linear is solved as such: by superposition the network is its
//! three sequence impedance matrices, and a converter below its limit is a
//! voltage behind an impedance like any machine. What the limits change is
//! a current at the rows of the converters, on top of the linear solution.
//! That leaves a small dense system: the voltages at the converters of the
//! faulted part of the network, as they result from the currents that
//! follow from them. A Newton iteration solves it; the laws of the sources
//! have kinks (the limit is reached, a voltage threshold is passed), for
//! which the slope on either side is taken, with a line search.
//!
//! **What is certain about the solution.** The system can have one solution,
//! several or none, and the search below says which of the three only in one
//! case.
//!
//! - Sources that hold a voltage behind an impedance and let no
//!   negative-sequence current flow: a limited current is the one nearest to
//!   the current asked for among those the limit allows. There is one state,
//!   and only one, if what the held voltages drive their currents through,
//!   the network and their own impedances in series, has a positive definite
//!   Hermitian part once the sources are turned by the angles of their
//!   impedances: for a source with a reactance `x` on its own, if the
//!   network it sees has a reactance above `-x`. This is checked before
//!   every fault (`Reduced::has_one_state`). A capacitive island can fail
//!   it, and have more states.
//! - A source that follows the voltage with its angle referred to the
//!   voltage before the fault feeds in a bounded current that changes
//!   continuously with the voltage: there is a state, and on weak lines
//!   there can be several.
//! - One whose angle is that of the voltage during the fault need not have
//!   any: near a fault the network cannot take a current of the wanted angle
//!   at any voltage, which is how such a converter loses synchronism. It can
//!   have several as well.
//!
//! If in the linear network no source that holds a voltage is at its limit
//! and every one that follows it feeds in what it did before the fault, that
//! state is taken, whatever others there are: nothing drives the network to
//! them. In all other cases in which it is not certain that there is one
//! state only the search begins at several places (`Reduced::search`). Of the
//! states found the one is taken whose voltages at the sources are nearest to
//! those before the fault, by their magnitudes; the others are named
//! ([`LimitedFault::others`]). In which of them a network ends is a matter of
//! the dynamics of its controls, which are not modelled here. A fault for
//! which no state was found is reported as such
//! ([`LimitedFault::converged`]), never by its last iterate.

use perunit_numeric::{
    AngleReference, Complex64, CscMatrix, FaultKind, LimitedFault, LimitedFaultProblem,
    LimitedSource, SequenceMatrix, SourceLaw, SourceState,
};

use crate::fault::{FaultError, inverse_sum};
use crate::linear::SparseLu;
use crate::passive::{Factorized, Sequence, parts};
use crate::slope::{Phasor, Real};

/// When a fault counts as solved.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LimitedOptions {
    /// The largest mismatch of a voltage at a source that is accepted, per
    /// unit.
    pub tolerance: f64,
    /// The largest number of Newton iterations in one attempt.
    pub max_iterations: usize,
}

impl Default for LimitedOptions {
    fn default() -> Self {
        Self {
            tolerance: 1e-10,
            max_iterations: 50,
        }
    }
}

/// The faults of one [`LimitedFaultProblem`]: the matrices are factorized
/// once, and the columns of the sources kept.
#[derive(Debug)]
pub struct LimitedFaultSolver<'a, L> {
    problem: &'a LimitedFaultProblem,
    positive: Factorized<L>,
    negative: Sequence<L>,
    zero: Sequence<L>,
    /// For every source the column of the positive-sequence impedance matrix.
    from_source: Vec<Vec<Complex64>>,
    /// The same of the negative sequence, for sources that feed into it.
    from_source_negative: Vec<Option<Vec<Complex64>>>,
    /// The part of the network every row is in.
    part: Vec<usize>,
}

/// A source with what its law needs of the state before the fault and of
/// the place of the fault.
#[derive(Debug, Clone, Copy)]
struct Placed<'a> {
    source: &'a LimitedSource,
    /// The voltage at its row before the fault.
    before: Complex64,
    /// The voltage held behind the impedance, for a source that does.
    held: Complex64,
    /// Direction of the voltage before the fault.
    direction: Complex64,
    /// The angle its positive sequence is turned by, against the fault.
    turn: Complex64,
    /// Whether it carries no negative-sequence current in this fault.
    balanced: bool,
    /// The largest current of a line: that of the source, but where the
    /// search tries what the network does without the limit.
    limit: f64,
    blocked: bool,
    /// Whether it has stopped for want of a state in which it runs.
    out_of_step: bool,
}

/// Currents of a source and how they change with its voltages: rows are
/// the real and imaginary parts of the positive- and the negative-sequence
/// current, columns those of the voltages.
struct Response<const N: usize> {
    i: [Complex64; 2],
    slope: [[f64; N]; 4],
    largest: f64,
    limited: bool,
}

const A: Complex64 = Complex64::new(-0.5, 0.866_025_403_784_438_6);

/// The active current of a source that keeps its active power is this power
/// over the voltage, which counts as this at least, per unit. Where a fault
/// leaves no voltage next to no power is next to no current by this, and not
/// all that the limit allows.
const LEAST_VOLTAGE: f64 = 0.01;

/// The admittances of a source in the linear network.
fn admittances(law: &SourceLaw) -> [Complex64; 2] {
    match *law {
        SourceLaw::VoltageBehindImpedance { y1, y2 } => [y1, y2],
        SourceLaw::VoltageSupport { y2, .. } => [Complex64::ZERO, y2],
    }
}

impl Placed<'_> {
    /// Whether it runs and holds a voltage behind an impedance.
    fn holds(&self) -> bool {
        !self.blocked && matches!(self.source.law, SourceLaw::VoltageBehindImpedance { .. })
    }

    /// Whether it runs and follows the angle of the voltage during the fault.
    fn follows_the_angle(&self) -> bool {
        let during = AngleReference::During;
        !self.blocked
            && matches!(self.source.law, SourceLaw::VoltageSupport { angle, .. } if angle == during)
    }

    /// The currents of the lines of a positive- and a negative-sequence one,
    /// but for the angle that all of them share: of one line where there is
    /// no negative sequence and all are alike.
    fn lines<const N: usize>(
        &self,
        i1: Phasor<N>,
        i2: Phasor<N>,
    ) -> impl Iterator<Item = Phasor<N>> + use<N> {
        let turns = [Complex64::ONE, A.conj(), A].map(|a| a * self.turn);
        let turns = turns.into_iter().take(if self.balanced { 1 } else { 3 });
        turns.map(move |turn| i1 * turn + i2 * turn.conj())
    }

    /// The largest line current.
    fn largest<const N: usize>(&self, i1: Phasor<N>, i2: Phasor<N>) -> Real<N> {
        let lines = self.lines(i1, i2).map(Phasor::norm);
        let more = |a: Real<N>, b: Real<N>| if b.x > a.x { b } else { a };
        lines.reduce(more).expect("there is a line")
    }

    /// How much positive-sequence current in the direction `along`, which
    /// has the magnitude one, fits beside the given ones before a line is
    /// at the limit.
    fn room<const N: usize>(&self, i1: Phasor<N>, i2: Phasor<N>, along: Phasor<N>) -> Real<N> {
        let none = Phasor::constant(Complex64::ZERO);
        let limit = Real::constant(self.limit * self.limit);
        // A line at the limit leaves nothing, and not the root of the
        // rounding of its current, which is eight digits larger.
        let nothing = 16.0 * f64::EPSILON * limit.x;
        self.lines(i1, i2)
            .zip(self.lines(along, none))
            .map(|(line, along)| {
                // |line + t along| = limit
                let inside = line.dot(along);
                let left = limit - line.norm_sqr();
                let left = if left.x > nothing {
                    left
                } else {
                    Real::constant(0.0)
                };
                (inside * inside + left).sqrt() - inside
            })
            .fold(Real::constant(f64::INFINITY), |least, room| {
                if room.x < least.x { room } else { least }
            })
    }

    /// The currents at given voltages.
    fn respond<const N: usize>(&self, v: [Complex64; 2]) -> Response<N> {
        if self.blocked {
            return Response {
                i: [Complex64::ZERO; 2],
                slope: [[0.0; N]; 4],
                largest: 0.0,
                limited: false,
            };
        }
        let limit = self.limit;
        let (v1, v2) = (Phasor::voltage(v[0], 0), Phasor::voltage(v[1], 1));
        let (i1, i2, limited) = match self.source.law {
            SourceLaw::VoltageBehindImpedance { y1, y2 } => {
                let i1 = (Phasor::constant(self.held) - v1) * y1;
                let i2 = v2 * -y2;
                self.within_the_limit(i1, i2)
            }
            SourceLaw::VoltageSupport {
                reactive_current,
                gain,
                support_below,
                active_power,
                angle,
                y2,
            } => {
                let size = v1.norm();
                let drop = Real::constant(support_below) - size;
                let mut reactive = Real::constant(reactive_current);
                if drop.x > 0.0 && gain > 0.0 {
                    reactive = reactive + drop * gain;
                }
                // also where the gain is infinite
                let asks_for_more = reactive.x.abs() >= limit;
                if asks_for_more {
                    reactive = Real::constant(limit.copysign(reactive.x));
                }
                let direction = if angle == AngleReference::During && size.x > 1e-9 {
                    v1 * size.recip()
                } else {
                    Phasor::constant(self.direction)
                };
                // a current that lags the voltage raises it
                let (mut i1, i2, held) =
                    self.within_the_limit(direction * -Complex64::I * reactive, v2 * -y2);
                let mut limited = asks_for_more || held;
                let asked = active_power.abs();
                if asked > 0.0 {
                    let along = direction * Complex64::from(1.0_f64.copysign(active_power));
                    let room = self.room(i1, i2, along);
                    let voltage = if size.x > LEAST_VOLTAGE {
                        size
                    } else {
                        Real::constant(LEAST_VOLTAGE)
                    };
                    let active = if asked < room.x * voltage.x {
                        voltage.recip() * asked
                    } else {
                        limited = true;
                        room
                    };
                    i1 = i1 + along * active;
                }
                (i1, i2, limited)
            }
        };
        let mut slope = [[0.0; N]; 4];
        for (row, part) in slope.iter_mut().zip([i1.re, i1.im, i2.re, i2.im]) {
            *row = part.d;
        }
        Response {
            i: [i1.value(), i2.value()],
            slope,
            largest: self.largest(i1, i2).x,
            limited,
        }
    }

    /// What currents are more than those of the linear network, at given
    /// voltages.
    fn on_top(&self, v: [Complex64; 2], i: [Complex64; 2]) -> [Complex64; 2] {
        let [y1, y2] = admittances(&self.source.law);
        let linear = match self.source.law {
            SourceLaw::VoltageBehindImpedance { .. } => y1 * (self.held - v[0]),
            SourceLaw::VoltageSupport { .. } => self.source.before,
        };
        [i[0] - linear, i[1] + y2 * v[1]]
    }

    /// The currents, both smaller by one factor if a line would carry more
    /// than the limit; and whether they are.
    fn within_the_limit<const N: usize>(
        &self,
        i1: Phasor<N>,
        i2: Phasor<N>,
    ) -> (Phasor<N>, Phasor<N>, bool) {
        let largest = self.largest(i1, i2);
        if largest.x <= self.limit {
            return (i1, i2, false);
        }
        let share = largest.recip() * self.limit;
        (i1 * share, i2 * share, true)
    }
}

/// How the voltages at the fault, as they would be without it, give the
/// currents into it: rows are the zero, the positive and the negative
/// sequence, columns the voltages of the positive and the negative one.
/// `z0`, `z1` and `z2` are the impedances of the networks at the fault, two
/// of them `None` where the sequence has no way back, and `zf` is that of the
/// fault in each faulted line. `None` where they cancel and nothing limits a
/// current.
fn into_fault(
    kind: FaultKind,
    z1: Complex64,
    z2: Option<Complex64>,
    z0: Option<Complex64>,
    zf: Complex64,
) -> Option<[[Complex64; 2]; 3]> {
    use FaultKind::{LineToEarth, LineToLine, LineToLineToEarth, ThreePhase};
    let none = Complex64::ZERO;
    let in_series = |other: Complex64| inverse_sum([z1, other, 2.0 * zf]);
    match (kind, z0, z2) {
        (ThreePhase, _, z2) => {
            let y1 = inverse_sum([z1, zf])?;
            // shorted as well, though nothing drives a current through it
            let y2 = z2.and_then(|z2| inverse_sum([z2, zf])).unwrap_or(none);
            Some([[none; 2], [y1, none], [none, y2]])
        }
        (LineToEarth, Some(z0), Some(z2)) => {
            let y = inverse_sum([z1, z2, z0, 3.0 * zf])?;
            Some([[y; 2]; 3])
        }
        (LineToLine, _, Some(z2)) | (LineToLineToEarth, None, Some(z2)) => {
            let y = in_series(z2)?;
            Some([[none; 2], [y, -y], [-y, y]])
        }
        (LineToLineToEarth, Some(z0), None) => {
            let y = in_series(z0)?;
            Some([[-y, none], [y, none], [none; 2]])
        }
        (LineToLineToEarth, Some(z0), Some(z2)) => {
            let [z0, z1, z2] = [z0 + zf, z1 + zf, z2 + zf];
            let y = inverse_sum([z1 * z2, z1 * z0, z2 * z0])?;
            Some([
                [-z2 * y, -z1 * y],
                [(z0 + z2) * y, -z0 * y],
                [-z0 * y, (z0 + z1) * y],
            ])
        }
        (LineToEarth | LineToLine | LineToLineToEarth, ..) => Some([[none; 2]; 3]),
    }
}

/// Solves `a x = b` for a dense matrix in rows, in place, and gives the
/// sign of its determinant; `None` if it is singular.
fn solve_dense(a: &mut [f64], b: &mut [f64]) -> Option<f64> {
    let n = b.len();
    let scale = a.iter().fold(0.0_f64, |m, v| m.max(v.abs()));
    if !scale.is_finite() {
        return None;
    }
    let mut sign = 1.0;
    for k in 0..n {
        let (pivot, size) = (k..n)
            .map(|row| (row, a[row * n + k].abs()))
            .fold((k, -1.0), |best, at| if at.1 > best.1 { at } else { best });
        if size.is_nan() || size <= scale * 1e-14 {
            return None;
        }
        if pivot != k {
            sign = -sign;
            for col in 0..n {
                a.swap(k * n + col, pivot * n + col);
            }
            b.swap(k, pivot);
        }
        let (above, below) = a.split_at_mut((k + 1) * n);
        let pivot_row = &above[k * n..];
        sign *= pivot_row[k].signum();
        for (offset, row) in below.chunks_exact_mut(n).enumerate() {
            let factor = row[k] / pivot_row[k];
            if factor != 0.0 {
                for col in k + 1..n {
                    row[col] -= factor * pivot_row[col];
                }
                b[k + 1 + offset] -= factor * b[k];
            }
        }
    }
    for k in (0..n).rev() {
        let sum: f64 = (k + 1..n).map(|col| a[k * n + col] * b[col]).sum();
        b[k] = (b[k] - sum) / a[k * n + k];
    }
    b.iter().all(|x| x.is_finite()).then_some(sign)
}

/// Solves `a x = b` for a dense matrix `n x n` with entries of the order of
/// one and any number of right-hand sides, all in rows and in place. `None`
/// if it is singular.
fn solve_for_many(a: &mut [Complex64], b: &mut [Complex64], n: usize) -> Option<()> {
    let sides = b.len() / n;
    for k in 0..n {
        let (pivot, size) = (k..n)
            .map(|row| (row, a[row * n + k].norm()))
            .fold((k, -1.0), |best, at| if at.1 > best.1 { at } else { best });
        if size.is_nan() || size < 1e-10 {
            return None;
        }
        if pivot != k {
            for col in 0..n {
                a.swap(k * n + col, pivot * n + col);
            }
            for side in 0..sides {
                b.swap(k * sides + side, pivot * sides + side);
            }
        }
        let (above, below) = a.split_at_mut((k + 1) * n);
        let (known, rest) = b.split_at_mut((k + 1) * sides);
        let (pivot_row, pivot_sides) = (&above[k * n..], &known[k * sides..]);
        let rows = below.chunks_exact_mut(n).zip(rest.chunks_exact_mut(sides));
        for (row, own) in rows {
            let factor = row[k] / pivot_row[k];
            if factor != Complex64::ZERO {
                for (value, above) in row[k + 1..].iter_mut().zip(&pivot_row[k + 1..]) {
                    *value -= factor * above;
                }
                for (value, above) in own.iter_mut().zip(pivot_sides) {
                    *value -= factor * above;
                }
            }
        }
    }
    for k in (0..n).rev() {
        let (above, below) = b.split_at_mut((k + 1) * sides);
        let own = &mut above[k * sides..];
        for (col, known) in (k + 1..n).zip(below.chunks_exact(sides)) {
            let factor = a[k * n + col];
            for (value, known) in own.iter_mut().zip(known) {
                *value -= factor * known;
            }
        }
        let pivot = a[k * n + k];
        for value in own {
            *value /= pivot;
        }
    }
    Some(())
}

/// The dense system of one fault.
#[derive(Clone)]
struct Reduced<'a> {
    sources: Vec<Placed<'a>>,
    /// Whether something else holds the voltage in this part of the network.
    held: bool,
    /// Whether the negative sequence at the sources is part of it.
    coupled: bool,
    /// The voltages at the sources with every source as in the linear
    /// network.
    linear: Vec<[Complex64; 2]>,
    /// What a current at a source, on top of that, does to the voltage at
    /// another, from which sequence to which: `transfer[to][from]` has the
    /// sources with the voltages in rows.
    transfer: [[Vec<Complex64>; 2]; 2],
}

/// The currents of the sources on top of the linear network, and their slopes.
type Extra = Vec<([Complex64; 2], [[f64; 4]; 4])>;

/// A state the network can be in during a fault: the voltages at the
/// sources, and the largest mismatch of one of them.
#[derive(Debug, Clone)]
struct State {
    v: Vec<[Complex64; 2]>,
    mismatch: f64,
}

impl State {
    fn is_near(&self, v: &[[Complex64; 2]]) -> bool {
        let both = self.v.iter().flatten().zip(v.iter().flatten());
        both.map(|(a, b)| (a - b).norm()).all(|apart| apart <= 1e-4)
    }
}

/// What the search for the states of a fault found.
struct Found {
    /// The one taken; without any where an attempt ended.
    state: State,
    converged: bool,
    /// The others that controls could hold as well.
    others: Vec<Another>,
}

/// A state, and which sources had stopped when it was found.
#[derive(Debug, Clone)]
struct Another {
    state: State,
    stopped: Vec<bool>,
}

/// The network from the rows of the sources without any of them.
struct Bare {
    /// The positive-sequence voltage at each, in magnitude.
    open: Vec<f64>,
    /// By how much a current at another one of at most one in the largest
    /// line changes it at most, with those that feed in columns.
    per_current: Vec<f64>,
}

/// How voltages settle, see [`Reduced::settle`].
#[derive(Debug, Clone, Copy)]
enum Settling {
    /// Half of the way at every step.
    Together,
    /// The angles all of the way, the magnitudes a twentieth of it. From
    /// magnitudes above those of all states it ends at the highest one, from
    /// magnitudes below at the lowest, where larger steps can pass them.
    AngleFirst,
}

/// The states of a fault found so far.
struct Search<'a> {
    reduced: &'a Reduced<'a>,
    options: &'a LimitedOptions,
    states: Vec<State>,
    /// The sign of the determinant of each, see [`Reduced::sign`].
    signs: Vec<f64>,
    /// Where the first attempt ended that found none.
    nowhere: Option<State>,
    iterations: usize,
}

impl Search<'_> {
    /// Newton iterations from `v`, to a state that is new.
    fn begin_at(&mut self, mut v: Vec<[Complex64; 2]>) {
        if !self.reduced.coupled {
            // the voltages of the negative sequence do not count
            for (v, linear) in v.iter_mut().zip(&self.reduced.linear) {
                v[1] = linear[1];
            }
        }
        let known = &self.states;
        let (state, converged) =
            (self.reduced).iterate(v, self.options, known, &mut self.iterations);
        if converged {
            self.signs.push(self.reduced.sign(&state));
            self.states.push(state);
        } else {
            self.nowhere.get_or_insert(state);
        }
    }

    /// The same from where the voltages settle.
    fn begin_settled(&mut self, mut v: Vec<[Complex64; 2]>, how: Settling) {
        self.reduced.settle(&mut v, how, &self.states);
        self.begin_at(v);
    }
}

impl Reduced<'_> {
    fn per_source(&self) -> usize {
        if self.coupled { 4 } else { 2 }
    }

    /// The currents on top of the linear network, for given voltages.
    fn on_top(&self, v: &[[Complex64; 2]]) -> Vec<[Complex64; 2]> {
        let both = self.sources.iter().zip(v);
        both.map(|(source, &v)| source.on_top(v, source.respond::<0>(v).i))
            .collect()
    }

    /// The same with their slopes.
    fn extra(&self, v: &[[Complex64; 2]]) -> Extra {
        self.sources
            .iter()
            .zip(v)
            .map(|(source, &v)| {
                let mut response = source.respond::<4>(v);
                for (k, y) in admittances(&source.source.law).into_iter().enumerate() {
                    // minus the slope of the linear part, which is -y
                    response.slope[2 * k][2 * k] += y.re;
                    response.slope[2 * k][2 * k + 1] -= y.im;
                    response.slope[2 * k + 1][2 * k] += y.im;
                    response.slope[2 * k + 1][2 * k + 1] += y.re;
                }
                (source.on_top(v, response.i), response.slope)
            })
            .collect()
    }

    /// The sequences whose voltages at the sources are part of the system.
    fn sequences(&self) -> std::ops::Range<usize> {
        0..self.per_source() / 2
    }

    /// Adds to voltages what currents at the sources do to them.
    fn add_effect(&self, i: &[[Complex64; 2]], v: &mut [[Complex64; 2]]) {
        // most sources that hold a voltage are below their limit
        let fed: Vec<usize> = (0..i.len())
            .filter(|&k| i[k] != [Complex64::ZERO; 2])
            .collect();
        for to in self.sequences() {
            for from in self.sequences() {
                let rows = self.transfer[to][from].chunks_exact(i.len().max(1));
                for (v, row) in v.iter_mut().zip(rows) {
                    let sum = fed.iter().map(|&k| row[k] * i[k][from]);
                    v[to] += sum.sum::<Complex64>();
                }
            }
        }
    }

    /// The voltages that currents on top of the linear network make.
    fn voltages(&self, extra: &[[Complex64; 2]]) -> Vec<[Complex64; 2]> {
        let mut voltages = self.linear.clone();
        self.add_effect(extra, &mut voltages);
        voltages
    }

    /// How far `v` is from the voltages that the currents following from
    /// it give.
    fn mismatch(&self, v: &[[Complex64; 2]], extra: &Extra) -> Vec<[Complex64; 2]> {
        let extra: Vec<_> = extra.iter().map(|(extra, _)| *extra).collect();
        let made = self.voltages(&extra);
        v.iter()
            .zip(made)
            .map(|(v, made)| {
                let negative = if self.coupled {
                    v[1] - made[1]
                } else {
                    Complex64::ZERO
                };
                [v[0] - made[0], negative]
            })
            .collect()
    }

    /// The sources whose current depends on the voltage in another way than
    /// in the linear network.
    fn active(extra: &Extra) -> Vec<usize> {
        let depends = |k: &usize| extra[*k].1.iter().flatten().any(|slope| *slope != 0.0);
        (0..extra.len()).filter(depends).collect()
    }

    /// The Jacobian of the mismatch, one minus the transfer times the slopes,
    /// in rows: that part of it which belongs to the voltages at the active
    /// sources. In the columns of the others it is the identity.
    fn jacobian(&self, extra: &Extra, active: &[usize]) -> Vec<f64> {
        let m = self.sources.len();
        let k = self.per_source();
        let n = k * active.len();
        let mut matrix = vec![0.0; n * n];
        for (row, &to) in active.iter().enumerate() {
            for (col, &from) in active.iter().enumerate() {
                let slope = &extra[from].1;
                for a in 0..k {
                    let (part, sequence) = (a % 2, a / 2);
                    for b in 0..k {
                        let mut value = 0.0;
                        for other in 0..k / 2 {
                            let z = self.transfer[sequence][other][to * m + from];
                            let (re, im) = (slope[2 * other][b], slope[2 * other + 1][b]);
                            value += if part == 0 {
                                z.re * re - z.im * im
                            } else {
                                z.im * re + z.re * im
                            };
                        }
                        matrix[(row * k + a) * n + col * k + b] = -value;
                    }
                }
            }
        }
        for d in 0..n {
            matrix[d * n + d] += 1.0;
        }
        matrix
    }

    /// How a Newton iteration changes the voltages; `None` if the Jacobian is
    /// singular.
    fn step(&self, extra: &Extra, mismatch: &[[Complex64; 2]]) -> Option<Vec<[Complex64; 2]>> {
        let k = self.per_source();
        let active = Self::active(extra);
        let parts = |z: &[Complex64; 2]| [-z[0].re, -z[0].im, -z[1].re, -z[1].im];
        let mut changes: Vec<f64> = (active.iter())
            .flat_map(|&s| parts(&mismatch[s]).into_iter().take(k))
            .collect();
        solve_dense(&mut self.jacobian(extra, &active), &mut changes)?;
        // the rest follows from what the currents of these change by
        let mut currents = vec![[Complex64::ZERO; 2]; self.sources.len()];
        for (&s, changes) in active.iter().zip(changes.chunks_exact(k)) {
            let of = |row: usize| -> f64 {
                let slopes = extra[s].1[row].iter();
                slopes
                    .zip(changes)
                    .map(|(slope, change)| slope * change)
                    .sum()
            };
            currents[s] = [0, 2].map(|row| Complex64::new(of(row), of(row + 1)));
        }
        let mut step: Vec<_> = mismatch.iter().map(|z| z.map(|z| -z)).collect();
        self.add_effect(&currents, &mut step);
        Some(step)
    }

    /// One Newton iteration after the other, from `v`: where they end, and
    /// whether that is a state other than the known ones.
    fn iterate(
        &self,
        mut v: Vec<[Complex64; 2]>,
        options: &LimitedOptions,
        known: &[State],
        spent: &mut usize,
    ) -> (State, bool) {
        let square = |mismatch: &[[Complex64; 2]]| -> f64 {
            mismatch.iter().flatten().map(|z| z.norm_sqr()).sum()
        };
        let mut extra = self.extra(&v);
        let mut mismatch = self.mismatch(&v, &extra);
        for iteration in 0.. {
            let worst = largest(mismatch.iter().flatten().map(|z| z.norm()));
            let seen = known.iter().any(|state| state.is_near(&v));
            let converged = !seen && worst <= options.tolerance;
            let ended = |v| (State { v, mismatch: worst }, converged);
            if seen || converged || iteration == options.max_iterations || !worst.is_finite() {
                return ended(v);
            }
            let Some(step) = self.step(&extra, &mismatch) else {
                return ended(v);
            };
            let before = square(&mismatch);
            let mut length = 1.0;
            let accepted = loop {
                let trial: Vec<[Complex64; 2]> = (v.iter().zip(&step))
                    .map(|(v, step)| [v[0] + step[0] * length, v[1] + step[1] * length])
                    .collect();
                let next = self.extra(&trial);
                let next_mismatch = self.mismatch(&trial, &next);
                let after = square(&next_mismatch);
                if after.is_finite() && after <= before * (1.0 - 1e-4 * length) {
                    break Some((trial, next, next_mismatch));
                }
                length *= 0.5;
                if length < 1e-4 {
                    break None;
                }
            };
            let Some(accepted) = accepted else {
                return ended(v);
            };
            (v, extra, mismatch) = accepted;
            *spent += 1;
        }
        unreachable!("the iterations end inside the loop")
    }

    /// Moves the voltages a share of the way to what the currents give, many
    /// times over, as controls would settle, but not further than to a known
    /// state.
    fn settle(&self, v: &mut [[Complex64; 2]], how: Settling, known: &[State]) {
        let steps = match how {
            Settling::Together => 60,
            Settling::AngleFirst => 400,
        };
        for _ in 0..steps {
            let made = self.voltages(&self.on_top(v));
            let moved = v.iter_mut().flatten().zip(made.into_iter().flatten());
            let step = largest(moved.map(|(v, made)| {
                let size = made.norm();
                let next = match how {
                    Settling::AngleFirst if size > 0.0 => {
                        made / size * (0.95 * v.norm() + 0.05 * size)
                    }
                    _ => 0.5 * (*v + made),
                };
                let step = (next - *v).norm();
                *v = next;
                step
            }));
            if !step.is_finite() || step < 1e-5 || known.iter().any(|state| state.is_near(v)) {
                return;
            }
        }
    }

    /// Whether the linear network is a state: every source gives the current
    /// it has there. Nothing drives the network to another one then.
    fn stays_linear(&self) -> bool {
        let on_top = self.on_top(&self.linear);
        largest(on_top.iter().flatten().map(|i| i.norm())) < 1e-12
    }

    /// Whether it is certain that there is one state only.
    fn has_one_state(&self) -> bool {
        if self.coupled {
            return false;
        }
        // the admittances of the sources that hold a voltage
        let mut holding = Vec::new();
        for (k, source) in self.sources.iter().enumerate() {
            match source.source.law {
                SourceLaw::VoltageBehindImpedance { y1, .. } => holding.push((k, y1)),
                SourceLaw::VoltageSupport { .. } if source.blocked => {}
                SourceLaw::VoltageSupport { .. } => return false,
            }
        }
        let m = self.sources.len();
        // What the held voltages see: the inverse of the impedance of the
        // network with those of the sources in series. Turned by the angles
        // of the latter it has to be positive definite.
        let n = holding.len();
        let seen = |a: usize, b: usize| {
            let ((ka, ya), (kb, yb)) = (holding[a], holding[b]);
            let own = if a == b { ya } else { Complex64::ZERO };
            let through = own - ya * self.transfer[0][0][ka * m + kb] * yb;
            ya.conj() / ya.norm() * through / (ya.norm() * yb.norm()).sqrt()
        };
        let mut lower = vec![Complex64::ZERO; n * n];
        for a in 0..n {
            for b in 0..=a {
                let mut value = 0.5 * (seen(a, b) + seen(b, a).conj());
                for k in 0..b {
                    value -= lower[a * n + k] * lower[b * n + k].conj();
                }
                if a > b {
                    lower[a * n + b] = value / lower[b * n + b];
                } else if value.re > 1e-9 {
                    lower[a * n + a] = value.re.sqrt().into();
                } else {
                    return false;
                }
            }
        }
        true
    }

    /// The network from the rows of the sources without any of them; `None`
    /// if nothing else holds its voltages.
    fn bare(&self) -> Option<Bare> {
        // voltages = linear + transfer (i - i0 + y v), for i0 the currents of
        // the linear network at no voltage
        let m = self.sources.len();
        let n = self.per_source() / 2 * m;
        let sides = 1 + n;
        let mut a = Vec::with_capacity(n * n);
        let mut b = Vec::with_capacity(n * sides);
        for to in self.sequences() {
            for k in 0..m {
                let mut open = self.linear[k][to];
                let from = b.len() + 1;
                b.push(Complex64::ZERO);
                for sequence in self.sequences() {
                    for (j, source) in self.sources.iter().enumerate() {
                        let w = self.transfer[to][sequence][k * m + j];
                        let own = f64::from(u8::from(to == sequence && k == j));
                        a.push(own - w * admittances(&source.source.law)[sequence]);
                        b.push(w);
                        if sequence == 0 {
                            open +=
                                w * source.on_top([Complex64::ZERO; 2], [Complex64::ZERO; 2])[0];
                        }
                    }
                }
                b[from - 1] = open;
            }
        }
        solve_for_many(&mut a, &mut b, n)?;
        let rows = b.chunks_exact(sides).take(m);
        Some(Bare {
            open: rows.clone().map(|row| row[0].norm()).collect(),
            per_current: rows
                .flat_map(|row| {
                    // the squares of the two sequences add up to at most that
                    // of the largest line
                    let of = |j: usize| row[1 + j..].iter().step_by(m).map(|z| z.norm_sqr());
                    (0..m).map(move |j| of(j).sum::<f64>().sqrt())
                })
                .collect(),
        })
    }

    /// Which sources have stopped.
    fn stopped(&self) -> Vec<bool> {
        self.sources.iter().map(|source| source.blocked).collect()
    }

    /// Whether nothing feeds this part of the network any more.
    fn is_dead(&self) -> bool {
        let feeds = |placed: &Placed| !placed.blocked && placed.source.limit > 0.0;
        !self.held && !self.sources.iter().any(feeds)
    }

    /// The sources that run and have too little voltage for it in a state.
    fn too_low(&self, state: &State) -> Vec<usize> {
        let both = self.sources.iter().zip(&state.v).enumerate();
        both.filter(|(_, (placed, v))| !placed.blocked && v[0].norm() < placed.source.blocks_below)
            .map(|(k, _)| k)
            .collect()
    }

    /// The solution, with the sources stopped whose voltage is too low: all
    /// of those that are at the same instant, and again. One that has stopped
    /// stays so, hence this ends. `together` is told which stop with others.
    /// Beside the solution are the other states of every step on the way.
    fn solve_and_stop(
        &mut self,
        options: &LimitedOptions,
        iterations: &mut usize,
        mut together: impl FnMut(&Self, &[usize]),
    ) -> Found {
        let mut others = Vec::new();
        loop {
            let mut found = self.solve(options, iterations);
            others.append(&mut found.others);
            let low = if found.converged {
                self.too_low(&found.state)
            } else {
                self.certain_to_stop()
            };
            let certain = !found.converged && !low.is_empty();
            let without_a_state = !found.converged && !certain;
            let low = if without_a_state {
                self.out_of_step(options, iterations)
            } else {
                low
            };
            if low.is_empty() {
                return Found { others, ..found };
            }
            if !certain && low.len() > 1 {
                together(self, &low);
            }
            for k in low {
                self.sources[k].blocked = true;
                self.sources[k].out_of_step = without_a_state;
            }
        }
    }

    /// Where no state was found, the sources that follow the angle of the
    /// voltage during the fault and have too little of it without any of
    /// them. The network does not take the current of one at any angle; it
    /// slips through all of them, at some with less voltage than without it,
    /// and stops. What it leaves is a state, and the only one. (That there is
    /// no angle is what the search says, which can miss one.)
    fn out_of_step(&mut self, options: &LimitedOptions, iterations: &mut usize) -> Vec<usize> {
        let m = self.sources.len();
        let mut slipping: Vec<usize> = (0..m)
            .filter(|&k| {
                let source = &self.sources[k];
                source.follows_the_angle() && source.source.blocks_below > 0.0
            })
            .collect();
        if slipping.is_empty() {
            return slipping;
        }
        for &k in &slipping {
            self.sources[k].blocked = true;
        }
        let without = self.solve(options, iterations);
        for &k in &slipping {
            self.sources[k].blocked = false;
        }
        slipping.retain(|&k| {
            let voltage = without.state.v[k][0].norm();
            without.converged && voltage < self.sources[k].source.blocks_below
        });
        slipping
    }

    /// The sources whose voltage would be too low whatever currents all that
    /// run feed in, within their limits. Whether there is a state with them
    /// does not matter then.
    fn certain_to_stop(&self) -> Vec<usize> {
        let m = self.sources.len();
        let mut runs: Vec<bool> = self.sources.iter().map(|s| !s.blocked).collect();
        let mut out = Vec::new();
        if !(0..m).any(|k| runs[k] && self.sources[k].source.blocks_below > 0.0) {
            return out;
        }
        let Some(bare) = self.bare() else {
            return out;
        };
        while let Some(k) = (0..m).filter(|&k| runs[k]).find(|&k| {
            let others = (0..m).filter(|&j| runs[j]);
            let added = others.map(|j| bare.per_current[k * m + j] * self.sources[j].limit);
            let highest = bare.open[k] + added.sum::<f64>();
            highest * (1.0 + 1e-6) < self.sources[k].source.blocks_below
        }) {
            runs[k] = false;
            out.push(k);
        }
        out
    }

    /// Whether a source that holds a voltage has one that none holds. In a
    /// network with capacitances and hardly any load there are states in
    /// which limited currents drive voltages of many times the nominal one:
    /// solutions of the equations and of nothing else. What a source that
    /// follows the voltage does to it is a consequence of its law, however
    /// high it is.
    fn is_absurd(&self, state: &State) -> bool {
        let mut both = self.sources.iter().zip(&state.v);
        both.any(|(source, v)| source.holds() && v.iter().any(|v| v.norm() > 1.5))
    }

    /// How far the magnitudes of the voltages are from those before the
    /// fault.
    fn away(&self, state: &State) -> f64 {
        let both = self.sources.iter().zip(&state.v);
        both.map(|(source, v)| (v[0].norm() - source.before.norm()).powi(2))
            .sum()
    }

    /// The sign of the determinant of the Jacobian in a state. Controls that
    /// let every current follow what the law asks for at the voltage of the
    /// moment could stay in the state only if it is positive, which says
    /// nothing about their oscillations: it changes where two states merge
    /// and vanish, so that every other one of the states on a line cannot be
    /// held.
    fn sign(&self, state: &State) -> f64 {
        let extra = self.extra(&state.v);
        let active = Self::active(&extra);
        let mut none = vec![0.0; self.per_source() * active.len()];
        solve_dense(&mut self.jacobian(&extra, &active), &mut none).unwrap_or(0.0)
    }

    /// Whether a state is missing for certain: there is none so far that is
    /// not absurd, or the signs add up to less than one. Over all states
    /// they make one, since the mismatch changes continuously with the
    /// voltages and is that of a linear network where they are so large that
    /// limited currents hardly count: that is the degree of such a map. A
    /// current with the angle of the voltage jumps where there is no
    /// voltage, and with one the sum can be less.
    fn lacks_a_state(&self, found: &Search<'_>) -> bool {
        found.states.iter().all(|state| self.is_absurd(state))
            || found.signs.iter().sum::<f64>() < 1.0
                && !self.sources.iter().any(Placed::follows_the_angle)
    }

    /// Looks for the states of the network during the fault.
    fn solve(&self, options: &LimitedOptions, iterations: &mut usize) -> Found {
        let mut search = Search {
            reduced: self,
            options,
            states: Vec::new(),
            signs: Vec::new(),
            nowhere: None,
            iterations: 0,
        };
        self.search(&mut search);
        if search.states.is_empty() {
            self.search_anywhere(&mut search);
        }
        *iterations += search.iterations;
        let Search {
            states,
            signs,
            nowhere,
            ..
        } = search;
        // an absurd one only if there is no other, and one that no control
        // could stay in only if there is none that it could
        let mut ranked: Vec<_> = states
            .into_iter()
            .zip(signs)
            .map(|(state, sign)| {
                let rank = (self.is_absurd(&state), sign <= 0.0);
                (rank, self.away(&state), state)
            })
            .collect();
        ranked.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.total_cmp(&b.1)));
        let mut ranked = ranked.into_iter();
        match ranked.next() {
            Some((.., state)) => Found {
                state,
                converged: true,
                others: ranked
                    .filter(|(rank, ..)| *rank == (false, false))
                    .map(|(.., state)| Another {
                        state,
                        stopped: self.stopped(),
                    })
                    .collect(),
            },
            None => Found {
                state: nowhere.expect("without a state an attempt has failed"),
                converged: false,
                others: Vec::new(),
            },
        }
    }

    /// Fills in the states: the only one if it is certain that there is only
    /// one, the one of the linear network if that is a state, and otherwise
    /// those that several beginnings lead to.
    ///
    /// Which beginnings it takes was found by trying, in random networks. How
    /// often they miss the state nearest to the voltages before the fault was
    /// then counted in others. For one source that follows the voltage, on
    /// lines of any use, all states follow from one equation: it was found in
    /// all of 120,000 faults. Elsewhere the reference was what 40 random
    /// beginnings lead to, by Newton iterations at once and after settling.
    /// Of the faults that needed a search another state or none was the
    /// result in 4 of 26,600 in islands on short cables with capacitors, with
    /// two to four sources that hold a voltage; in 17 of 43,700 with sources
    /// that follow it among them; in 10 of 42,200 in islands on long lines
    /// with capacitances; and in 1 of 53,900 beside a grid. For one source
    /// that follows on lines too long to be of use, up to two per unit, it
    /// was none of 30,000 with the angle of the voltage before the fault, and
    /// 64 of 30,000 with that of the voltage during it. Of the faults that
    /// have a second state which could be held as well, 95 % were given it.
    /// Where sources that follow are left alone by those that held a voltage
    /// it was 53 of 30,000, and 37 % were given a second state.
    fn search(&self, search: &mut Search<'_>) {
        let nothing = || vec![[Complex64::ZERO; 2]; self.sources.len()];
        if self.is_dead() {
            // Without a load any voltage solves the equations, and with one
            // the solution is what the power flow has left open.
            search.states.push(State {
                v: nothing(),
                mismatch: 0.0,
            });
            search.signs.push(1.0);
            return;
        }
        if self.sources.iter().all(|source| source.blocked) {
            search.begin_at(nothing());
            return;
        }
        if self.stays_linear() || self.has_one_state() {
            search.begin_at(self.linear.clone());
            if !search.states.is_empty() {
                return;
            }
        }
        let (none, one) = (Complex64::ZERO, Complex64::ONE);
        // from above and from below
        search.begin_settled(self.beginning(one, none), Settling::AngleFirst);
        search.begin_settled(self.beginning(0.1 * one, none), Settling::AngleFirst);
        if !self.sources.iter().any(Placed::holds) {
            search.begin_settled(self.linear.clone(), Settling::Together);
            for angle in [none, -Complex64::I, one] {
                search.begin_settled(self.at_the_limit(angle), Settling::Together);
            }
            return;
        }
        // Settling runs away from the states of sources that hold a voltage in
        // a capacitive network, and a voltage of the negative sequence in the
        // wrong direction leads away from them as well.
        let one_by_one = self.one_limit_after_the_other(search.options, &mut search.iterations);
        search.begin_at(one_by_one);
        let directions = [one, Complex64::I, -one, -Complex64::I];
        for direction in &directions[..if self.coupled { 4 } else { 1 }] {
            search.begin_at(self.beginning(one, 0.8 * direction));
        }
        for (size, turn, negative) in [
            (1.0, 1.5, none),
            (1.0, -1.5, none),
            (0.2, 0.0, none),
            (1.0, 1.0, 0.5 * one),
            (0.5, -1.0, -0.5 * Complex64::I),
        ] {
            search.begin_at(self.beginning(Complex64::from_polar(size, turn), negative));
        }
        let denser = [
            none,
            0.5 * one,
            0.5 * Complex64::I,
            -0.5 * one,
            -0.5 * Complex64::I,
        ];
        for &negative in &denser[..if self.coupled { 5 } else { 1 }] {
            for size in [1.0, 0.8, 0.6, 0.4, 0.2] {
                for turn in [0.0, 0.6, -0.6, 1.2, -1.2] {
                    if !self.lacks_a_state(search) {
                        return;
                    }
                    search.begin_at(self.beginning(Complex64::from_polar(size, turn), negative));
                }
            }
        }
    }

    /// Looks for a state from voltages of any size and angle, other ones at
    /// every source, for a fault in which [`search`](Self::search) has found
    /// none. The numbers are random and always the same ones.
    fn search_anywhere(&self, search: &mut Search<'_>) {
        let mut state = 1u64;
        let mut random = || {
            state = (state.wrapping_mul(6_364_136_223_846_793_005))
                .wrapping_add(1_442_695_040_888_963_407);
            (state >> 11) as f64 / (1u64 << 53) as f64
        };
        let mut any = |largest: f64| {
            let size = largest * random();
            Complex64::from_polar(size, std::f64::consts::TAU * random())
        };
        // among many sources every attempt takes long
        let attempts = (400 / self.sources.len()).clamp(4, 40);
        for _ in 0..attempts {
            let v: Vec<_> = (self.sources.iter())
                .map(|_| [any(1.2), any(0.7)])
                .collect();
            search.begin_at(v.clone());
            search.begin_settled(v, Settling::Together);
        }
    }

    /// The voltages before the fault, times `positive`, and with `negative`
    /// those of the negative sequence, which has the direction of that of the
    /// linear network if it is a positive number.
    fn beginning(&self, positive: Complex64, negative: Complex64) -> Vec<[Complex64; 2]> {
        let both = self.sources.iter().zip(&self.linear);
        both.map(|(source, linear)| {
            let size = linear[1].norm();
            let along = if size > 1e-9 {
                linear[1] / size
            } else {
                Complex64::ONE
            };
            [source.before * positive, along * negative]
        })
        .collect()
    }

    /// The voltages with the sources that follow the voltage at their limit,
    /// at an angle against the voltage before the fault.
    fn at_the_limit(&self, angle: Complex64) -> Vec<[Complex64; 2]> {
        let none = Complex64::ZERO;
        let extra = self.sources.iter().map(|source| match source.source.law {
            SourceLaw::VoltageBehindImpedance { .. } => [none; 2],
            SourceLaw::VoltageSupport { active_power, .. } => {
                let i = if source.blocked {
                    none
                } else if angle.re > 0.0 {
                    angle * 1.0_f64.copysign(active_power)
                } else {
                    angle
                };
                let i = source.direction * i * source.limit;
                [i - source.source.before, none]
            }
        });
        self.voltages(&extra.collect::<Vec<_>>())
    }

    /// The voltages the network gets to if the limits of the sources that
    /// hold one come into force one after the other: always those that are
    /// exceeded most, or at least half as much.
    fn one_limit_after_the_other(
        &self,
        options: &LimitedOptions,
        spent: &mut usize,
    ) -> Vec<[Complex64; 2]> {
        let mut network = self.clone();
        for source in network.sources.iter_mut().filter(|source| source.holds()) {
            source.limit = f64::INFINITY;
        }
        let mut v = self.linear.clone();
        loop {
            network.settle(&mut v, Settling::Together, &[]);
            v = network.iterate(v, options, &[], spent).0.v;
            let both = network.sources.iter().zip(&v);
            let excess: Vec<f64> = both
                .map(|(source, &v)| {
                    if source.limit.is_finite() {
                        0.0
                    } else {
                        source.respond::<0>(v).largest / source.source.limit - 1.0
                    }
                })
                .collect();
            let most = largest(excess.iter().copied());
            if most.is_nan() || most < 1e-9 {
                return v;
            }
            for (source, excess) in network.sources.iter_mut().zip(excess) {
                if excess >= 0.5 * most {
                    source.limit = source.source.limit;
                }
            }
        }
    }
}

/// The largest of some numbers, not a number if one of them is none.
fn largest(numbers: impl Iterator<Item = f64>) -> f64 {
    numbers.fold(0.0, |largest, x| {
        if x > largest || x.is_nan() {
            x
        } else {
            largest
        }
    })
}

/// The linear network as a fault at one row meets it.
struct Seen {
    kind: FaultKind,
    row: usize,
    /// The columns of the row in the impedance matrices of the positive and
    /// the negative sequence, zero where the row is not in the latter.
    z1: Vec<Complex64>,
    z2: Vec<Complex64>,
    /// That of the zero sequence, if the row is in it.
    z0: Option<Vec<Complex64>>,
    /// See [`into_fault`].
    g: [[Complex64; 2]; 3],
    /// The sources in the part of the network that the row is in.
    sources: Vec<usize>,
}

impl<'a, L: SparseLu> LimitedFaultSolver<'a, L> {
    /// Checks the problem and factorizes its matrices.
    ///
    /// # Errors
    ///
    /// A problem that is not well formed, or a singular matrix: that of a part
    /// of the network in which nothing holds the voltage, or of one with an
    /// impedance that is as good as zero.
    pub fn new(problem: &'a LimitedFaultProblem) -> Result<Self, FaultError> {
        let n = problem.n_bus();
        let square = |matrix: &CscMatrix<Complex64>, size: usize| {
            matrix.nrows() == size && matrix.ncols() == size
        };
        if !square(&problem.y1, n)
            || !problem.negative.fits(n)
            || !problem.zero.fits(n)
            || problem.shift.len() != n
            || problem.fault_impedance.len() != n
            || problem.held.len() != n
        {
            return Err(FaultError::Shape);
        }
        if let Some(source) = problem.sources.iter().find(|source| source.row >= n) {
            return Err(FaultError::NoSuchRow { row: source.row });
        }
        let finite = |z: &Complex64| z.re.is_finite() && z.im.is_finite();
        for (field, ok) in [
            ("y1", problem.y1.values().iter().all(finite)),
            ("negative", problem.negative.is_finite()),
            ("zero", problem.zero.is_finite()),
            ("before", problem.before.iter().all(finite)),
            ("shift", problem.shift.iter().all(|angle| angle.is_finite())),
            (
                "fault_impedance",
                problem.fault_impedance.iter().all(finite),
            ),
            (
                "sources",
                problem.sources.iter().all(|source| {
                    finite(&source.before)
                        && source.limit.is_finite()
                        && source.limit >= 0.0
                        && source.blocks_below.is_finite()
                        && match source.law {
                            SourceLaw::VoltageBehindImpedance { y1, y2 } => {
                                finite(&y1) && finite(&y2) && y1 != Complex64::ZERO
                            }
                            SourceLaw::VoltageSupport {
                                reactive_current,
                                gain,
                                support_below,
                                active_power,
                                y2,
                                ..
                            } => {
                                finite(&y2)
                                    && reactive_current.is_finite()
                                    && !gain.is_nan()
                                    && gain >= 0.0
                                    && support_below.is_finite()
                                    && active_power.is_finite()
                            }
                        }
                }),
            ),
        ] {
            if !ok {
                return Err(FaultError::NonFinite { field });
            }
        }
        // a source that feeds into the negative sequence has a row there
        let row2 = &problem.negative.row;
        if problem
            .sources
            .iter()
            .any(|s| admittances(&s.law)[1] != Complex64::ZERO && row2[s.row].is_none())
        {
            return Err(FaultError::Shape);
        }

        // The linear network: with the sources that hold a voltage as the
        // impedance they hold it behind.
        let own = |sequence: usize| {
            let admittance = move |s: &LimitedSource| (s.row, admittances(&s.law)[sequence]);
            (problem.sources.iter().map(admittance)).filter(|&(_, y)| y != Complex64::ZERO)
        };
        let with = |matrix: &CscMatrix<Complex64>, more: Vec<(usize, Complex64)>| {
            let more = more.into_iter().map(|(row, y)| (row, row, y));
            let entries: Vec<_> = matrix.entries().chain(more).collect();
            CscMatrix::from_triplets(matrix.nrows(), matrix.ncols(), &entries)
        };
        let y1 = with(&problem.y1, own(0).collect());
        let of_sources: Vec<_> = own(1)
            .map(|(row, y)| (row2[row].expect("checked above"), y))
            .collect();
        let mut negative = SequenceMatrix {
            y: with(&problem.negative.y, of_sources.clone()),
            ..problem.negative.clone()
        };
        for (row, y) in of_sources {
            negative.to_earth[row] += y;
        }
        let base_mva = problem.base_mva;
        let mut positive = Factorized::<L>::new(&y1, base_mva)?;
        let mut negative = Sequence::<L>::new(&negative, base_mva)?;
        let zero = Sequence::<L>::new(&problem.zero, base_mva)?;
        let mut from_source = Vec::with_capacity(problem.sources.len());
        let mut from_source_negative = Vec::with_capacity(problem.sources.len());
        for source in &problem.sources {
            from_source.push(positive.column_of_a_source(source.row)?);
            let feeds = admittances(&source.law)[1] != Complex64::ZERO;
            from_source_negative.push(match feeds {
                true => negative.column_of_a_source(source.row)?,
                false => None,
            });
        }
        Ok(Self {
            problem,
            positive,
            negative,
            zero,
            from_source,
            from_source_negative,
            part: parts(&problem.y1),
        })
    }

    /// A fault of the given kind at `row`.
    ///
    /// # Errors
    ///
    /// A row that does not exist, or one that sees an impedance that is as good
    /// as zero, beside which rounding decides the current.
    pub fn solve(
        &mut self,
        kind: FaultKind,
        row: usize,
        options: &LimitedOptions,
    ) -> Result<LimitedFault, FaultError> {
        let problem = self.problem;
        let n = problem.n_bus();
        if row >= n {
            return Err(FaultError::NoSuchRow { row });
        }
        let seen = self.seen(kind, row)?;
        let mut reduced = self.reduced(&seen);
        let mut iterations = 0;
        let mut together = Vec::new();
        let found = reduced.solve_and_stop(options, &mut iterations, |reduced, stopping| {
            together.push((reduced.stopped(), stopping.to_vec()));
        });
        let if_one_stays = if found.converged && !together.is_empty() {
            let v = &found.state.v;
            self.if_one_stays(&seen, &mut reduced, v, &together, options, &mut iterations)
        } else {
            Vec::new()
        };
        let others = if found.converged {
            self.of_the_others(&seen, &mut reduced, &found, options, &mut iterations)
        } else {
            Vec::new()
        };
        let State { v, mismatch } = found.state;

        // The whole network from the currents of the sources.
        let i = self.currents(&seen, &reduced, &v);
        let extra = reduced.on_top(&v);
        let (z1, z2) = (&seen.z1, &seen.z2);
        let mut voltages = [
            match &seen.z0 {
                Some(z0) => z0.iter().map(|z| -z * i[0]).collect(),
                None => vec![Complex64::ZERO; n],
            },
            (0..n)
                .map(|at| problem.before[at] - z1[at] * i[1])
                .collect::<Vec<_>>(),
            (0..n).map(|at| -z2[at] * i[2]).collect::<Vec<_>>(),
        ];
        for (&s, extra) in seen.sources.iter().zip(&extra) {
            for (v, z) in voltages[1].iter_mut().zip(&self.from_source[s]) {
                *v += z * extra[0];
            }
            if let Some(z) = &self.from_source_negative[s] {
                for (v, z) in voltages[2].iter_mut().zip(z) {
                    *v += z * extra[1];
                }
            }
        }
        if reduced.is_dead() {
            for at in (0..n).filter(|&at| self.part[at] == self.part[row]) {
                voltages.iter_mut().for_each(|v| v[at] = Complex64::ZERO);
            }
        }
        let mut states: Vec<SourceState> = problem
            .sources
            .iter()
            .map(|source| SourceState {
                i: [source.before, Complex64::ZERO],
                v: [problem.before[source.row], Complex64::ZERO],
                largest: source.before.norm(),
                limited: false,
                blocked: false,
                out_of_step: false,
            })
            .collect();
        for ((&s, placed), &v) in seen.sources.iter().zip(&reduced.sources).zip(&v) {
            let response = placed.respond::<0>(v);
            states[s] = SourceState {
                i: response.i,
                v: [
                    voltages[1][placed.source.row],
                    voltages[2][placed.source.row],
                ],
                largest: response.largest,
                limited: response.limited,
                blocked: placed.blocked,
                out_of_step: placed.out_of_step,
            };
        }
        Ok(LimitedFault {
            row,
            kind,
            i,
            others,
            if_one_stays,
            v: voltages,
            sources: states,
            converged: found.converged,
            iterations,
            mismatch,
        })
    }

    /// The currents into the fault in the states that were found beside the
    /// ones taken. The network does not stay in one in which a source has too
    /// little voltage to run, but goes on to one without it, which is then
    /// what counts; at most eight are followed there.
    fn of_the_others(
        &self,
        seen: &Seen,
        reduced: &mut Reduced<'_>,
        found: &Found,
        options: &LimitedOptions,
        iterations: &mut usize,
    ) -> Vec<[Complex64; 3]> {
        let in_the_end = reduced.sources.clone();
        let mut ends = vec![Another {
            state: found.state.clone(),
            stopped: reduced.stopped(),
        }];
        let mut out = Vec::new();
        let (mut others, mut followed) = (found.others.clone(), 0);
        while let Some(Another { mut state, stopped }) = others.pop() {
            for (source, stopped) in reduced.sources.iter_mut().zip(stopped) {
                source.blocked = stopped;
            }
            let low = reduced.too_low(&state);
            if !low.is_empty() {
                if followed == 8 {
                    continue;
                }
                followed += 1;
                for k in low {
                    reduced.sources[k].blocked = true;
                }
                let found = reduced.solve_and_stop(options, iterations, |_, _| {});
                others.extend(found.others);
                if !found.converged {
                    continue;
                }
                state = found.state;
            }
            let end = Another {
                state,
                stopped: reduced.stopped(),
            };
            let same =
                |other: &Another| other.stopped == end.stopped && other.state.is_near(&end.state.v);
            if !ends.iter().any(same) {
                out.push(self.currents(seen, reduced, &end.state.v));
                ends.push(end);
            }
        }
        reduced.sources = in_the_end;
        out
    }

    /// The currents into the fault for every source that would run on if it
    /// stopped later than those that stop together with it. `together` holds
    /// these, each time with who had stopped before, and `v` the voltages in
    /// the end.
    fn if_one_stays(
        &self,
        seen: &Seen,
        reduced: &mut Reduced<'_>,
        v: &[[Complex64; 2]],
        together: &[(Vec<bool>, Vec<usize>)],
        options: &LimitedOptions,
        iterations: &mut usize,
    ) -> Vec<[Complex64; 3]> {
        // Those that their own current can bring to their threshold from the
        // voltage without it, the one it brings furthest first. In a large
        // network this is next to none.
        let bare = reduced.bare();
        let m = reduced.sources.len();
        let mut candidates = Vec::new();
        for (had_stopped, stopping) in together {
            for &k in stopping {
                let source = reduced.sources[k].source;
                let own = bare.as_ref().map(|bare| bare.per_current[k * m + k]);
                let most = v[k][0].norm() + own.unwrap_or(f64::INFINITY) * source.limit;
                if most >= source.blocks_below {
                    candidates.push((most / source.blocks_below, k, had_stopped, stopping));
                }
            }
        }
        candidates.sort_by(|a, b| b.0.total_cmp(&a.0));
        let in_the_end = reduced.sources.clone();
        let mut out = Vec::new();
        for (_, k, had_stopped, stopping) in candidates.into_iter().take(8) {
            for (j, source) in reduced.sources.iter_mut().enumerate() {
                source.blocked = had_stopped[j] || (j != k && stopping.contains(&j));
            }
            let found = reduced.solve_and_stop(options, iterations, |_, _| {});
            if found.converged && !reduced.sources[k].blocked {
                out.push(self.currents(seen, reduced, &found.state.v));
            }
        }
        reduced.sources = in_the_end;
        out
    }

    /// The linear network from the row of a fault.
    fn seen(&mut self, kind: FaultKind, row: usize) -> Result<Seen, FaultError> {
        let problem = self.problem;
        let z1 = self.positive.column(row)?;
        let z2 = match kind {
            FaultKind::ThreePhase => None,
            _ => self.negative.column(row)?,
        };
        let z0 = match kind {
            FaultKind::ThreePhase | FaultKind::LineToLine => None,
            _ => self.zero.column(row)?,
        };
        let own = |column: &Option<Vec<Complex64>>| column.as_ref().map(|z| z[row]);
        let zf = problem.fault_impedance[row];
        let g = into_fault(kind, z1[row], own(&z2), own(&z0), zf)
            .ok_or(FaultError::Unlimited { row })?;
        Ok(Seen {
            kind,
            row,
            z1,
            z2: z2.unwrap_or_else(|| vec![Complex64::ZERO; problem.n_bus()]),
            z0,
            g,
            sources: (0..problem.sources.len())
                .filter(|&s| self.part[problem.sources[s].row] == self.part[row])
                .collect(),
        })
    }

    /// The dense system of a fault.
    fn reduced(&self, seen: &Seen) -> Reduced<'a> {
        let problem = self.problem;
        let none = Complex64::ZERO;
        let &Seen { row, g, .. } = seen;
        let placed = |&s: &usize| {
            let source = &problem.sources[s];
            let at = problem.before[source.row];
            Placed {
                source,
                before: at,
                held: match source.law {
                    SourceLaw::VoltageBehindImpedance { y1, .. } => at + source.before / y1,
                    SourceLaw::VoltageSupport { .. } => at,
                },
                direction: if at == none {
                    Complex64::ONE
                } else {
                    at / at.norm()
                },
                turn: Complex64::from_polar(1.0, problem.shift[source.row] - problem.shift[row]),
                balanced: seen.kind == FaultKind::ThreePhase
                    || self.from_source_negative[s].is_none(),
                limit: source.limit,
                blocked: false,
                out_of_step: false,
            }
        };
        let m = seen.sources.len();
        let mut reduced = Reduced {
            coupled: seen.kind != FaultKind::ThreePhase
                && seen
                    .sources
                    .iter()
                    .any(|&s| self.from_source_negative[s].is_some()),
            linear: Vec::with_capacity(m),
            transfer: Default::default(),
            sources: seen.sources.iter().map(placed).collect(),
            held: problem.held[row],
        };
        // what a current at a source does to the voltage at a row
        let negative = |s: usize, at: usize| match &self.from_source_negative[s] {
            Some(z) => z[at],
            None => none,
        };
        for &to in &seen.sources {
            let at = problem.sources[to].row;
            let (z1, z2) = (seen.z1[at], seen.z2[at]);
            let before = problem.before[row];
            reduced.linear.push([
                problem.before[at] - z1 * g[1][0] * before,
                -z2 * g[2][0] * before,
            ]);
            for &from in &seen.sources {
                let column = &self.from_source[from];
                let (here1, here2) = (column[row], negative(from, row));
                let w = [
                    [column[at] - z1 * g[1][0] * here1, -z1 * g[1][1] * here2],
                    [
                        -z2 * g[2][0] * here1,
                        negative(from, at) - z2 * g[2][1] * here2,
                    ],
                ];
                for to in reduced.sequences() {
                    for from in reduced.sequences() {
                        reduced.transfer[to][from].push(w[to][from]);
                    }
                }
            }
        }
        reduced
    }

    /// The currents into a fault, in the zero, the positive and the negative
    /// sequence, for voltages at the sources.
    fn currents(&self, seen: &Seen, reduced: &Reduced<'_>, v: &[[Complex64; 2]]) -> [Complex64; 3] {
        if reduced.is_dead() {
            return [Complex64::ZERO; 3];
        }
        let row = seen.row;
        let mut open = [self.problem.before[row], Complex64::ZERO];
        for (&s, extra) in seen.sources.iter().zip(reduced.on_top(v)) {
            open[0] += self.from_source[s][row] * extra[0];
            if let Some(z) = &self.from_source_negative[s] {
                open[1] += z[row] * extra[1];
            }
        }
        std::array::from_fn(|k| seen.g[k][0] * open[0] + seen.g[k][1] * open[1])
    }
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::fault::solve_faults;
    use crate::linear::{DefaultLu, LinearError};
    use crate::passive::tests::sequence;
    use perunit_numeric::{FaultProblem, phases};

    const KINDS: [FaultKind; 4] = [
        FaultKind::ThreePhase,
        FaultKind::LineToEarth,
        FaultKind::LineToLine,
        FaultKind::LineToLineToEarth,
    ];

    fn c(re: f64, im: f64) -> Complex64 {
        Complex64::new(re, im)
    }

    /// Numbers between 0 and 1, the same ones every time.
    struct Numbers(u64);

    impl Numbers {
        fn next(&mut self) -> f64 {
            self.0 = self
                .0
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            (self.0 >> 11) as f64 / (1u64 << 53) as f64
        }

        fn between(&mut self, low: f64, high: f64) -> f64 {
            low + (high - low) * self.next()
        }

        fn below(&mut self, n: usize) -> usize {
            (self.next() * n as f64) as usize
        }
    }

    /// A matrix from branches `(from, to, impedance)` and admittances to
    /// earth.
    fn matrix(
        n: usize,
        branches: &[(usize, usize, Complex64)],
        earth: &[(usize, Complex64)],
    ) -> CscMatrix<Complex64> {
        let mut triplets: Vec<(usize, usize, Complex64)> =
            (0..n).map(|row| (row, row, Complex64::ZERO)).collect();
        for &(f, t, z) in branches {
            let y = z.inv();
            triplets.extend([(f, f, y), (t, t, y), (f, t, -y), (t, f, -y)]);
        }
        triplets.extend(earth.iter().map(|&(row, y)| (row, row, y)));
        CscMatrix::from_triplets(n, n, &triplets)
    }

    fn all_rows(y: CscMatrix<Complex64>) -> SequenceMatrix {
        let row = (0..y.nrows()).map(Some).collect();
        sequence(y, row)
    }

    fn no_rows(n: usize) -> SequenceMatrix {
        sequence(CscMatrix::from_triplets(0, 0, &[]), vec![None; n])
    }

    /// One converter behind 8 % (row 0) feeding a line to row 1, with no
    /// other source: an island on converters alone.
    fn island(limit: f64, x2: Option<f64>) -> LimitedFaultProblem {
        let branches = [(0, 1, c(0.02, 0.08))];
        LimitedFaultProblem {
            base_mva: 100.0,
            y1: matrix(2, &branches, &[]),
            negative: if x2.is_some() {
                all_rows(matrix(2, &branches, &[]))
            } else {
                no_rows(2)
            },
            zero: all_rows(matrix(
                2,
                &[(0, 1, c(0.05, 0.3))],
                &[(1, c(0.4, 0.1).inv())],
            )),
            before: vec![Complex64::ONE; 2],
            shift: vec![0.0; 2],
            fault_impedance: vec![Complex64::ZERO; 2],
            sources: vec![LimitedSource {
                row: 0,
                before: Complex64::ZERO,
                limit,
                blocks_below: 0.0,
                law: SourceLaw::VoltageBehindImpedance {
                    y1: c(0.0, 0.1).inv(),
                    y2: x2.map_or(Complex64::ZERO, |x| c(0.0, x).inv()),
                },
            }],
            held: vec![false; 2],
        }
    }

    fn solved(problem: &LimitedFaultProblem, kind: FaultKind, row: usize) -> LimitedFault {
        LimitedFaultSolver::<DefaultLu>::new(problem)
            .unwrap()
            .solve(kind, row, &LimitedOptions::default())
            .unwrap()
    }

    #[test]
    fn a_converter_alone_by_hand() {
        // unlimited: 1 / (0.02 + 0.18j) = 5.52 p.u.
        let free = solved(&island(10.0, None), FaultKind::ThreePhase, 1);
        assert!(free.converged && !free.sources[0].limited);
        assert!((free.i[1] - c(0.02, 0.18).inv()).norm() < 1e-12);

        // limited to 1.5 p.u.: a voltage E = 1 behind 0.1j / g, with
        // |0.02 + j (0.08 + 0.1 / g)| = 1 / 1.5
        let held = solved(&island(1.5, None), FaultKind::ThreePhase, 1);
        let x = ((1.0_f64 / 1.5).powi(2) - 0.02 * 0.02).sqrt();
        assert!(held.converged && held.sources[0].limited);
        assert!((held.i[1] - c(0.02, x).inv()).norm() < 1e-9);
        assert!((held.i[1].norm() - 1.5).abs() < 1e-9);
        assert!((held.sources[0].v[0] - held.i[1] * c(0.02, 0.08)).norm() < 1e-9);
        assert!(held.v[1][1].norm() < 1e-9);
        assert_eq!((held.i[0], held.i[2]), (Complex64::ZERO, Complex64::ZERO));
    }

    #[test]
    fn with_no_negative_sequence_current_an_island_has_no_two_phase_fault_current() {
        let problem = island(1.5, None);
        for kind in [FaultKind::LineToLine, FaultKind::LineToEarth] {
            let fault = solved(&problem, kind, 1);
            assert!(fault.converged);
            assert_eq!(fault.i, [Complex64::ZERO; 3]);
        }
        // a fault of two lines and earth goes through the zero sequence
        let fault = solved(&island(50.0, None), FaultKind::LineToLineToEarth, 1);
        let z0 = c(0.4, 0.1);
        assert!((fault.i[1] - (c(0.02, 0.18) + z0).inv()).norm() < 1e-12);
        assert!((fault.i[0] + fault.i[1]).norm() < 1e-12);
    }

    #[test]
    fn a_line_to_line_fault_is_limited_by_the_larger_line_current() {
        // unlimited: I1 = -I2 = 1 / (Z1 + Z2)
        let (z1, z2) = (c(0.02, 0.18), c(0.02, 0.08 + 0.2));
        let free = solved(&island(50.0, Some(0.2)), FaultKind::LineToLine, 1);
        assert!((free.i[1] - (z1 + z2).inv()).norm() < 1e-12);
        assert!((free.sources[0].largest - free.i[1].norm() * 3.0_f64.sqrt()).abs() < 1e-12);
        // limited: the converter and the fault are in series in every
        // sequence, so that the limit is met by the same line current
        let held = solved(&island(1.5, Some(0.2)), FaultKind::LineToLine, 1);
        assert!(held.converged && held.sources[0].limited);
        let largest = phases(held.i)
            .map(|i| i.norm())
            .into_iter()
            .fold(0.0, f64::max);
        assert!((largest - 1.5).abs() < 1e-9, "{largest}");
        // both impedances grow by the same factor
        let g = 1.5 / 3.0_f64.sqrt();
        let share = |x: f64| (c(0.04, 0.16) + c(0.0, 0.3) * x).norm() * g;
        let (mut low, mut high) = (1.0, 100.0);
        for _ in 0..200 {
            let mid = 0.5 * (low + high);
            if share(mid) < 1.0 {
                low = mid
            } else {
                high = mid
            }
        }
        assert!((held.i[1] - (c(0.04, 0.16) + c(0.0, 0.3) * low).inv()).norm() < 1e-9);
    }

    /// A network of 8 rows in a ring with a cross branch, machines or
    /// loads as admittances, and sources of either kind.
    fn network(numbers: &mut Numbers, following: bool, shifts: bool) -> LimitedFaultProblem {
        let n = 8;
        let mut line =
            |scale: f64| c(numbers.between(0.002, 0.03), numbers.between(0.02, 0.12)) * scale;
        let pairs = [
            (0, 1),
            (1, 2),
            (2, 3),
            (3, 4),
            (4, 5),
            (5, 6),
            (6, 7),
            (7, 0),
            (2, 6),
        ];
        let branches: Vec<_> = pairs.iter().map(|&(f, t)| (f, t, line(1.0))).collect();
        let zero: Vec<_> = pairs.iter().map(|&(f, t)| (f, t, line(3.0))).collect();
        let mut earth = Vec::new();
        for row in [1, 3, 5] {
            earth.push((
                row,
                c(numbers.between(0.1, 0.6), -numbers.between(0.0, 0.3)),
            ));
        }
        // a machine
        earth.push((4, c(0.02, numbers.between(0.3, 0.9)).inv()));
        let mut negative = earth.clone();
        negative[3].1 = c(0.03, 0.4).inv();
        let sources = (0..5)
            .map(|k| {
                let row = [0, 2, 2, 5, 7][k];
                let law = if following && k % 2 == 1 {
                    SourceLaw::VoltageSupport {
                        reactive_current: numbers.between(-0.05, 0.05),
                        gain: numbers.between(0.5, 3.0),
                        support_below: 0.9,
                        active_power: numbers.between(-0.1, 0.3),
                        angle: AngleReference::Before,
                        y2: if k == 1 {
                            Complex64::ZERO
                        } else {
                            c(0.0, numbers.between(0.3, 1.0)).inv()
                        },
                    }
                } else {
                    SourceLaw::VoltageBehindImpedance {
                        y1: c(numbers.between(0.0, 0.05), numbers.between(0.1, 0.8)).inv(),
                        y2: if k == 0 {
                            Complex64::ZERO
                        } else {
                            c(0.0, numbers.between(0.2, 1.5)).inv()
                        },
                    }
                };
                LimitedSource {
                    row,
                    before: c(numbers.between(0.0, 0.2), numbers.between(-0.1, 0.1)),
                    limit: numbers.between(0.3, 1.5),
                    blocks_below: 0.0,
                    law,
                }
            })
            .collect();
        LimitedFaultProblem {
            base_mva: 100.0,
            y1: matrix(n, &branches, &earth),
            negative: all_rows(matrix(n, &branches, &negative)),
            zero: all_rows(matrix(
                n,
                &zero,
                &[(4, c(0.5, 0.2).inv()), (0, c(0.0, 0.7).inv())],
            )),
            before: (0..n)
                .map(|_| {
                    Complex64::from_polar(numbers.between(0.95, 1.05), numbers.between(-0.2, 0.2))
                })
                .collect(),
            shift: (0..n)
                .map(|row| {
                    if shifts && row >= 4 {
                        -std::f64::consts::FRAC_PI_6
                    } else {
                        0.0
                    }
                })
                .collect(),
            fault_impedance: (0..n).map(|_| c(numbers.between(0.0, 0.05), 0.0)).collect(),
            sources,
            held: vec![true; n],
        }
    }

    /// Checks a fault against what defines it, without the way it was
    /// found: the currents of every sequence add up at every row, the fault
    /// joins the lines its kind says, and every source obeys its law.
    fn check(problem: &LimitedFaultProblem, fault: &LimitedFault) {
        assert!(fault.converged, "{fault:?}");
        let n = problem.n_bus();
        let [v0, v1, v2] = &fault.v;
        // what flows into the network at every row
        let mut into = [
            vec![Complex64::ZERO; n],
            vec![Complex64::ZERO; n],
            vec![Complex64::ZERO; n],
        ];
        let change: Vec<Complex64> = (0..n).map(|k| v1[k] - problem.before[k]).collect();
        let mut out = vec![Complex64::ZERO; n];
        problem.y1.mul_vec_into(&change, &mut out);
        into[1].copy_from_slice(&out);
        for (s, sequence, v) in [(0, &problem.zero, v0), (2, &problem.negative, v2)] {
            // all rows are in it, or none
            if sequence.y.nrows() > 0 {
                sequence.y.mul_vec_into(v, &mut out);
                into[s].copy_from_slice(&out);
            }
        }
        for (source, state) in problem.sources.iter().zip(&fault.sources) {
            into[1][source.row] -= state.i[0] - source.before;
            into[2][source.row] -= state.i[1];
        }
        for (s, into) in into.iter_mut().enumerate() {
            into[fault.row] += fault.i[s];
            for (row, rest) in into.iter().enumerate() {
                assert!(rest.norm() < 1e-8, "sequence {s}, row {row}: {rest}");
            }
        }
        // the lines at the fault, behind its own impedance in each
        let zf = problem.fault_impedance[fault.row];
        let at = phases([v0[fault.row], v1[fault.row], v2[fault.row]]);
        let i = phases(fault.i);
        let behind: Vec<Complex64> = (0..3).map(|k| at[k] - i[k] * zf).collect();
        let zero = |z: Complex64| assert!(z.norm() < 1e-8, "{:?}: {z}", fault.kind);
        match fault.kind {
            FaultKind::ThreePhase => {
                zero(behind[0] - behind[1]);
                zero(behind[1] - behind[2]);
                zero(i[0] + i[1] + i[2]);
                zero(behind[0]);
            }
            FaultKind::LineToEarth => {
                zero(behind[0]);
                zero(i[1]);
                zero(i[2]);
            }
            FaultKind::LineToLine => {
                zero(behind[1] - behind[2]);
                zero(i[0]);
                zero(i[1] + i[2]);
            }
            FaultKind::LineToLineToEarth => {
                zero(behind[1]);
                zero(behind[2]);
                zero(i[0]);
            }
        }
        // the sources
        for (source, state) in problem.sources.iter().zip(&fault.sources) {
            let turn =
                Complex64::from_polar(1.0, problem.shift[source.row] - problem.shift[fault.row]);
            let lines = |i1: Complex64, i2: Complex64| {
                phases([Complex64::ZERO, i1 * turn, i2 * turn.conj()])
                    .map(|i| i.norm())
                    .into_iter()
                    .fold(0.0, f64::max)
            };
            let largest = lines(state.i[0], state.i[1]);
            assert!(largest <= source.limit + 1e-8);
            assert!((largest - state.largest).abs() < 1e-8);
            if state.blocked {
                assert!(largest == 0.0);
                continue;
            }
            assert!(state.v[0].norm() >= source.blocks_below);
            match source.law {
                SourceLaw::VoltageBehindImpedance { y1, y2 } => {
                    let held = problem.before[source.row] + source.before / y1;
                    let free = [y1 * (held - state.v[0]), -y2 * state.v[1]];
                    if state.limited {
                        // smaller at the same angle, both by one factor
                        assert!((largest - source.limit).abs() < 1e-8);
                        let share = state.i[0].norm() / free[0].norm();
                        assert!(share <= 1.0 + 1e-9);
                        assert!((free[0] * share - state.i[0]).norm() < 1e-7);
                        assert!((free[1] * share - state.i[1]).norm() < 1e-7);
                    } else {
                        assert!((free[0] - state.i[0]).norm() < 1e-7);
                        assert!((free[1] - state.i[1]).norm() < 1e-7);
                    }
                }
                SourceLaw::VoltageSupport {
                    reactive_current,
                    gain,
                    support_below,
                    active_power,
                    angle,
                    y2,
                } => {
                    let v = state.v[0];
                    let reference = match angle {
                        AngleReference::Before => problem.before[source.row],
                        AngleReference::During => v,
                    };
                    let direction = reference / reference.norm();
                    let i = state.i[0] * direction.conj();
                    let wanted = reactive_current + gain * (support_below - v.norm()).max(0.0);
                    let reactive = wanted.clamp(-source.limit, source.limit);
                    // of a voltage near zero the angle is not known as well
                    let within = 1e-7 + 1e-9 / v.norm();
                    let i2 = -y2 * state.v[1];
                    let without_active = lines(-Complex64::I * reactive * direction, i2);
                    let share = (source.limit / without_active).min(1.0);
                    assert!((-i.im - reactive * share).abs() < within);
                    assert!((state.i[1] - i2 * share).norm() < 1e-7);
                    // as much active power as asked for, or the limit is met
                    // and with a little more of it would be exceeded
                    let asked = active_power / v.norm().max(0.01);
                    if (i.re - asked).abs() > within {
                        let sign = active_power.signum();
                        assert!(i.re * sign > -within && i.re * sign < asked * sign);
                        assert!((largest - source.limit).abs() < 1e-7);
                        let more = state.i[0] + direction * (1e-3 * sign);
                        assert!(lines(more, state.i[1]) > source.limit);
                    }
                }
            }
        }
    }

    #[test]
    fn sources_that_hold_a_voltage_obey_their_law_in_every_fault() {
        let mut numbers = Numbers(11);
        let (mut limited, mut free) = (0, 0);
        for round in 0..12 {
            let problem = network(&mut numbers, false, round % 2 == 1);
            let mut solver = LimitedFaultSolver::<DefaultLu>::new(&problem).unwrap();
            for kind in KINDS {
                for row in 0..problem.n_bus() {
                    let fault = solver.solve(kind, row, &LimitedOptions::default()).unwrap();
                    check(&problem, &fault);
                    limited += fault.sources.iter().filter(|s| s.limited).count();
                    free += fault.sources.iter().filter(|s| !s.limited).count();
                }
            }
        }
        // both sides of the kink are there
        assert!(limited > 100 && free > 100, "{limited} {free}");
    }

    #[test]
    fn sources_that_follow_the_voltage_obey_their_law_in_every_fault() {
        let mut numbers = Numbers(5);
        for round in 0..12 {
            let problem = network(&mut numbers, true, round % 2 == 1);
            let mut solver = LimitedFaultSolver::<DefaultLu>::new(&problem).unwrap();
            for kind in KINDS {
                for row in 0..problem.n_bus() {
                    let fault = solver.solve(kind, row, &LimitedOptions::default()).unwrap();
                    check(&problem, &fault);
                }
            }
        }
    }

    #[test]
    fn without_limits_the_network_is_that_of_machines() {
        let mut problem = network(&mut Numbers(3), false, false);
        for source in &mut problem.sources {
            source.limit = 1e6;
            source.before = Complex64::ZERO;
        }
        problem.before = vec![c(1.1, 0.0); 8];
        // the same network with the sources as impedances to earth
        let mut triplets = Vec::new();
        for col in 0..8 {
            for p in problem.y1.col_range(col) {
                triplets.push((problem.y1.row_idx()[p], col, problem.y1.values()[p]));
            }
        }
        for source in &problem.sources {
            triplets.push((source.row, source.row, admittances(&source.law)[0]));
        }
        let ybus = CscMatrix::from_triplets(8, 8, &triplets);
        let machines = FaultProblem {
            base_mva: 100.0,
            ybus,
            other_frequencies: Vec::new(),
            observed_at_other_frequencies: Vec::new(),
            voltage_factor: vec![1.1; 8],
            fault_impedance: problem.fault_impedance.clone(),
            current_sources: Vec::new(),
            observed: Vec::new(),
        };
        let rows: Vec<usize> = (0..8).collect();
        let reference = solve_faults::<DefaultLu>(&machines, &rows).unwrap();
        for fault in &reference.faults {
            let found = solved(&problem, FaultKind::ThreePhase, fault.row);
            assert!((found.i[1] - fault.from_voltage_source).norm() < 1e-10);
            assert_eq!(found.iterations, 0);
        }
    }

    #[test]
    fn the_slopes_of_the_laws_are_their_differences() {
        let mut numbers = Numbers(7);
        for round in 0..400 {
            let limit = numbers.between(0.2, 3.0);
            let law = if round % 2 == 0 {
                SourceLaw::VoltageBehindImpedance {
                    y1: c(0.02, 0.3).inv(),
                    y2: c(0.0, 0.5).inv(),
                }
            } else {
                SourceLaw::VoltageSupport {
                    reactive_current: numbers.between(-0.1, 0.1),
                    gain: 2.0,
                    support_below: 0.9,
                    active_power: numbers.between(-0.5, 0.5),
                    angle: if round % 4 == 1 {
                        AngleReference::Before
                    } else {
                        AngleReference::During
                    },
                    y2: if round % 8 < 4 {
                        Complex64::ZERO
                    } else {
                        c(0.0, 0.7).inv()
                    },
                }
            };
            let source = LimitedSource {
                row: 0,
                before: Complex64::ZERO,
                limit,
                blocks_below: 0.0,
                law,
            };
            let placed = Placed {
                source: &source,
                limit,
                before: Complex64::ONE,
                held: c(1.02, 0.1),
                direction: Complex64::from_polar(1.0, 0.1),
                turn: Complex64::from_polar(1.0, numbers.between(-3.0, 3.0)),
                balanced: false,
                blocked: false,
                out_of_step: false,
            };
            let mut v = [0.0; 4].map(|_| numbers.between(-0.8, 0.8));
            let at = |v: &[f64; 4]| placed.respond::<4>([c(v[0], v[1]), c(v[2], v[3])]);
            let here = at(&v);
            let h = 1e-6;
            for col in 0..4 {
                let old = v[col];
                v[col] = old + h;
                let up = at(&v);
                v[col] = old - h;
                let down = at(&v);
                v[col] = old;
                if up.limited != here.limited || down.limited != here.limited {
                    continue; // across a kink there is no one slope
                }
                for (row, got) in here.slope.iter().enumerate() {
                    let part = |r: &Response<4>| {
                        let i = r.i[row / 2];
                        if row % 2 == 0 { i.re } else { i.im }
                    };
                    let expected = (part(&up) - part(&down)) / (2.0 * h);
                    assert!(
                        (got[col] - expected).abs() < 1e-4 * (1.0 + expected.abs()),
                        "round {round}, {row} {col}: {} {expected}",
                        got[col]
                    );
                }
            }
        }
    }

    #[test]
    fn a_source_whose_voltage_is_too_low_stops() {
        // two converters at rows 0 and 1 of the island, a fault at row 1
        let mut problem = island(1.5, None);
        problem.sources[0].blocks_below = 0.05;
        let near = LimitedSource {
            row: 1,
            blocks_below: 0.5,
            ..problem.sources[0]
        };
        problem.sources.push(near);
        let fault = solved(&problem, FaultKind::ThreePhase, 1);
        assert!(fault.converged);
        // the one at the fault has no voltage; the other keeps 1.5 * 0.0825
        assert!(fault.sources[1].blocked && !fault.sources[0].blocked);
        assert_eq!(fault.sources[1].i, [Complex64::ZERO; 2]);
        assert!((fault.i[1].norm() - 1.5).abs() < 1e-9);
        // with a higher threshold that one stops too, and nothing is left
        problem.sources[0].blocks_below = 0.3;
        let fault = solved(&problem, FaultKind::ThreePhase, 1);
        assert!(fault.converged && fault.sources.iter().all(|s| s.blocked));
        assert!(fault.i[1].norm() < 1e-9);
    }

    #[test]
    fn next_to_no_power_is_next_to_no_active_current() {
        // a source that follows the voltage beside a grid, and a bolted fault
        // at its row: nothing is left of the voltage the power is divided by
        let own = |active_power, angle| SourceLaw::VoltageSupport {
            reactive_current: -0.1,
            gain: 0.0,
            support_below: 0.9,
            active_power,
            angle,
            y2: Complex64::ZERO,
        };
        let mut problem = island(1.5, None);
        problem.y1 = matrix(2, &[(0, 1, c(0.02, 0.08))], &[(1, c(0.0, -10.0))]);
        for angle in [AngleReference::Before, AngleReference::During] {
            // what rounding leaves of a power of zero, a thousandth of what
            // the limit allows, and as much as leaves nothing of it
            for (power, active) in [(0.0, 0.0), (3e-17, 3e-15), (1.5e-3, 0.15), (0.5, 1.4967)] {
                problem.sources[0].law = own(power, angle);
                problem.sources[0].before = c(power, 0.1);
                let fault = solved(&problem, FaultKind::ThreePhase, 0);
                assert!(fault.converged);
                let state = &fault.sources[0];
                assert!((state.i[0] - c(active, 0.1)).norm() < 1e-4, "{state:?}");
                assert_eq!(state.limited, power > 0.1);
            }
        }
    }

    #[test]
    fn an_island_whose_source_has_stopped_is_dead() {
        // nothing else holds its voltage: any would solve the equations, and
        // with next to no load a power flow that is off by 1e-9 leaves one;
        // nor is a source without any current one
        for (load, with_nothing) in [(0.0, false), (1e-3, false), (1e-3, true)] {
            let mut problem = island(1.5, Some(0.2));
            let there = [(1, c(load, 0.0))];
            problem.y1 = matrix(2, &[(0, 1, c(0.02, 0.08))], &there);
            problem.before[1] += 1e-9;
            problem.sources[0].before = c(load, 0.0);
            problem.sources[0].blocks_below = 0.9;
            if with_nothing {
                problem.sources.push(LimitedSource {
                    row: 1,
                    before: c(0.1, 0.0),
                    limit: 0.0,
                    blocks_below: 0.0,
                    law: SourceLaw::VoltageSupport {
                        reactive_current: 0.0,
                        gain: 0.0,
                        support_below: 0.0,
                        active_power: 0.0,
                        angle: AngleReference::Before,
                        y2: Complex64::ZERO,
                    },
                });
            }
            for kind in KINDS {
                for row in 0..2 {
                    let fault = solved(&problem, kind, row);
                    assert!(fault.converged && fault.sources[0].blocked, "{kind:?}");
                    assert_eq!(fault.i, [Complex64::ZERO; 3]);
                    assert!(fault.v.iter().flatten().all(|v| *v == Complex64::ZERO));
                }
            }
        }
    }

    #[test]
    fn no_voltage_is_above_what_the_currents_of_the_sources_can_make() {
        let mut numbers = Numbers(5);
        let mut nearest = 0.0_f64;
        for round in 0..12 {
            let mut problem = network(&mut numbers, round % 2 == 0, round % 3 == 0);
            for (kind, row) in KINDS
                .iter()
                .flat_map(|&kind| (0..8).map(move |k| (kind, k)))
            {
                let mut solver = LimitedFaultSolver::<DefaultLu>::new(&problem).unwrap();
                let seen = solver.seen(kind, row).unwrap();
                let bare = solver.reduced(&seen).bare().unwrap();
                let options = LimitedOptions::default();
                let fault = solver.solve(kind, row, &options).unwrap();
                let states: Vec<_> = seen.sources.iter().map(|&s| fault.sources[s]).collect();
                for (k, state) in states.iter().enumerate() {
                    let made = bare.per_current.chunks_exact(states.len()).nth(k).unwrap();
                    let made = made.iter().zip(&states).map(|(z, by)| z * by.largest);
                    let most = bare.open[k] + made.sum::<f64>();
                    assert!(state.v[0].norm() <= most * (1.0 + 1e-9), "{state:?} {most}");
                    nearest = nearest.max(state.v[0].norm() / most);
                }
            }
            // without any of them it is what the rest makes
            for source in &mut problem.sources {
                source.blocks_below = 10.0;
            }
            let mut solver = LimitedFaultSolver::<DefaultLu>::new(&problem).unwrap();
            for (kind, row) in KINDS
                .iter()
                .flat_map(|&kind| (0..8).map(move |k| (kind, k)))
            {
                let seen = solver.seen(kind, row).unwrap();
                let bare = solver.reduced(&seen).bare().unwrap();
                let fault = solver.solve(kind, row, &LimitedOptions::default()).unwrap();
                assert!(fault.converged && fault.if_one_stays.is_empty());
                for (&s, open) in seen.sources.iter().zip(&bare.open) {
                    assert!(fault.sources[s].blocked);
                    assert!((fault.sources[s].v[0].norm() - open).abs() < 1e-9);
                }
            }
        }
        // and the limit is not far away
        assert!(nearest > 0.9, "{nearest}");
    }

    #[test]
    fn a_part_without_the_fault_stays_as_it_was() {
        // two islands, each with its converter
        let mut problem = island(1.5, None);
        problem.y1 = matrix(4, &[(0, 1, c(0.02, 0.08)), (2, 3, c(0.02, 0.08))], &[]);
        problem.negative = no_rows(4);
        problem.zero = no_rows(4);
        problem.before = vec![Complex64::ONE; 4];
        problem.shift = vec![0.0; 4];
        problem.fault_impedance = vec![Complex64::ZERO; 4];
        problem.held = vec![false; 4];
        problem.sources.push(LimitedSource {
            row: 2,
            before: c(0.1, 0.0),
            ..problem.sources[0]
        });
        let fault = solved(&problem, FaultKind::ThreePhase, 1);
        assert!(fault.converged && fault.sources[0].limited);
        assert_eq!(fault.sources[1].i, [c(0.1, 0.0), Complex64::ZERO]);
        assert!((fault.v[1][3] - 1.0).norm() < 1e-12);
        // also if there is no voltage left in the part with the fault
        problem.sources[0].blocks_below = 0.5;
        let fault = solved(&problem, FaultKind::ThreePhase, 1);
        assert!(fault.converged && fault.sources[0].blocked);
        assert_eq!(fault.v[1][..2], [Complex64::ZERO; 2]);
        assert!((fault.v[1][3] - 1.0).norm() < 1e-12);
        assert_eq!(fault.sources[1].i, [c(0.1, 0.0), Complex64::ZERO]);
    }

    #[test]
    fn a_source_that_keeps_its_angle_to_the_voltage_may_have_no_place_to_go() {
        // One converter that feeds in the reactive current q at right
        // angles to the voltage at its row, behind z = r + jx from a
        // machine that is at v0. With the voltage along the real axis
        // v = v0 e^-ja + q (x - jr), so that v0 sin a = -q r: there is an
        // angle only for v0 >= q r, and then v = q x + sqrt(v0^2 - q^2 r^2).
        let mut numbers = Numbers(17);
        let mut without = 0;
        for _ in 0..150 {
            let z = c(numbers.between(0.05, 0.8), numbers.between(0.05, 0.8));
            let (v0, q) = (numbers.between(0.05, 1.0), numbers.between(0.2, 1.5));
            let machine = c(0.0, 1e-6);
            let problem = LimitedFaultProblem {
                base_mva: 100.0,
                y1: matrix(2, &[(0, 1, z)], &[(1, machine.inv())]),
                negative: no_rows(2),
                zero: no_rows(2),
                before: vec![c(v0, 0.0); 2],
                shift: vec![0.0; 2],
                fault_impedance: vec![Complex64::ZERO; 2],
                sources: vec![LimitedSource {
                    row: 0,
                    before: Complex64::ZERO,
                    limit: q,
                    blocks_below: 0.0,
                    law: SourceLaw::VoltageSupport {
                        reactive_current: q,
                        gain: 0.0,
                        support_below: 0.9,
                        active_power: 0.0,
                        angle: AngleReference::During,
                        y2: Complex64::ZERO,
                    },
                }],
                held: vec![true; 2],
            };
            // a fault that draws nothing: the converter meets the machine alone
            let fault = solved(&problem, FaultKind::LineToLine, 1);
            let left = v0 * v0 - (q * z.re).powi(2);
            if left > 1e-3 {
                assert!(fault.converged, "{z} {v0} {q}");
                let v = q * z.im + left.sqrt();
                assert!((fault.sources[0].v[0].norm() - v).abs() < 1e-5);
            } else if left < -1e-3 {
                assert!(!fault.converged, "{z} {v0} {q}");
                without += 1;
            }
        }
        assert!(without > 15, "{without}");
    }

    /// The current of a source that follows the voltage, with no
    /// negative-sequence voltage at it.
    fn follows(source: &LimitedSource, before: Complex64, v: Complex64) -> Complex64 {
        let SourceLaw::VoltageSupport {
            reactive_current,
            gain,
            support_below,
            active_power,
            angle,
            ..
        } = source.law
        else {
            panic!("another law")
        };
        let (k, u) = (source.limit, v.norm());
        let along = match angle {
            AngleReference::During => v / u,
            AngleReference::Before => before / before.norm(),
        };
        let q = (reactive_current + gain * (support_below - u).max(0.0)).clamp(-k, k);
        let room = (k * k - q * q).max(0.0).sqrt();
        let active = (active_power.abs() / u.max(0.01)).min(room);
        c(active.copysign(active_power), -q) * along
    }

    /// The voltages of all states of one source that follows the voltage,
    /// behind the voltage `vth` and the impedance `z`: for the magnitude of
    /// its voltage there is one equation, whose solutions are looked for on a
    /// grid.
    fn all_states(
        source: &LimitedSource,
        before: Complex64,
        vth: Complex64,
        z: Complex64,
    ) -> Vec<Complex64> {
        let during = matches!(
            source.law,
            SourceLaw::VoltageSupport {
                angle: AngleReference::During,
                ..
            }
        );
        // the voltage that a magnitude leads to, and what is left over
        let state = |u: f64| {
            if during {
                let v = u - z * follows(source, before, c(u, 0.0));
                (vth * u / v, v.norm() - vth.norm())
            } else {
                let v = vth + z * follows(source, before, c(u, 0.0));
                (v, v.norm() - u)
            }
        };
        let at = |n: u32| 1e-4 + 1.3e-3 * f64::from(n);
        let mut states = Vec::new();
        for n in 0..1500 {
            let (mut low, mut high) = (at(n), at(n + 1));
            let sign = state(low).1;
            if sign * state(high).1 > 0.0 {
                continue;
            }
            for _ in 0..60 {
                let mid = 0.5 * (low + high);
                if state(mid).1 * sign > 0.0 {
                    low = mid
                } else {
                    high = mid
                }
            }
            // a change of the sign, and not a step
            let (v, left) = state(low);
            if left.abs() < 1e-7 {
                states.push(v);
            }
        }
        states
    }

    /// A converter behind two lines, with a three-phase fault between them:
    /// of the states it can be in the one is found that is nearest to the
    /// voltage before the fault, and none only if there is none.
    #[test]
    fn of_all_states_of_a_source_that_follows_the_nearest_is_found() {
        // numbers among which both angles have faults with several states
        let mut numbers = Numbers(31);
        for angle in [AngleReference::During, AngleReference::Before] {
            // faults without a state and with several that can be held, and
            // how many of the latter were reported as such
            let (mut done, mut without, mut several, mut reported) = (0, 0, 0, 0);
            let mut stopped = 0;
            while done < 400 {
                let mut line = || c(numbers.between(0.0, 0.35), numbers.between(0.0, 0.35)) + 0.001;
                let (z1, z2) = (line(), line());
                let i0 = c(numbers.between(0.1, 0.9), numbers.between(-0.1, 0.6));
                let limit = numbers.between(1.0, 1.2);
                let v1 = Complex64::ONE + z1 * i0;
                let v0 = v1 + z2 * i0;
                if i0.norm() > limit || !(0.95..1.08).contains(&v0.norm()) {
                    continue;
                }
                let own = i0 * v0.conj() / v0.norm();
                let r = 0.0125 * 2.0_f64.powf(numbers.between(0.0, 6.0));
                // half of the first line is the impedance of the grid
                let half = 0.5 * z1;
                let problem = LimitedFaultProblem {
                    base_mva: 100.0,
                    y1: matrix(3, &[(0, 1, z2), (1, 2, half)], &[(2, half.inv())]),
                    negative: no_rows(3),
                    zero: no_rows(3),
                    before: vec![v0, v1, 1.0 + half * i0],
                    shift: vec![0.0; 3],
                    fault_impedance: vec![c(r, 0.0); 3],
                    sources: vec![LimitedSource {
                        row: 0,
                        before: i0,
                        limit,
                        blocks_below: 0.0,
                        law: SourceLaw::VoltageSupport {
                            reactive_current: -own.im,
                            gain: numbers.between(2.0, 10.0),
                            support_below: 0.9_f64.min(v0.norm()),
                            active_power: own.re * v0.norm(),
                            angle,
                            y2: Complex64::ZERO,
                        },
                    }],
                    held: vec![true; 3],
                };
                let (vth, beside) = (r / (r + z1), z1 * r / (z1 + r));
                let source = &problem.sources[0];
                let states = all_states(source, v0, vth, z2 + beside);
                let fault = solved(&problem, FaultKind::ThreePhase, 1);
                done += 1;
                if fault.converged {
                    check(&problem, &fault);
                }
                // what is said of others is true of them
                for other in &fault.others {
                    let i = (other[1] * r - vth) / beside;
                    let v = vth + (z2 + beside) * i;
                    assert!((follows(source, v0, v) - i).norm() < 1e-6, "{fault:?}");
                    assert!((v - fault.sources[0].v[0]).norm() > 1e-6);
                }
                // If the source stops at a voltage between that of the state
                // taken and one below, the latter is not where the network
                // ends: what counts is the current without the source.
                let at =
                    |i: &[Complex64; 3]| (vth + (z2 + beside) * (i[1] * r - vth) / beside).norm();
                let taken = fault.sources[0].v[0].norm();
                let lower = fault.others.iter().map(at).filter(|&v| v < taken);
                let (lower, highest) = lower.fold((0, 0.0_f64), |(n, v), w| (n + 1, v.max(w)));
                if lower > 0 {
                    stopped += 1;
                    let mut problem = problem.clone();
                    problem.sources[0].blocks_below = 0.5 * (highest + taken);
                    let stops = solved(&problem, FaultKind::ThreePhase, 1);
                    assert!((stops.i[1] - fault.i[1]).norm() < 1e-9 && !stops.sources[0].blocked);
                    assert_eq!(stops.others.len(), fault.others.len() - lower + 1);
                    let without = (r + z1).inv();
                    let named = |i: &[Complex64; 3]| (i[1] - without).norm() < 1e-9;
                    assert_eq!(stops.others.iter().filter(|i| named(i)).count(), 1);
                }
                // two states next to each other can lie between two points of
                // the grid
                assert!(fault.converged || states.is_empty(), "{states:?}");
                without += usize::from(!fault.converged);
                let away = |v: Complex64| (v.norm() - v0.norm()).abs();
                if let Some(nearest) = states.iter().map(|&v| away(v)).reduce(f64::min) {
                    let found = fault.sources[0].v[0];
                    assert!(away(found) < nearest + 1e-6, "{states:?} {found}");
                }
                // of three or four in a row every other one can be held
                several += usize::from(states.len() > 2);
                reported += usize::from(states.len() > 2 && !fault.others.is_empty());
            }
            assert!(reported * 10 >= several * 9, "{several} {reported}");
            assert!(stopped > 0, "{angle:?}");
            match angle {
                AngleReference::During => assert!(without > 50 && several > 10),
                AngleReference::Before => assert!(without == 0 && several > 0),
            }
        }
    }

    /// A network of a few long lines with up to four sources, at the state
    /// it is in before the fault: beside a grid, or as an island in which the
    /// first source holds the voltage. `forming` and `during` are the shares
    /// of the sources that hold a voltage, and of those that follow it with
    /// the angle of the voltage during the fault.
    fn weak_network(
        numbers: &mut Numbers,
        island: bool,
        forming: f64,
        during: f64,
    ) -> LimitedFaultProblem {
        let n = 3 + numbers.below(5);
        let mut branches = Vec::new();
        let mut earth = Vec::new();
        for row in 0..n {
            if row > 0 {
                let z = c(numbers.between(0.0, 0.25), numbers.between(0.01, 0.25));
                branches.push((numbers.below(row), row, z));
            }
            // a load, a cable
            if numbers.next() < 0.5 {
                let y = c(numbers.between(0.0, 0.5), -numbers.between(0.0, 0.2));
                earth.push((row, y));
            }
            if numbers.next() < 0.3 {
                earth.push((row, c(0.0, numbers.between(0.0, 0.15))));
            }
        }
        let sources: Vec<LimitedSource> = (0..1 + numbers.below(4))
            .map(|k| {
                let first = island && k == 0;
                let size = numbers.between(0.2, 1.5);
                let mut y = |low, high| c(0.0, numbers.between(low, high)).inv() * size;
                let (y1, y2) = (y(0.05, 0.3), y(0.2, 1.0));
                let y2 = if numbers.next() < 0.5 {
                    y2
                } else {
                    Complex64::ZERO
                };
                let law = if first || numbers.next() < forming {
                    SourceLaw::VoltageBehindImpedance { y1, y2 }
                } else {
                    SourceLaw::VoltageSupport {
                        reactive_current: 0.0,
                        gain: numbers.between(0.0, 10.0) * size,
                        support_below: 0.9,
                        active_power: 0.0,
                        angle: if numbers.next() < during {
                            AngleReference::During
                        } else {
                            AngleReference::Before
                        },
                        y2,
                    }
                };
                LimitedSource {
                    row: if first { 0 } else { numbers.below(n) },
                    before: c(numbers.between(0.0, 0.9), numbers.between(-0.3, 0.3)) * size,
                    limit: numbers.between(1.0, 1.4) * size,
                    blocks_below: 0.0,
                    law,
                }
            })
            .collect();
        let grid = c(numbers.between(0.0, 0.05), numbers.between(0.01, 0.3)).inv();
        at_its_state(
            numbers,
            &branches,
            earth,
            (!island).then_some(grid),
            sources,
        )
    }

    /// An island of short cables with capacitors and little load, and two to
    /// four sources, of which the first holds the voltage.
    fn compensated_island(numbers: &mut Numbers, forming: f64) -> LimitedFaultProblem {
        let n = 2 + numbers.below(3);
        let (mut branches, mut earth) = (Vec::new(), Vec::new());
        for row in 0..n {
            if row > 0 {
                // of 10 kV, per unit of 10 MVA
                let (from, km) = (numbers.below(row), numbers.between(1.0, 20.0));
                branches.push((from, row, c(0.012, 0.012) * km));
                let half = c(0.0, 0.0004 * km);
                earth.extend([(from, half), (row, half)]);
            }
            if numbers.next() < 0.5 {
                earth.push((row, c(numbers.between(0.0, 0.45).powi(2), 0.0)));
            }
            if numbers.next() < 0.5 {
                earth.push((row, c(0.0, numbers.between(0.0, 1.0))));
            }
        }
        let sources = (0..2 + numbers.below(3)).map(|k| {
            let size = [0.1, 0.2, 0.5, 1.0][numbers.below(4)];
            let y1 = c(0.0, numbers.between(0.1, 0.2)).inv() * size;
            let mut y2 = c(0.0, numbers.between(0.1, 0.3)).inv() * size;
            if numbers.next() < 0.5 {
                y2 = Complex64::ZERO;
            }
            let law = if k == 0 || numbers.next() < forming {
                SourceLaw::VoltageBehindImpedance { y1, y2 }
            } else {
                SourceLaw::VoltageSupport {
                    reactive_current: 0.0,
                    gain: numbers.between(0.0, 6.0) * size,
                    support_below: 0.9,
                    active_power: 0.0,
                    angle: AngleReference::Before,
                    y2,
                }
            };
            LimitedSource {
                row: if k == 0 { 0 } else { numbers.below(n) },
                before: c(numbers.between(0.0, 0.5), 0.0) * size,
                limit: numbers.between(1.1, 1.5) * size,
                blocks_below: 0.0,
                law,
            }
        });
        let sources = sources.collect();
        at_its_state(numbers, &branches, earth, None, sources)
    }

    /// A network with what its sources need of the state before the fault, for
    /// the currents given and one per unit held at row 0: by a grid, or by the
    /// first source, which then feeds in what the others leave.
    fn at_its_state(
        numbers: &mut Numbers,
        branches: &[(usize, usize, Complex64)],
        mut earth: Vec<(usize, Complex64)>,
        grid: Option<Complex64>,
        mut sources: Vec<LimitedSource>,
    ) -> LimitedFaultProblem {
        let n = branches.len() + 1;
        let holding = grid.unwrap_or(c(1e6, 0.0));
        let mut held = earth.clone();
        held.push((0, holding));
        let held = matrix(n, branches, &held);
        let mut network = Factorized::<DefaultLu>::new(&held, 100.0).unwrap();
        let mut before: Vec<Complex64> = network.column(0).unwrap();
        before.iter_mut().for_each(|v| *v *= holding);
        for source in &sources[usize::from(grid.is_none())..] {
            for (v, z) in before.iter_mut().zip(network.column(source.row).unwrap()) {
                *v += z * source.before;
            }
        }
        if let Some(grid) = grid {
            earth.push((0, grid));
        } else {
            let others = sources[1..].iter().filter(|source| source.row == 0);
            let others: Complex64 = others.map(|source| source.before).sum();
            let mut into = vec![Complex64::ZERO; n];
            matrix(n, branches, &earth).mul_vec_into(&before, &mut into);
            sources[0].before = into[0] - others;
        }
        for source in &mut sources {
            let v = before[source.row];
            let own = source.before * v.conj() / v.norm();
            source.limit = source.limit.max(1.05 * own.norm());
            if let SourceLaw::VoltageSupport {
                reactive_current,
                support_below,
                active_power,
                ..
            } = &mut source.law
            {
                *reactive_current = -own.im;
                *active_power = own.re * v.norm();
                *support_below = support_below.min(v.norm());
            }
        }
        let y1 = matrix(n, branches, &earth);
        let zero: Vec<_> = branches.iter().map(|&(f, t, z)| (f, t, z * 3.0)).collect();
        let neutral = c(numbers.between(0.0, 2.0), 0.1).inv();
        LimitedFaultProblem {
            base_mva: 100.0,
            negative: all_rows(y1.clone()),
            y1,
            zero: all_rows(matrix(n, &zero, &[(0, neutral)])),
            before,
            shift: vec![0.0; n],
            fault_impedance: (0..n)
                .map(|_| c(numbers.between(0.0, 1.0).powi(3), 0.0))
                .collect(),
            sources,
            held: vec![grid.is_some(); n],
        }
    }

    /// Networks with several sources: beside a grid and as islands, with
    /// sources of either kind.
    const FAMILIES: [fn(&mut Numbers) -> LimitedFaultProblem; 6] = [
        |numbers| weak_network(numbers, false, 0.0, 1.0),
        |numbers| weak_network(numbers, false, 0.5, 0.5),
        |numbers| weak_network(numbers, true, 0.5, 0.0),
        |numbers| weak_network(numbers, true, 1.0, 0.0),
        |numbers| compensated_island(numbers, 0.4),
        |numbers| compensated_island(numbers, 1.0),
    ];

    /// The states that could be held which Newton iterations lead to from
    /// random voltages, and from where these settle: how far each is from the
    /// voltages before the fault.
    fn from_random_voltages(reduced: &Reduced, numbers: &mut Numbers, times: usize) -> Vec<f64> {
        let mut search = Search {
            reduced,
            options: &LimitedOptions::default(),
            states: Vec::new(),
            signs: Vec::new(),
            nowhere: None,
            iterations: 0,
        };
        for _ in 0..times {
            let common = numbers.between(0.0, 1.3);
            let mut any = |source: &Placed| {
                let size = common * numbers.between(0.7, 1.0);
                let turned =
                    source.direction * Complex64::from_polar(size, numbers.between(-1.5, 1.5));
                let negative = numbers.between(0.0, 0.7);
                let negative = Complex64::from_polar(negative, numbers.between(-3.2, 3.2));
                [turned, negative]
            };
            let v: Vec<_> = reduced.sources.iter().map(&mut any).collect();
            search.begin_at(v.clone());
            search.begin_settled(v, Settling::Together);
        }
        let held = |state: &&State| !reduced.is_absurd(state) && reduced.sign(state) > 0.0;
        let held = search.states.iter().filter(held);
        held.map(|state| reduced.away(state)).collect()
    }

    /// The same for several sources of either kind and every kind of fault,
    /// with what Newton iterations find from many random voltages in place of
    /// all states.
    #[test]
    fn of_the_states_of_several_sources_the_nearest_is_found() {
        let mut numbers = Numbers(44);
        for network in FAMILIES {
            let mut done = 0;
            while done < 60 {
                let problem = network(&mut numbers);
                let usual = |v: &Complex64| (0.9..1.12).contains(&v.norm());
                if !problem.before.iter().all(usual) {
                    continue;
                }
                let Ok(mut solver) = LimitedFaultSolver::<DefaultLu>::new(&problem) else {
                    continue;
                };
                for kind in KINDS {
                    done += 1;
                    let row = numbers.below(problem.n_bus());
                    let options = LimitedOptions::default();
                    let fault = solver.solve(kind, row, &options).unwrap();
                    if fault.converged {
                        check(&problem, &fault);
                    }
                    let seen = solver.seen(kind, row).unwrap();
                    let reduced = solver.reduced(&seen);
                    if reduced.stays_linear() {
                        continue;
                    }
                    let held = from_random_voltages(&reduced, &mut numbers, 10);
                    if let Some(nearest) = held.into_iter().reduce(f64::min) {
                        let v = seen.sources.iter().map(|&s| fault.sources[s].v).collect();
                        let found = reduced.away(&State { v, mismatch: 0.0 });
                        assert!(fault.converged && found < nearest + 1e-6, "{fault:?}");
                    }
                }
            }
        }
    }

    /// Faults picked from 73,658 because one part of the search alone leads
    /// to the state that is wanted, or to another one that could be held.
    #[test]
    fn no_part_of_the_search_is_to_spare() {
        for (family, seed, kind, row) in [
            // the network settles from above, slowly enough
            (0, 92, 3, 0),
            // from the limit of the sources that follow the voltage
            (0, 1253, 3, 0),
            // the limits come into force one after the other
            (4, 400, 2, 1),
            // from below, and with voltages of the negative sequence in the
            // direction of those of the linear network and in others
            (4, 1320, 1, 0),
            // two states are only a few thousandths apart
            (4, 1294, 1, 2),
            // from angles far from those before the fault
            (4, 266, 1, 2),
            // a whole step of Newton's method goes too far
            (5, 1366, 1, 0),
            // a state is missing until there is one that is not absurd
            (5, 1466, 3, 1),
            // or as long as the signs do not add up to one
            (4, 1366, 2, 0),
            // the voltages nearest to those before the fault are absurd
            (5, 245, 2, 1),
            // two attempts end in the same state
            (4, 1822, 2, 1),
            // there is no certificate that says there is one state only, in a
            // network without a negative sequence and in one with it
            (5, 1569, 0, 0),
            (5, 17, 2, 2),
            // the linear network is nearly a state
            (4, 555, 1, 0),
        ] {
            let problem = FAMILIES[family](&mut Numbers(seed));
            let mut solver = LimitedFaultSolver::<DefaultLu>::new(&problem).unwrap();
            let options = LimitedOptions::default();
            let fault = solver.solve(KINDS[kind], row, &options).unwrap();
            assert!(fault.converged, "{family} {seed}");
            check(&problem, &fault);
            let seen = solver.seen(KINDS[kind], row).unwrap();
            let reduced = solver.reduced(&seen);
            let held = from_random_voltages(&reduced, &mut Numbers(seed), 400);
            let v = seen.sources.iter().map(|&s| fault.sources[s].v).collect();
            let found = reduced.away(&State { v, mismatch: 0.0 });
            let nearest = held.iter().copied().reduce(f64::min).unwrap();
            assert!((found - nearest).abs() < 1e-6, "{family} {seed}: {held:?}");
            assert_eq!(fault.others.len() + 1, held.len(), "{family} {seed}");
        }
    }

    /// Sources that follow the voltage, left alone by those that held one.
    /// The beginnings for networks in which something holds the voltages lead
    /// nowhere in these faults, though there is a state.
    #[test]
    fn where_the_chosen_beginnings_lead_nowhere_random_ones_do() {
        for (family, seed, kind, row) in [
            (2, 6706631750670683464, 0, 0),
            (2, 16629933498518391097, 1, 0),
            (4, 15554355177188137078, 2, 1),
            (4, 16030303502210395457, 1, 1),
        ] {
            let mut problem = FAMILIES[family](&mut Numbers(seed));
            for (k, source) in problem.sources.iter_mut().enumerate() {
                match &mut source.law {
                    SourceLaw::VoltageBehindImpedance { .. } => source.blocks_below = 100.0,
                    SourceLaw::VoltageSupport { angle, .. } if k % 2 == 1 => {
                        *angle = AngleReference::During;
                    }
                    SourceLaw::VoltageSupport { .. } => {}
                }
            }
            let mut solver = LimitedFaultSolver::<DefaultLu>::new(&problem).unwrap();
            let options = LimitedOptions::default();
            let fault = solver.solve(KINDS[kind], row, &options).unwrap();
            assert!(fault.converged, "{family} {seed}");
            check(&problem, &fault);
        }
    }

    /// A capacitance that takes nearly all the reactance of a source gives
    /// makes every step of the settling many times larger than the one
    /// before, until the numbers end.
    #[test]
    fn near_a_resonance_what_is_found_is_a_state() {
        let mut found = 0;
        for nearly in [0.9, 0.99, 0.999, 0.9999, 1.0001, 1.001, 1.01, 1.1] {
            for r in [0.0, 0.1, 1.0, 10.0, 1e3] {
                for (row, limit) in [(0, 1.2), (1, 1.2), (1, 0.2)] {
                    let mut problem = island(limit, None);
                    let charging = [(0, c(0.0, 10.0 * nearly))];
                    problem.y1 = matrix(2, &[(0, 1, c(0.02, 0.08))], &charging);
                    problem.fault_impedance = vec![c(r, 0.0); 2];
                    let fault = solved(&problem, FaultKind::ThreePhase, row);
                    if fault.converged {
                        check(&problem, &fault);
                        found += 1;
                    }
                }
            }
        }
        assert!(found > 60, "{found}");
    }

    #[test]
    fn a_problem_that_is_not_well_formed_is_an_error() {
        let good = island(1.5, Some(0.2));
        let make = |problem: &LimitedFaultProblem| {
            LimitedFaultSolver::<DefaultLu>::new(problem)
                .map(|_| ())
                .unwrap_err()
        };
        let mut bad = good.clone();
        bad.shift.pop();
        assert_eq!(make(&bad), FaultError::Shape);
        let mut bad = good.clone();
        bad.sources[0].row = 2;
        assert_eq!(make(&bad), FaultError::NoSuchRow { row: 2 });
        let mut bad = good.clone();
        bad.sources[0].limit = f64::NAN;
        assert_eq!(make(&bad), FaultError::NonFinite { field: "sources" });
        // feeds into a sequence that has no row for it
        let mut bad = good.clone();
        bad.negative = no_rows(2);
        assert_eq!(make(&bad), FaultError::Shape);
        // nothing holds the voltage
        let mut bad = good.clone();
        bad.sources.clear();
        assert!(matches!(make(&bad), FaultError::Singular(_)));
        // a sequence that is said to have a way back and has none: the row
        // named is one of the problem, not of the matrix
        let mut bad = good.clone();
        bad.zero = sequence(matrix(1, &[], &[]), vec![None, Some(0)]);
        assert_eq!(
            make(&bad),
            FaultError::Singular(LinearError::Singular { column: Some(1) })
        );
        let mut solver = LimitedFaultSolver::<DefaultLu>::new(&good).unwrap();
        assert_eq!(
            solver
                .solve(FaultKind::ThreePhase, 9, &LimitedOptions::default())
                .unwrap_err(),
            FaultError::NoSuchRow { row: 9 }
        );
    }
}

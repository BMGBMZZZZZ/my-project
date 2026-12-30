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
//! which the slope on either side is taken, with a line search and, where
//! that does not get through, a continuation from the linear solution.
//!
//! **What is certain about the solution.** For a three-phase fault, sources
//! that hold a voltage behind a reactance, and a passive network, the
//! limited currents are the solution of a strongly monotone problem: there
//! is one, and only one. A source that follows the voltage with its angle
//! referred to the voltage before the fault feeds in a bounded current that
//! changes continuously with the voltage: there is a solution. One whose
//! angle is that of the voltage during the fault need not have any: near a
//! fault the network cannot take a current of the wanted angle at any
//! voltage, which is how such a converter loses synchronism. A fault for
//! which no solution was found is reported as such
//! ([`LimitedFault::converged`]), never by its last iterate.

use perunit_numeric::{
    AngleReference, Complex64, CscMatrix, FaultKind, LimitedFault, LimitedFaultProblem,
    LimitedSource, SequenceMatrix, SourceLaw, SourceState,
};

use crate::fault::{ComplexLu, FaultError, inverse_sum, singular_in_part, zero_sequence_lu};
use crate::linear::SparseLu;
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
    positive: ComplexLu<L>,
    negative: Option<ComplexLu<L>>,
    zero: Option<ComplexLu<L>>,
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
    /// The voltage held behind the impedance, for a source that does.
    held: Complex64,
    /// Direction of the voltage before the fault.
    direction: Complex64,
    /// The angle its positive sequence is turned by, against the fault.
    turn: Complex64,
    blocked: bool,
}

/// Currents of a source and how they change with its voltages: rows are
/// the real and imaginary parts of the positive- and the negative-sequence
/// current, columns those of the voltages.
struct Response {
    i: [Complex64; 2],
    slope: [[f64; 4]; 4],
    largest: f64,
    limited: bool,
}

const A: Complex64 = Complex64::new(-0.5, 0.866_025_403_784_438_6);

/// The admittances of a source in the linear network.
fn admittances(law: &SourceLaw) -> [Complex64; 2] {
    match *law {
        SourceLaw::VoltageBehindImpedance { y1, y2 } => [y1, y2],
        SourceLaw::VoltageSupport { y2, .. } => [Complex64::ZERO, y2],
    }
}

impl Placed<'_> {
    /// Whether the angle of its current is one to the voltage during the
    /// fault.
    fn keeps_its_angle(&self) -> bool {
        matches!(
            self.source.law,
            SourceLaw::VoltageSupport {
                angle: AngleReference::During,
                ..
            }
        )
    }

    /// The currents of the three lines of a positive- and a
    /// negative-sequence one, but for the angle that all of them share.
    fn lines(&self, i1: Phasor, i2: Phasor) -> [Phasor; 3] {
        let (i1, i2) = (i1 * self.turn, i2 * self.turn.conj());
        [i1 + i2, i1 * A.conj() + i2 * A, i1 * A + i2 * A.conj()]
    }

    /// The largest line current.
    fn largest(&self, i1: Phasor, i2: Phasor) -> Real {
        let [a, b, c] = self.lines(i1, i2).map(Phasor::norm);
        let more = |a: Real, b: Real| if b.x > a.x { b } else { a };
        more(more(a, b), c)
    }

    /// How much positive-sequence current in the direction `along`, which
    /// has the magnitude one, fits beside the given ones before a line is
    /// at the limit. With `rounding` above zero the corner where the others
    /// leave no room is rounded by that current: at the corner itself the
    /// room has no finite slope.
    fn room(&self, i1: Phasor, i2: Phasor, along: Phasor, rounding: f64) -> Real {
        let none = Phasor::constant(Complex64::ZERO);
        let limit = Real::constant(self.source.limit * self.source.limit);
        // A line at the limit leaves nothing, and not the root of the
        // rounding of its current, which is eight digits larger.
        let nothing = 16.0 * f64::EPSILON * limit.x;
        let rounding = Real::constant(rounding * rounding);
        self.lines(i1, i2)
            .into_iter()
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
                let square = inside * inside + rounding;
                inside.abs() - inside + (square + left).sqrt() - square.sqrt()
            })
            .fold(Real::constant(f64::INFINITY), |least, room| {
                if room.x < least.x { room } else { least }
            })
    }

    /// The currents at given voltages; for `soften` see [`Self::room`], it
    /// is a share of the limit.
    fn respond(&self, v: [Complex64; 2], soften: f64) -> Response {
        if self.blocked {
            return Response {
                i: [Complex64::ZERO; 2],
                slope: [[0.0; 4]; 4],
                largest: 0.0,
                limited: false,
            };
        }
        let limit = self.source.limit;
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
                    let room = self.room(i1, i2, along, soften * limit);
                    let active = if asked < room.x * size.x {
                        size.recip() * asked
                    } else {
                        limited = true;
                        room
                    };
                    i1 = i1 + along * active;
                }
                (i1, i2, limited)
            }
        };
        let mut slope = [[0.0; 4]; 4];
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

    /// The currents, both smaller by one factor if a line would carry more
    /// than the limit; and whether they are.
    fn within_the_limit(&self, i1: Phasor, i2: Phasor) -> (Phasor, Phasor, bool) {
        let largest = self.largest(i1, i2);
        if largest.x <= self.source.limit {
            return (i1, i2, false);
        }
        let share = largest.recip() * self.source.limit;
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

/// Solves `a x = b` for a dense matrix in rows, in place; `false` if it is
/// singular.
fn solve_dense(a: &mut [f64], b: &mut [f64]) -> bool {
    let n = b.len();
    let scale = a.iter().fold(0.0_f64, |m, v| m.max(v.abs()));
    if !scale.is_finite() {
        return false;
    }
    for k in 0..n {
        let (pivot, size) = (k..n)
            .map(|row| (row, a[row * n + k].abs()))
            .fold((k, -1.0), |best, at| if at.1 > best.1 { at } else { best });
        if size.is_nan() || size <= scale * 1e-14 {
            return false;
        }
        if pivot != k {
            for col in 0..n {
                a.swap(k * n + col, pivot * n + col);
            }
            b.swap(k, pivot);
        }
        let (above, below) = a.split_at_mut((k + 1) * n);
        let pivot_row = &above[k * n..];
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
    b.iter().all(|x| x.is_finite())
}

/// The part of the network every row is in, as the smallest row of it.
fn parts(y: &CscMatrix<Complex64>) -> Vec<usize> {
    let n = y.ncols();
    let mut part: Vec<usize> = (0..n).collect();
    fn find(part: &mut [usize], mut x: usize) -> usize {
        while part[x] != x {
            part[x] = part[part[x]];
            x = part[x];
        }
        x
    }
    for col in 0..n {
        for p in y.col_range(col) {
            let row = y.row_idx()[p];
            if row != col && y.values()[p] != Complex64::ZERO {
                let (a, b) = (find(&mut part, row), find(&mut part, col));
                part[a.max(b)] = a.min(b);
            }
        }
    }
    (0..n).map(|row| find(&mut part, row)).collect()
}

/// The dense system of one fault.
struct Reduced<'a> {
    sources: Vec<Placed<'a>>,
    /// Whether the negative sequence at the sources is part of it.
    coupled: bool,
    /// The voltages at the sources with every source as in the linear
    /// network.
    linear: Vec<[Complex64; 2]>,
    /// What a current at a source, on top of that, does to the voltages at
    /// another: rows by sequence, per pair of sources.
    transfer: Vec<[[Complex64; 2]; 2]>,
}

impl Reduced<'_> {
    fn per_source(&self) -> usize {
        if self.coupled { 4 } else { 2 }
    }

    /// The currents on top of the linear network, for given voltages, and
    /// their slopes.
    fn extra(&self, v: &[[Complex64; 2]], soften: f64) -> Vec<([Complex64; 2], [[f64; 4]; 4])> {
        self.sources
            .iter()
            .zip(v)
            .map(|(source, &v)| {
                let mut response = source.respond(v, soften);
                let [y1, y2] = admittances(&source.source.law);
                let base = match source.source.law {
                    SourceLaw::VoltageBehindImpedance { .. } => {
                        [y1 * (source.held - v[0]), -y2 * v[1]]
                    }
                    SourceLaw::VoltageSupport { .. } => [source.source.before, -y2 * v[1]],
                };
                for (k, y) in [y1, y2].into_iter().enumerate() {
                    // minus the slope of the linear part, which is -y
                    response.slope[2 * k][2 * k] += y.re;
                    response.slope[2 * k][2 * k + 1] -= y.im;
                    response.slope[2 * k + 1][2 * k] += y.im;
                    response.slope[2 * k + 1][2 * k + 1] += y.re;
                }
                let extra = [response.i[0] - base[0], response.i[1] - base[1]];
                (extra, response.slope)
            })
            .collect()
    }

    /// How far `v` is from the voltages that the currents following from
    /// it give.
    fn mismatch(&self, v: &[[Complex64; 2]], extra: &[[Complex64; 2]]) -> Vec<[Complex64; 2]> {
        let m = self.sources.len();
        (0..m)
            .map(|row| {
                let mut out = [
                    v[row][0] - self.linear[row][0],
                    v[row][1] - self.linear[row][1],
                ];
                for (col, extra) in extra.iter().enumerate() {
                    let w = &self.transfer[row * m + col];
                    for (out, w) in out.iter_mut().zip(w) {
                        *out -= w[0] * extra[0] + w[1] * extra[1];
                    }
                }
                if !self.coupled {
                    out[1] = Complex64::ZERO;
                }
                out
            })
            .collect()
    }

    /// One Newton iteration after the other, from `v`. Returns how many,
    /// the largest mismatch and whether it is within tolerance.
    fn iterate(
        &self,
        v: &mut Vec<[Complex64; 2]>,
        soften: f64,
        tolerance: f64,
        max_iterations: usize,
    ) -> (usize, f64, bool) {
        let m = self.sources.len();
        let k = self.per_source();
        let n = k * m;
        let size = |mismatch: &[[Complex64; 2]]| {
            mismatch
                .iter()
                .flatten()
                .fold(0.0_f64, |worst, z| worst.max(z.norm()))
        };
        let square = |mismatch: &[[Complex64; 2]]| -> f64 {
            mismatch.iter().flatten().map(|z| z.norm_sqr()).sum()
        };
        let mut extra = self.extra(v, soften);
        let currents = |extra: &[([Complex64; 2], [[f64; 4]; 4])]| -> Vec<[Complex64; 2]> {
            extra.iter().map(|(i, _)| *i).collect()
        };
        let mut mismatch = self.mismatch(v, &currents(&extra));
        for iteration in 0.. {
            let worst = size(&mismatch);
            if worst <= tolerance {
                return (iteration, worst, true);
            }
            if iteration == max_iterations || !worst.is_finite() {
                return (iteration, worst, false);
            }
            // the Jacobian: one minus the transfer times the slopes
            let mut matrix = vec![0.0; n * n];
            for row in 0..m {
                for col in 0..m {
                    let w = &self.transfer[row * m + col];
                    let slope = &extra[col].1;
                    for a in 0..k {
                        let (part, sequence) = (a % 2, a / 2);
                        for b in 0..k {
                            let mut value = 0.0;
                            for other in 0..k / 2 {
                                let z = w[sequence][other];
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
            let mut step: Vec<f64> = mismatch
                .iter()
                .flat_map(|z| [-z[0].re, -z[0].im, -z[1].re, -z[1].im].into_iter().take(k))
                .collect();
            if !solve_dense(&mut matrix, &mut step) {
                return (iteration, worst, false);
            }
            let before = square(&mismatch);
            let mut length = 1.0;
            let accepted = loop {
                let trial: Vec<[Complex64; 2]> = v
                    .iter()
                    .enumerate()
                    .map(|(row, v)| {
                        let d = |a: usize| if a < k { step[row * k + a] } else { 0.0 };
                        [
                            v[0] + Complex64::new(d(0), d(1)) * length,
                            v[1] + Complex64::new(d(2), d(3)) * length,
                        ]
                    })
                    .collect();
                let next = self.extra(&trial, soften);
                let next_mismatch = self.mismatch(&trial, &currents(&next));
                let after = square(&next_mismatch);
                if after.is_finite() && after <= before * (1.0 - 1e-4 * length) {
                    break Some((trial, next, next_mismatch));
                }
                length *= 0.5;
                if length < 1e-4 {
                    break None;
                }
            };
            match accepted {
                Some((trial, next, next_mismatch)) => {
                    *v = trial;
                    extra = next;
                    mismatch = next_mismatch;
                }
                None => return (iteration, worst, false),
            }
        }
        unreachable!("the iterations end inside the loop")
    }

    /// The voltages at the sources, the largest mismatch, and whether they
    /// are a solution.
    ///
    /// A Newton iteration from the linear solution finds it in all but a
    /// few cases in ten thousand. Those have it next to a corner of a law,
    /// where the slopes on the two sides lead away from it. There the
    /// voltages are first moved a share of the way to what the currents
    /// give, many times over, as controls would settle, which does not care
    /// for slopes; and the corners are rounded, less and less, until the
    /// laws are what they are.
    ///
    /// With a source that keeps its angle to the voltage during the fault
    /// there can be two solutions, at a higher and at a lower voltage, of
    /// which its control only holds the higher. Settling leads there, a
    /// Newton iteration to either, so that settling comes first.
    fn solve(
        &self,
        options: &LimitedOptions,
        spent: &mut usize,
    ) -> (Vec<[Complex64; 2]>, f64, bool) {
        let mut attempt = |v: &mut Vec<[Complex64; 2]>, soften: f64| {
            let (used, worst, converged) =
                self.iterate(v, soften, options.tolerance, options.max_iterations);
            *spent += used;
            (worst, converged)
        };
        let mut first = self.linear.clone();
        let mut worst = f64::NAN;
        if !self.sources.iter().any(Placed::keeps_its_angle) {
            let converged;
            (worst, converged) = attempt(&mut first, 0.0);
            if converged {
                return (first, worst, true);
            }
        }
        for (share, steps) in [(0.5, 60), (0.2, 150), (0.05, 600)] {
            let mut settled = self.linear.clone();
            for _ in 0..steps {
                let extra: Vec<_> = self.extra(&settled, 0.0).iter().map(|(i, _)| *i).collect();
                let away = self.mismatch(&settled, &extra);
                for (v, away) in settled.iter_mut().zip(away) {
                    v[0] -= away[0] * share;
                    v[1] -= away[1] * share;
                }
            }
            let mut v = settled.clone();
            let (worst, converged) = attempt(&mut v, 0.0);
            if converged {
                return (v, worst, true);
            }
            let mut v = settled;
            let mut soften = 0.1;
            loop {
                let (worst, converged) = attempt(&mut v, soften);
                if !converged {
                    break;
                }
                if soften == 0.0 {
                    return (v, worst, true);
                }
                soften = if soften > 1e-9 { soften * 0.1 } else { 0.0 };
            }
        }
        (first, worst, false)
    }
}

impl<'a, L: SparseLu> LimitedFaultSolver<'a, L> {
    /// Checks the problem and factorizes its matrices.
    ///
    /// # Errors
    ///
    /// A problem that is not well formed, or a singular matrix: a part of
    /// the network in which nothing holds the voltage.
    pub fn new(problem: &'a LimitedFaultProblem) -> Result<Self, FaultError> {
        let n = problem.n_bus();
        let square = |matrix: &CscMatrix<Complex64>, size: usize| {
            matrix.nrows() == size && matrix.ncols() == size
        };
        let well_formed = |sequence: &SequenceMatrix| {
            let m = sequence.y.nrows();
            let mut taken = vec![false; m];
            square(&sequence.y, m)
                && sequence.row.len() == n
                && sequence
                    .row
                    .iter()
                    .flatten()
                    .all(|&row| row < m && !std::mem::replace(&mut taken[row], true))
                && !taken.contains(&false)
        };
        if !square(&problem.y1, n)
            || !well_formed(&problem.negative)
            || !well_formed(&problem.zero)
            || problem.shift.len() != n
            || problem.fault_impedance.len() != n
        {
            return Err(FaultError::Shape);
        }
        if let Some(source) = problem.sources.iter().find(|source| source.row >= n) {
            return Err(FaultError::NoSuchRow { row: source.row });
        }
        let finite = |z: &Complex64| z.re.is_finite() && z.im.is_finite();
        for (field, ok) in [
            ("y1", problem.y1.values().iter().all(finite)),
            ("negative", problem.negative.y.values().iter().all(finite)),
            ("zero", problem.zero.y.values().iter().all(finite)),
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
        let with_sources = |y: &CscMatrix<Complex64>, sequence: usize| {
            let mut triplets = Vec::with_capacity(y.nnz() + problem.sources.len());
            for col in 0..y.ncols() {
                for p in y.col_range(col) {
                    triplets.push((y.row_idx()[p], col, y.values()[p]));
                }
            }
            for source in &problem.sources {
                let value = admittances(&source.law)[sequence];
                if value != Complex64::ZERO {
                    let row = if sequence == 0 {
                        source.row
                    } else {
                        row2[source.row].expect("checked above")
                    };
                    triplets.push((row, row, value));
                }
            }
            CscMatrix::from_triplets(y.nrows(), y.ncols(), &triplets)
        };
        let rows0 = &problem.zero.row;
        let mut positive =
            ComplexLu::<L>::new(&with_sources(&problem.y1, 0)).map_err(FaultError::Singular)?;
        let mut negative = match problem.negative.y.nrows() {
            0 => None,
            _ => Some(
                ComplexLu::<L>::new(&with_sources(&problem.negative.y, 1))
                    .map_err(|source| singular_in_part(source, row2))?,
            ),
        };
        let zero = match problem.zero.y.nrows() {
            0 => None,
            _ => Some(
                zero_sequence_lu(&problem.zero.y)
                    .map_err(|source| singular_in_part(source, rows0))?,
            ),
        };
        let mut from_source = Vec::with_capacity(problem.sources.len());
        let mut from_source_negative = Vec::with_capacity(problem.sources.len());
        for source in &problem.sources {
            from_source.push(
                positive
                    .inverse_column(source.row)
                    .map_err(FaultError::Singular)?,
            );
            from_source_negative.push(match (&mut negative, admittances(&source.law)[1]) {
                (Some(_), y) if y == Complex64::ZERO => None,
                (Some(lu), _) => Some(column_of(lu, &problem.negative, source.row)?),
                (None, _) => None,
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
    /// A row that does not exist, or a matrix that turns out singular.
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
        let none = Complex64::ZERO;
        let zf = problem.fault_impedance[row];
        let z1 = self
            .positive
            .inverse_column(row)
            .map_err(FaultError::Singular)?;
        let z2 = match (&mut self.negative, problem.negative.row[row]) {
            (Some(lu), Some(_)) => Some(column_of(lu, &problem.negative, row)?),
            _ => None,
        };
        let z0 = match (&mut self.zero, problem.zero.row[row]) {
            (Some(lu), Some(_)) => Some(column_of(lu, &problem.zero, row)?),
            _ => None,
        };
        let own = |column: &Option<Vec<Complex64>>| column.as_ref().map(|z| z[row]);
        let g = into_fault(kind, z1[row], own(&z2), own(&z0), zf)
            .ok_or(FaultError::Unlimited { row })?;
        let zeros = vec![none; n];
        let z2 = z2.unwrap_or_else(|| zeros.clone());

        // The sources that see this fault.
        let here: Vec<usize> = (0..problem.sources.len())
            .filter(|&s| self.part[problem.sources[s].row] == self.part[row])
            .collect();
        let feeds_negative = |s: usize| self.from_source_negative[s].is_some();
        let coupled = kind != FaultKind::ThreePhase && here.iter().any(|&s| feeds_negative(s));
        let m = here.len();
        let before = problem.before[row];
        let column1 = |s: usize| &self.from_source[s];
        let column2 = |s: usize| self.from_source_negative[s].as_ref().unwrap_or(&zeros);
        let mut reduced = Reduced {
            coupled,
            linear: Vec::with_capacity(m),
            transfer: Vec::with_capacity(m * m),
            sources: here
                .iter()
                .map(|&s| {
                    let source = &problem.sources[s];
                    let at = problem.before[source.row];
                    Placed {
                        source,
                        held: match source.law {
                            SourceLaw::VoltageBehindImpedance { y1, .. } => at + source.before / y1,
                            SourceLaw::VoltageSupport { .. } => at,
                        },
                        direction: if at == none {
                            Complex64::ONE
                        } else {
                            at / at.norm()
                        },
                        turn: Complex64::from_polar(
                            1.0,
                            problem.shift[source.row] - problem.shift[row],
                        ),
                        blocked: false,
                    }
                })
                .collect(),
        };
        for &to in &here {
            let at = problem.sources[to].row;
            reduced.linear.push([
                problem.before[at] - z1[at] * g[1][0] * before,
                -z2[at] * g[2][0] * before,
            ]);
            for &from in &here {
                let (here1, here2) = (column1(from)[row], column2(from)[row]);
                reduced.transfer.push([
                    [
                        column1(from)[at] - z1[at] * g[1][0] * here1,
                        -z1[at] * g[1][1] * here2,
                    ],
                    [
                        -z2[at] * g[2][0] * here1,
                        column2(from)[at] - z2[at] * g[2][1] * here2,
                    ],
                ]);
            }
        }

        // Solve; then stop the sources whose voltage is too low, and again.
        // One that has stopped stays so, hence this ends.
        let mut iterations = 0;
        let (v, mismatch, converged) = loop {
            let (v, mismatch, converged) = reduced.solve(options, &mut iterations);
            if !converged {
                break (v, mismatch, false);
            }
            let mut stopped = false;
            for (source, v) in reduced.sources.iter_mut().zip(&v) {
                if !source.blocked && v[0].norm() < source.source.blocks_below {
                    source.blocked = true;
                    stopped = true;
                }
            }
            if !stopped {
                break (v, mismatch, true);
            }
        };

        // The whole network from the currents of the sources.
        let extra = reduced.extra(&v, 0.0);
        let mut open = [before, none];
        for (&s, (extra, _)) in here.iter().zip(&extra) {
            open[0] += column1(s)[row] * extra[0];
            open[1] += column2(s)[row] * extra[1];
        }
        let i: [Complex64; 3] = std::array::from_fn(|k| g[k][0] * open[0] + g[k][1] * open[1]);
        let mut voltages = [
            z0.map_or_else(|| zeros.clone(), |z| z.iter().map(|z| -z * i[0]).collect()),
            (0..n)
                .map(|at| problem.before[at] - z1[at] * i[1])
                .collect::<Vec<_>>(),
            (0..n).map(|at| -z2[at] * i[2]).collect::<Vec<_>>(),
        ];
        for (&s, (extra, _)) in here.iter().zip(&extra) {
            for (v, z) in voltages[1].iter_mut().zip(column1(s)) {
                *v += z * extra[0];
            }
            if feeds_negative(s) {
                for (v, z) in voltages[2].iter_mut().zip(column2(s)) {
                    *v += z * extra[1];
                }
            }
        }
        let mut states: Vec<SourceState> = problem
            .sources
            .iter()
            .map(|source| SourceState {
                i: [source.before, none],
                v: [problem.before[source.row], none],
                largest: source.before.norm(),
                limited: false,
                blocked: false,
            })
            .collect();
        for ((&s, placed), &v) in here.iter().zip(&reduced.sources).zip(&v) {
            let response = placed.respond(v, 0.0);
            states[s] = SourceState {
                i: response.i,
                v: [
                    voltages[1][placed.source.row],
                    voltages[2][placed.source.row],
                ],
                largest: response.largest,
                limited: response.limited,
                blocked: placed.blocked,
            };
        }
        Ok(LimitedFault {
            row,
            kind,
            i,
            v: voltages,
            sources: states,
            converged,
            iterations,
            mismatch,
        })
    }
}

/// A column of the inverse of a sequence matrix, for all rows of the
/// problem; zero at rows that are not in it.
fn column_of<L: SparseLu>(
    lu: &mut ComplexLu<L>,
    sequence: &SequenceMatrix,
    row: usize,
) -> Result<Vec<Complex64>, FaultError> {
    let reduced = sequence.row[row].expect("the caller has checked that the row is in the matrix");
    let column = lu
        .inverse_column(reduced)
        .map_err(|source| singular_in_part(source, &sequence.row))?;
    Ok(sequence
        .row
        .iter()
        .map(|row| row.map_or(Complex64::ZERO, |row| column[row]))
        .collect())
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::fault::solve_faults;
    use crate::linear::{DefaultLu, LinearError};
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
        SequenceMatrix { y, row }
    }

    fn no_rows(n: usize) -> SequenceMatrix {
        SequenceMatrix {
            y: CscMatrix::from_triplets(0, 0, &[]),
            row: vec![None; n],
        }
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
        problem.zero.y.mul_vec_into(v0, &mut out);
        into[0].copy_from_slice(&out);
        problem.y1.mul_vec_into(&change, &mut out);
        into[1].copy_from_slice(&out);
        problem.negative.y.mul_vec_into(v2, &mut out);
        into[2].copy_from_slice(&out);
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
                    let i2 = -y2 * state.v[1];
                    let without_active = lines(-Complex64::I * reactive * direction, i2);
                    let share = (source.limit / without_active).min(1.0);
                    assert!((-i.im - reactive * share).abs() < 1e-7);
                    assert!((state.i[1] - i2 * share).norm() < 1e-7);
                    // as much active power as asked for, or the limit is met
                    // and with a little more of it would be exceeded
                    let asked = active_power / v.norm();
                    if (i.re - asked).abs() > 1e-7 {
                        let sign = active_power.signum();
                        assert!(i.re * sign > -1e-7 && i.re * sign < asked * sign);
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
        for round in 0..24 {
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
        assert!(limited > 200 && free > 200, "{limited} {free}");
    }

    #[test]
    fn sources_that_follow_the_voltage_obey_their_law_in_every_fault() {
        let mut numbers = Numbers(5);
        for round in 0..24 {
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
                held: c(1.02, 0.1),
                direction: Complex64::from_polar(1.0, 0.1),
                turn: Complex64::from_polar(1.0, numbers.between(-3.0, 3.0)),
                blocked: false,
            };
            let mut v = [0.0; 4].map(|_| numbers.between(-0.8, 0.8));
            let at = |v: &[f64; 4]| placed.respond([c(v[0], v[1]), c(v[2], v[3])], 0.0);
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
                    let part = |r: &Response| {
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
    fn a_part_without_the_fault_stays_as_it_was() {
        // two islands, each with its converter
        let mut problem = island(1.5, None);
        problem.y1 = matrix(4, &[(0, 1, c(0.02, 0.08)), (2, 3, c(0.02, 0.08))], &[]);
        problem.negative = no_rows(4);
        problem.zero = no_rows(4);
        problem.before = vec![Complex64::ONE; 4];
        problem.shift = vec![0.0; 4];
        problem.fault_impedance = vec![Complex64::ZERO; 4];
        problem.sources.push(LimitedSource {
            row: 2,
            before: c(0.1, 0.0),
            ..problem.sources[0]
        });
        let fault = solved(&problem, FaultKind::ThreePhase, 1);
        assert!(fault.converged && fault.sources[0].limited);
        assert_eq!(fault.sources[1].i, [c(0.1, 0.0), Complex64::ZERO]);
        assert!((fault.v[1][3] - 1.0).norm() < 1e-12);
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
        bad.zero = SequenceMatrix {
            y: matrix(1, &[], &[]),
            row: vec![None, Some(0)],
        };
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

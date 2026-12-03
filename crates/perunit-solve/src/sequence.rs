//! Faults on a network that behaves as it is modelled, in sequence
//! components ([`SequenceProblem`], ADR-0009).
//!
//! The three sequence networks are factorized once. A fault at row `k` joins
//! the Thevenin equivalents of the three networks there by the conditions of
//! the fault. With `Z_s` the impedance of sequence `s` at `k` plus that of
//! the fault and `U_s` the voltage there without the fault, the currents
//! into the fault are
//!
//! - three-phase: `I_s = U_s / Z_s` in the positive and the negative sequence;
//! - line-to-line: `I_1 = -I_2 = (U_1 - U_2) / (Z_1 + Z_2)`;
//! - line-to-line-to-earth: `I_s = (U_s - U_x) / Z_s` with
//!   `U_x = sum(U_s / Z_s) / sum(1 / Z_s)`;
//! - line-to-earth: `I_0 = I_1 = I_2 = (U_0 + U_1 + U_2) / (Z_0 + Z_1 + Z_2)`.
//!
//! A network without a path to the reference at `k` has `Z_s` infinite.
//! Where that is the zero sequence, a fault to earth leaves the voltage of
//! that part to the condition of the fault: `U_0 = -(U_1 + U_2)` at the row
//! of a line-to-earth fault, `(U_1 + U_2) / 2` at that of a
//! line-to-line-to-earth one, which takes no current from earth.
//!
//! The converters make the problem nonlinear. Every voltage is affine in
//! the currents the converters feed in beyond their linear part, so the
//! solver iterates on those currents only, a few per converter whatever the
//! size of the network: a damped fixed-point iteration, then Newton's method
//! with a Jacobian by finite differences where that has not converged, then
//! the fixed-point iteration again with stronger damping. A fault that does
//! not converge is reported with its residual, not dropped.

use std::fmt;

use perunit_numeric::{
    Complex64, CscMatrix, FaultType, Negative, Positive, SequenceFault, SequenceProblem,
};

use crate::fault::ComplexLu;
use crate::linear::{LinearError, SparseLu};

/// Below this magnitude, per unit, the positive-sequence voltage at a
/// grid-following converter gives no angle the converter could follow; its
/// current keeps the angle it had.
pub const ANGLE_FLOOR: f64 = 0.02;

/// Why a study of faults could not be carried out.
#[derive(Debug, Clone, PartialEq)]
pub enum SequenceError {
    /// A matrix is not `n x n`, or an array does not have one entry per row.
    Shape,
    /// A matrix couples a row that has a path to the reference with one that
    /// has not.
    Coupled {
        /// The sequence: 0, 1 or 2.
        sequence: usize,
    },
    /// A fault or a converter is at a row the problem does not have.
    NoSuchRow {
        /// The row.
        row: usize,
    },
    /// A value of the problem is not finite.
    NonFinite {
        /// Name of the offending field.
        field: &'static str,
    },
    /// A converter's description is not usable.
    BadConverter {
        /// Its position in the problem.
        converter: usize,
        /// What is wrong.
        problem: &'static str,
    },
    /// A matrix is singular in the part that was said to have a path to the
    /// reference.
    Singular {
        /// The sequence: 0, 1 or 2.
        sequence: usize,
        /// What the linear solver said.
        source: LinearError,
    },
    /// The fault is at a row whose positive-sequence network, or for an
    /// unbalanced fault negative-sequence network, has no path to the
    /// reference: no source and no load answers there, and the fault is
    /// not determined.
    Undetermined {
        /// The row of the fault.
        row: usize,
        /// The sequence without a path.
        sequence: usize,
    },
}

impl fmt::Display for SequenceError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        const NAMES: [&str; 3] = ["zero", "positive", "negative"];
        let name = |s: &usize| NAMES.get(*s).copied().unwrap_or("unknown");
        match self {
            SequenceError::Shape => write!(
                f,
                "the fault study is not well formed: arrays and matrices differ in size"
            ),
            SequenceError::Coupled { sequence } => write!(
                f,
                "the {} sequence couples a row that has a path to the reference with one that has not",
                name(sequence)
            ),
            SequenceError::NoSuchRow { row } => {
                write!(f, "the fault study has no row {row}")
            }
            SequenceError::NonFinite { field } => write!(
                f,
                "the fault study is not well formed: `{field}` holds a value that is not finite"
            ),
            SequenceError::BadConverter { converter, problem } => {
                write!(f, "converter {converter} {problem}")
            }
            SequenceError::Singular { sequence, source } => write!(
                f,
                "the {} sequence network cannot be solved where it has a path to the reference: {source}",
                name(sequence)
            ),
            SequenceError::Undetermined { row, sequence } => write!(
                f,
                "a fault at row {row} is not determined: the {} sequence network has no path to the reference there (no source answers that sequence and no load is modelled)",
                name(sequence)
            ),
        }
    }
}

impl std::error::Error for SequenceError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            SequenceError::Singular { source, .. } => Some(source),
            _ => None,
        }
    }
}

/// How hard to try.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SequenceOptions {
    /// The largest change of a converter's current, per unit, at which the
    /// iteration counts as converged.
    pub tolerance: f64,
    /// The most evaluations of the converters' behaviour per fault, all
    /// stages together (a Jacobian costs one per unknown).
    pub max_iterations: usize,
}

impl Default for SequenceOptions {
    fn default() -> Self {
        Self {
            tolerance: 1e-9,
            max_iterations: 2000,
        }
    }
}

/// The state of the network during one fault.
#[derive(Debug, Clone, PartialEq)]
pub struct SequenceSolution {
    /// The fault.
    pub fault: SequenceFault,
    /// The voltages of the zero, positive and negative sequence at every
    /// row, per unit.
    pub voltages: [Vec<Complex64>; 3],
    /// The currents into the fault, zero, positive and negative sequence,
    /// per unit.
    pub fault_currents: [Complex64; 3],
    /// For every converter, the positive- and negative-sequence current it
    /// feeds in, per unit.
    pub converter_currents: Vec<[Complex64; 2]>,
    /// For every converter, whether it runs at its current limit.
    pub limited: Vec<bool>,
    /// Whether the iteration on the converters' currents converged.
    pub converged: bool,
    /// Evaluations of the converters' behaviour it took.
    pub iterations: usize,
    /// The largest change of a converter's current at the last
    /// evaluation, per unit.
    pub residual: f64,
}

/// The part of one sequence network that has a path to the reference,
/// factorized.
struct Part<L> {
    sequence: usize,
    /// The position of every row in the part, `None` for a row outside.
    position: Vec<Option<usize>>,
    size: usize,
    lu: Option<ComplexLu<L>>,
}

impl<L: SparseLu> Part<L> {
    fn new(
        matrix: &CscMatrix<Complex64>,
        grounded: &[bool],
        sequence: usize,
    ) -> Result<Self, SequenceError> {
        let n = grounded.len();
        let mut position = vec![None; n];
        let mut size = 0;
        for (row, &g) in grounded.iter().enumerate() {
            if g {
                position[row] = Some(size);
                size += 1;
            }
        }
        let mut triplets = Vec::with_capacity(matrix.nnz());
        for col in 0..n {
            for p in matrix.col_range(col) {
                let (row, y) = (matrix.row_idx()[p], matrix.values()[p]);
                match (position[row], position[col]) {
                    (Some(i), Some(j)) => triplets.push((i, j, y)),
                    (None, None) => {}
                    _ if y != Complex64::ZERO => return Err(SequenceError::Coupled { sequence }),
                    _ => {}
                }
            }
        }
        let lu = if size == 0 {
            None
        } else {
            Some(
                ComplexLu::new(&CscMatrix::from_triplets(size, size, &triplets))
                    .map_err(|source| SequenceError::Singular { sequence, source })?,
            )
        };
        Ok(Self {
            sequence,
            position,
            size,
            lu,
        })
    }

    /// Solves the part for the currents `rhs` fed in at every row; zero
    /// outside the part, where currents are ignored.
    fn solve(&mut self, rhs: &[Complex64]) -> Result<Vec<Complex64>, SequenceError> {
        let mut out = vec![Complex64::ZERO; self.position.len()];
        let Some(lu) = self.lu.as_mut() else {
            return Ok(out);
        };
        let mut part = vec![Complex64::ZERO; self.size];
        for (row, position) in self.position.iter().enumerate() {
            if let Some(i) = position {
                part[*i] = rhs[row];
            }
        }
        let sequence = self.sequence;
        lu.solve_in_place(&mut part)
            .map_err(|source| SequenceError::Singular { sequence, source })?;
        for (row, position) in self.position.iter().enumerate() {
            if let Some(i) = position {
                out[row] = part[*i];
            }
        }
        Ok(out)
    }

    /// The column of the impedance matrix for `row`: the voltages that a
    /// current of 1 p.u. fed in there raises. `None` outside the part.
    fn column(&mut self, row: usize) -> Result<Option<Vec<Complex64>>, SequenceError> {
        if self.position[row].is_none() {
            return Ok(None);
        }
        let mut unit = vec![Complex64::ZERO; self.position.len()];
        unit[row] = Complex64::ONE;
        self.solve(&unit).map(Some)
    }
}

/// For every row outside the earthed part of the zero-sequence network, the
/// part without a path to earth it belongs to.
fn floating_parts(matrix: &CscMatrix<Complex64>, grounded: &[bool]) -> Vec<Option<usize>> {
    let n = grounded.len();
    let mut root: Vec<usize> = (0..n).collect();
    fn find(root: &mut [usize], mut a: usize) -> usize {
        while root[a] != a {
            root[a] = root[root[a]];
            a = root[a];
        }
        a
    }
    for col in 0..n {
        for p in matrix.col_range(col) {
            let row = matrix.row_idx()[p];
            if row != col
                && !grounded[row]
                && !grounded[col]
                && matrix.values()[p] != Complex64::ZERO
            {
                let (a, b) = (find(&mut root, row), find(&mut root, col));
                root[a.max(b)] = a.min(b);
            }
        }
    }
    (0..n)
        .map(|row| (!grounded[row]).then(|| find(&mut root, row)))
        .collect()
}

/// The matrix that gives the currents into the fault from the voltages at
/// its row without it, in the order zero, positive, negative. `z` is the
/// impedance of every sequence there plus that of the fault, `None` where
/// the sequence has no path.
fn fault_matrix(kind: FaultType, z: [Option<Complex64>; 3]) -> [[Complex64; 3]; 3] {
    let zero = Complex64::ZERO;
    let u = z.map(|z| z.map_or(zero, |z| z.inv()));
    let mut f = [[zero; 3]; 3];
    match kind {
        FaultType::ThreePhase => {
            f[1][1] = u[1];
            f[2][2] = u[2];
        }
        FaultType::LineToLine => {
            if let (Some(z1), Some(z2)) = (z[1], z[2]) {
                let w = (z1 + z2).inv();
                f[1][1] = w;
                f[1][2] = -w;
                f[2][1] = -w;
                f[2][2] = w;
            }
        }
        FaultType::LineToLineToEarth => {
            let total = u[0] + u[1] + u[2];
            if total != zero {
                for a in 0..3 {
                    for b in 0..3 {
                        let delta = if a == b { Complex64::ONE } else { zero };
                        f[a][b] = u[a] * (delta - u[b] / total);
                    }
                }
            }
        }
        FaultType::LineToEarth => {
            if let (Some(z0), Some(z1), Some(z2)) = (z[0], z[1], z[2]) {
                let w = (z0 + z1 + z2).inv();
                f = [[w; 3]; 3];
            }
        }
    }
    f
}

/// What the converters see during one fault: their positive- and
/// negative-sequence voltages as affine functions of the currents they feed
/// in beyond their linear part.
struct Coupling<'a> {
    /// The open-circuit positive-sequence voltage at the fault and at every
    /// converter, without any converter current.
    source_at_fault: Complex64,
    source_at: &'a [Complex64],
    /// `z[s][c][j]`: the voltage at converter `c` from a unit current of
    /// converter `j`, sequence `s` (1 or 2, at index 0 and 1).
    between: &'a [Vec<Vec<Complex64>>; 2],
    /// The voltage at the fault from a unit current of converter `j`.
    to_fault: [Vec<Complex64>; 2],
    /// The voltage at converter `c` from a unit current drawn at the fault.
    from_fault: [Vec<Complex64>; 2],
    fault: [[Complex64; 3]; 3],
}

impl Coupling<'_> {
    /// The positive- and negative-sequence voltages at the converters, and
    /// the currents into the fault.
    fn voltages(&self, x: &[Vec<Complex64>; 2]) -> ([Vec<Complex64>; 2], [Complex64; 3]) {
        let m = self.source_at.len();
        let dot = |a: &[Complex64], b: &[Complex64]| -> Complex64 {
            a.iter().zip(b).map(|(a, b)| a * b).sum()
        };
        let open = [
            Complex64::ZERO,
            self.source_at_fault + dot(&self.to_fault[0], &x[0]),
            dot(&self.to_fault[1], &x[1]),
        ];
        let currents = [0, 1, 2].map(|s| {
            (0..3)
                .map(|t| self.fault[s][t] * open[t])
                .sum::<Complex64>()
        });
        let v = [0, 1].map(|s| {
            (0..m)
                .map(|c| {
                    let base = if s == 0 {
                        self.source_at[c]
                    } else {
                        Complex64::ZERO
                    };
                    base + dot(&self.between[s][c], &x[s]) - self.from_fault[s][c] * currents[s + 1]
                })
                .collect::<Vec<_>>()
        });
        (v, currents)
    }
}

/// What every converter would feed in beyond its linear part, given its
/// voltages; updates the angles grid-following converters hold.
fn targets(
    problem: &SequenceProblem,
    v: &[Vec<Complex64>; 2],
    held: &mut [f64],
) -> ([Vec<Complex64>; 2], Vec<bool>) {
    let m = problem.converters.len();
    let mut out = [vec![Complex64::ZERO; m], vec![Complex64::ZERO; m]];
    let mut limited = vec![false; m];
    // `value` cut to `cap`, keeping its angle
    let cut = |value: Complex64, cap: f64| -> (Complex64, bool) {
        let size = value.norm();
        if size > cap {
            let cap = cap.max(0.0);
            (
                if size > 0.0 {
                    value * (cap / size)
                } else {
                    value
                },
                true,
            )
        } else {
            (value, false)
        }
    };
    for (c, converter) in problem.converters.iter().enumerate() {
        let limit = converter.limit;
        let (negative, cut_negative) = match converter.negative {
            Negative::Suppressed => (Complex64::ZERO, false),
            Negative::Admittance { admittance, share } => {
                let free = -admittance * v[1][c];
                let (held_to, was_cut) = cut(free, share * limit);
                out[1][c] = held_to - free;
                (held_to, was_cut)
            }
        };
        let left = limit - negative.norm();
        let cut_positive = match converter.positive {
            Positive::GridForming {
                admittance,
                voltage,
            } => {
                let free = admittance * (voltage - v[0][c]);
                let (held_to, was_cut) = cut(free, left);
                out[0][c] = held_to - free;
                was_cut
            }
            Positive::GridFollowing {
                rated,
                active,
                gain,
                threshold,
                ..
            } => {
                let magnitude = v[0][c].norm();
                if magnitude > ANGLE_FLOOR {
                    held[c] = v[0][c].arg();
                }
                let k = limit / rated;
                let reactive = (gain * (threshold - magnitude).max(0.0)).min(k);
                let room = (k * k - reactive * reactive).max(0.0).sqrt();
                let active = active.clamp(-room, room);
                let current =
                    Complex64::new(active, -reactive) * rated * Complex64::from_polar(1.0, held[c]);
                let (current, _) = cut(current, left);
                out[0][c] = current;
                current.norm() >= left * (1.0 - 1e-9)
            }
            Positive::Current { current } => {
                let (current, _) = cut(current, left);
                out[0][c] = current;
                current.norm() >= left * (1.0 - 1e-9)
            }
        };
        limited[c] = cut_positive || cut_negative;
    }
    (out, limited)
}

/// The largest difference between two sets of converter currents.
fn largest_change(a: &[Vec<Complex64>; 2], b: &[Vec<Complex64>; 2]) -> f64 {
    a.iter()
        .zip(b)
        .flat_map(|(a, b)| a.iter().zip(b).map(|(a, b)| (a - b).norm()))
        .fold(0.0, f64::max)
}

/// Solves `a x = b` in place for a dense `n x n` matrix by Gaussian
/// elimination with partial pivoting; `false` if it is singular.
fn solve_dense(a: &mut [f64], b: &mut [f64], n: usize) -> bool {
    for col in 0..n {
        let pivot = (col..n)
            .max_by(|&i, &j| a[i * n + col].abs().total_cmp(&a[j * n + col].abs()))
            .unwrap_or(col);
        if a[pivot * n + col].abs() < 1e-300 || !a[pivot * n + col].is_finite() {
            return false;
        }
        if pivot != col {
            for k in 0..n {
                a.swap(pivot * n + k, col * n + k);
            }
            b.swap(pivot, col);
        }
        for row in col + 1..n {
            let factor = a[row * n + col] / a[col * n + col];
            if factor != 0.0 {
                for k in col..n {
                    a[row * n + k] -= factor * a[col * n + k];
                }
                b[row] -= factor * b[col];
            }
        }
    }
    for row in (0..n).rev() {
        let mut sum = b[row];
        for k in row + 1..n {
            sum -= a[row * n + k] * b[k];
        }
        b[row] = sum / a[row * n + row];
    }
    b.iter().all(|value| value.is_finite())
}

/// The converters' currents as real numbers, and back.
fn pack(x: &[Vec<Complex64>; 2]) -> Vec<f64> {
    x.iter()
        .flat_map(|x| x.iter().flat_map(|z| [z.re, z.im]))
        .collect()
}

fn unpack(values: &[f64], m: usize) -> [Vec<Complex64>; 2] {
    [0, 1].map(|s| {
        (0..m)
            .map(|c| Complex64::new(values[2 * (s * m + c)], values[2 * (s * m + c) + 1]))
            .collect()
    })
}

/// The converters' currents during a fault: the fixed point of
/// [`targets`] over the coupling.
struct Iteration {
    x: [Vec<Complex64>; 2],
    held: Vec<f64>,
    limited: Vec<bool>,
    converged: bool,
    evaluations: usize,
    residual: f64,
}

fn iterate(
    problem: &SequenceProblem,
    coupling: &Coupling<'_>,
    options: &SequenceOptions,
) -> Iteration {
    let m = problem.converters.len();
    let held: Vec<f64> = problem
        .converters
        .iter()
        .map(|converter| match converter.positive {
            Positive::GridFollowing { angle, .. } => angle,
            _ => 0.0,
        })
        .collect();
    let mut state = Iteration {
        x: [vec![Complex64::ZERO; m], vec![Complex64::ZERO; m]],
        held,
        limited: vec![false; m],
        converged: m == 0,
        evaluations: 0,
        residual: 0.0,
    };
    if m == 0 {
        return state;
    }
    let budget = options.max_iterations.max(1);
    let evaluate = |x: &[Vec<Complex64>; 2], held: &mut [f64]| {
        let (v, _) = coupling.voltages(x);
        targets(problem, &v, held)
    };
    // 1. damped fixed point
    let fixed_point = |state: &mut Iteration, damping: f64, steps: usize| {
        for _ in 0..steps {
            if state.evaluations >= budget {
                return;
            }
            let (target, limited) = evaluate(&state.x, &mut state.held);
            state.evaluations += 1;
            state.limited = limited;
            state.residual = largest_change(&target, &state.x);
            if state.residual < options.tolerance {
                state.x = target;
                state.converged = true;
                return;
            }
            for s in 0..2 {
                for c in 0..m {
                    let now = state.x[s][c];
                    state.x[s][c] = now + damping * (target[s][c] - now);
                }
            }
        }
    };
    fixed_point(&mut state, 0.5, 60);
    if state.converged {
        return state;
    }
    // 2. Newton's method on F(x) = T(x) - x, the held angles frozen within a step
    let unknowns = 4 * m;
    let residual_of = |x: &[Vec<Complex64>; 2], held: &mut [f64]| -> (Vec<f64>, Vec<bool>) {
        let (target, limited) = evaluate(x, held);
        let (t, x) = (pack(&target), pack(x));
        (t.iter().zip(&x).map(|(t, x)| t - x).collect(), limited)
    };
    let norm = |r: &[f64]| r.iter().fold(0.0_f64, |a, b| a.max(b.abs()));
    for _ in 0..40 {
        if state.evaluations + unknowns + 2 > budget {
            break;
        }
        let mut held = state.held.clone();
        let (r, limited) = residual_of(&state.x, &mut held);
        state.evaluations += 1;
        state.limited = limited;
        let size = norm(&r);
        state.residual = size;
        if size < options.tolerance {
            state.held = held;
            state.converged = true;
            // one more evaluation lands on the fixed point itself
            let (target, _) = evaluate(&state.x, &mut state.held);
            state.x = target;
            return state;
        }
        let base = pack(&state.x);
        let mut jacobian = vec![0.0; unknowns * unknowns];
        for j in 0..unknowns {
            let h = 1e-7 * base[j].abs().max(1e-3);
            let mut moved = base.clone();
            moved[j] += h;
            let mut frozen = held.clone();
            let (rj, _) = residual_of(&unpack(&moved, m), &mut frozen);
            state.evaluations += 1;
            for i in 0..unknowns {
                jacobian[i * unknowns + j] = (rj[i] - r[i]) / h;
            }
        }
        let mut step: Vec<f64> = r.iter().map(|value| -value).collect();
        if !solve_dense(&mut jacobian, &mut step, unknowns) {
            break;
        }
        // backtracking on the size of the residual
        let mut scale = 1.0;
        let mut accepted = false;
        while scale > 1e-4 && state.evaluations < budget {
            let trial: Vec<f64> = base.iter().zip(&step).map(|(b, s)| b + scale * s).collect();
            let trial = unpack(&trial, m);
            let mut frozen = held.clone();
            let (rt, _) = residual_of(&trial, &mut frozen);
            state.evaluations += 1;
            if norm(&rt) < size {
                state.x = trial;
                state.held = frozen;
                accepted = true;
                break;
            }
            scale *= 0.5;
        }
        if !accepted {
            break;
        }
    }
    // 3. the fixed point again, damped harder
    let left = budget.saturating_sub(state.evaluations);
    fixed_point(&mut state, 0.2, left);
    state
}

/// The faults of `faults` on `problem`, one at a time.
///
/// # Errors
///
/// A problem that is not well formed, a row that does not exist, a matrix
/// that is singular in the part said to have a path to the reference, or a
/// fault in a part that has no path in a sequence the fault needs.
pub fn solve_sequence_faults<L: SparseLu>(
    problem: &SequenceProblem,
    faults: &[SequenceFault],
    options: &SequenceOptions,
) -> Result<Vec<SequenceSolution>, SequenceError> {
    let n = problem.n_bus();
    for s in 0..3 {
        if problem.ybus[s].nrows() != n
            || problem.ybus[s].ncols() != n
            || problem.grounded[s].len() != n
        {
            return Err(SequenceError::Shape);
        }
    }
    let finite = |z: &Complex64| z.re.is_finite() && z.im.is_finite();
    for (field, ok) in [
        (
            "ybus",
            problem.ybus.iter().all(|m| m.values().iter().all(finite)),
        ),
        ("injection", problem.injection.iter().all(finite)),
        (
            "faults",
            faults.iter().all(|fault| finite(&fault.impedance)),
        ),
    ] {
        if !ok {
            return Err(SequenceError::NonFinite { field });
        }
    }
    if let Some(row) = faults
        .iter()
        .map(|fault| fault.row)
        .chain(problem.converters.iter().map(|converter| converter.row))
        .find(|&row| row >= n)
    {
        return Err(SequenceError::NoSuchRow { row });
    }
    for (c, converter) in problem.converters.iter().enumerate() {
        let bad = |problem: &'static str| SequenceError::BadConverter {
            converter: c,
            problem,
        };
        if !(converter.limit.is_finite() && converter.limit > 0.0) {
            return Err(bad("has a limit that is not a positive number"));
        }
        match converter.positive {
            Positive::GridForming {
                admittance,
                voltage,
            } => {
                if !(finite(&admittance) && finite(&voltage) && admittance != Complex64::ZERO) {
                    return Err(bad(
                        "is grid-forming without a usable internal admittance and voltage",
                    ));
                }
            }
            Positive::GridFollowing {
                rated,
                active,
                gain,
                threshold,
                angle,
            } => {
                if !(rated.is_finite() && rated > 0.0) {
                    return Err(bad("is grid-following without a positive rated current"));
                }
                if ![active, gain, threshold, angle]
                    .iter()
                    .all(|value| value.is_finite())
                    || gain < 0.0
                    || threshold <= 0.0
                {
                    return Err(bad(
                        "is grid-following with a value that is not finite, a negative gain or a threshold that is not positive",
                    ));
                }
            }
            Positive::Current { current } => {
                if !finite(&current) {
                    return Err(bad("has a current that is not finite"));
                }
            }
        }
        if let Negative::Admittance { admittance, share } = converter.negative
            && !(finite(&admittance) && (0.0..=1.0).contains(&share))
        {
            return Err(bad(
                "has a negative-sequence admittance that is not finite or a share of its limit outside 0 to 1",
            ));
        }
    }
    let wants_earth = faults.iter().any(|fault| {
        matches!(
            fault.kind,
            FaultType::LineToEarth | FaultType::LineToLineToEarth
        )
    });
    let mut parts: [Part<L>; 3] = [
        Part::new(
            &problem.ybus[0],
            &if wants_earth {
                problem.grounded[0].clone()
            } else {
                vec![false; n]
            },
            0,
        )
        .or_else(|error| match error {
            // without a fault to earth the zero sequence is not needed
            _ if !wants_earth => {
                Part::new(&CscMatrix::from_triplets(n, n, &[]), &vec![false; n], 0)
            }
            error => Err(error),
        })?,
        Part::new(&problem.ybus[1], &problem.grounded[1], 1)?,
        Part::new(&problem.ybus[2], &problem.grounded[2], 2)?,
    ];
    let floating = if wants_earth {
        floating_parts(&problem.ybus[0], &problem.grounded[0])
    } else {
        vec![None; n]
    };

    // Once per study: the voltages of the internal sources, and the columns
    // of the converters' rows.
    let source = parts[1].solve(&problem.injection)?;
    let m = problem.converters.len();
    let mut columns: [Vec<Option<Vec<Complex64>>>; 2] =
        [Vec::with_capacity(m), Vec::with_capacity(m)];
    for converter in &problem.converters {
        columns[0].push(parts[1].column(converter.row)?);
        columns[1].push(parts[2].column(converter.row)?);
    }
    let entry = |column: &Option<Vec<Complex64>>, row: usize| {
        column
            .as_ref()
            .map_or(Complex64::ZERO, |column| column[row])
    };
    let between: [Vec<Vec<Complex64>>; 2] = [0, 1].map(|s| {
        problem
            .converters
            .iter()
            .map(|at| {
                columns[s]
                    .iter()
                    .map(|column| entry(column, at.row))
                    .collect()
            })
            .collect()
    });
    let source_at: Vec<Complex64> = problem
        .converters
        .iter()
        .map(|converter| source[converter.row])
        .collect();

    let mut out = Vec::with_capacity(faults.len());
    for fault in faults {
        let k = fault.row;
        let at_fault = [
            parts[0].column(k)?,
            parts[1].column(k)?,
            parts[2].column(k)?,
        ];
        if at_fault[1].is_none() {
            return Err(SequenceError::Undetermined {
                row: k,
                sequence: 1,
            });
        }
        if at_fault[2].is_none() && fault.kind != FaultType::ThreePhase {
            return Err(SequenceError::Undetermined {
                row: k,
                sequence: 2,
            });
        }
        let z = [0, 1, 2].map(|s| {
            at_fault[s]
                .as_ref()
                .map(|column| column[k] + fault.impedance)
        });
        let coupling = Coupling {
            source_at_fault: source[k],
            source_at: &source_at,
            between: &between,
            to_fault: [0, 1].map(|s| columns[s].iter().map(|column| entry(column, k)).collect()),
            from_fault: [0, 1].map(|s| {
                problem
                    .converters
                    .iter()
                    .map(|converter| entry(&at_fault[s + 1], converter.row))
                    .collect()
            }),
            fault: fault_matrix(fault.kind, z),
        };
        let state = iterate(problem, &coupling, options);
        let (_, currents) = coupling.voltages(&state.x);

        // the voltages everywhere
        let mut voltages = [
            vec![Complex64::ZERO; n],
            source.clone(),
            vec![Complex64::ZERO; n],
        ];
        for s in 0..2 {
            for (c, column) in columns[s].iter().enumerate() {
                if let Some(column) = column {
                    let x = state.x[s][c];
                    for (v, z) in voltages[s + 1].iter_mut().zip(column) {
                        *v += z * x;
                    }
                }
            }
        }
        for s in 0..3 {
            if let Some(column) = &at_fault[s] {
                for (v, z) in voltages[s].iter_mut().zip(column) {
                    *v -= z * currents[s];
                }
            }
        }
        if at_fault[0].is_none() {
            // the part has no path to earth: the fault sets its voltage
            let floating_voltage = match fault.kind {
                FaultType::LineToEarth => Some(-(voltages[1][k] + voltages[2][k])),
                FaultType::LineToLineToEarth => Some((voltages[1][k] + voltages[2][k]) * 0.5),
                FaultType::ThreePhase | FaultType::LineToLine => None,
            };
            if let (Some(value), Some(part)) = (floating_voltage, floating[k]) {
                for (row, v) in voltages[0].iter_mut().enumerate() {
                    if floating[row] == Some(part) {
                        *v = value;
                    }
                }
            }
        }

        // what the converters feed in, linear part included
        let converter_currents = problem
            .converters
            .iter()
            .enumerate()
            .map(|(c, converter)| {
                let positive = match converter.positive {
                    Positive::GridForming {
                        admittance,
                        voltage,
                    } => admittance * (voltage - voltages[1][converter.row]) + state.x[0][c],
                    Positive::GridFollowing { .. } | Positive::Current { .. } => state.x[0][c],
                };
                let negative = match converter.negative {
                    Negative::Suppressed => Complex64::ZERO,
                    Negative::Admittance { admittance, .. } => {
                        -admittance * voltages[2][converter.row] + state.x[1][c]
                    }
                };
                [positive, negative]
            })
            .collect();
        out.push(SequenceSolution {
            fault: *fault,
            voltages,
            fault_currents: currents,
            converter_currents,
            limited: state.limited,
            converged: state.converged,
            iterations: state.evaluations,
            residual: state.residual,
        });
    }
    Ok(out)
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::linear::DefaultLu;
    use perunit_numeric::Converter;

    fn c(re: f64, im: f64) -> Complex64 {
        Complex64::new(re, im)
    }

    /// Row 0 behind a source `E` and `zs` (zero sequence `z0s`, if any),
    /// a line `zl` (`z0l`) to row 1.
    fn radial(
        e: Complex64,
        zs: Complex64,
        zl: Complex64,
        z0s: Option<Complex64>,
        z0l: Complex64,
    ) -> SequenceProblem {
        let two = |shunt: Complex64, series: Complex64| {
            let y = series.inv();
            CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, shunt + y), (1, 0, -y), (0, 1, -y), (1, 1, y)],
            )
        };
        let y0s = z0s.map_or(Complex64::ZERO, |z| z.inv());
        SequenceProblem {
            base_mva: 100.0,
            ybus: [two(y0s, z0l), two(zs.inv(), zl), two(zs.inv(), zl)],
            grounded: [vec![z0s.is_some(); 2], vec![true; 2], vec![true; 2]],
            injection: vec![e / zs, Complex64::ZERO],
            converters: Vec::new(),
        }
    }

    fn close(a: Complex64, b: Complex64, tol: f64) -> bool {
        (a - b).norm() <= tol * (1.0 + b.norm())
    }

    #[test]
    fn faults_on_a_feeder_follow_the_textbook_formulas() {
        let (e, zs, zl, z0s, z0l) = (
            c(1.1, 0.0),
            c(0.01, 0.1),
            c(0.05, 0.2),
            c(0.02, 0.15),
            c(0.15, 0.6),
        );
        let problem = radial(e, zs, zl, Some(z0s), z0l);
        let zf = c(0.03, 0.01);
        let kinds = [
            FaultType::ThreePhase,
            FaultType::LineToLine,
            FaultType::LineToLineToEarth,
            FaultType::LineToEarth,
        ];
        let faults: Vec<_> = kinds
            .iter()
            .map(|&kind| SequenceFault {
                row: 1,
                kind,
                impedance: zf,
            })
            .collect();
        let out =
            solve_sequence_faults::<DefaultLu>(&problem, &faults, &SequenceOptions::default())
                .unwrap();
        let (z1, z2, z0) = (zs + zl + zf, zs + zl + zf, z0s + z0l + zf);
        let expected = [
            [Complex64::ZERO, e / z1, Complex64::ZERO],
            [Complex64::ZERO, e / (z1 + z2), -e / (z1 + z2)],
            {
                let i1 = e / (z1 + z2 * z0 / (z2 + z0));
                let ux = e - z1 * i1;
                [-ux / z0, i1, -ux / z2]
            },
            [e / (z0 + z1 + z2); 3],
        ];
        for (solution, expected) in out.iter().zip(expected) {
            assert!(solution.converged);
            for s in 0..3 {
                assert!(
                    close(solution.fault_currents[s], expected[s], 1e-12),
                    "{:?} {s}",
                    solution.fault.kind
                );
            }
            // the voltage at the fault point is that of the fault's own impedance
            let v = &solution.voltages;
            let i = solution.fault_currents;
            match solution.fault.kind {
                FaultType::LineToEarth => {
                    let va = v[0][1] + v[1][1] + v[2][1];
                    assert!(close(va, zf * (i[0] + i[1] + i[2]), 1e-12));
                }
                FaultType::ThreePhase => assert!(close(v[1][1], zf * i[1], 1e-12)),
                _ => {}
            }
        }
    }

    #[test]
    fn a_fault_to_earth_without_a_path_takes_no_current_and_shifts_the_neutral() {
        let e = c(1.0, 0.0);
        let problem = radial(e, c(0.0, 0.1), c(0.05, 0.2), None, c(0.15, 0.6));
        let faults = [
            SequenceFault {
                row: 1,
                kind: FaultType::LineToEarth,
                impedance: Complex64::ZERO,
            },
            SequenceFault {
                row: 1,
                kind: FaultType::LineToLineToEarth,
                impedance: Complex64::ZERO,
            },
        ];
        let out =
            solve_sequence_faults::<DefaultLu>(&problem, &faults, &SequenceOptions::default())
                .unwrap();
        // line-to-earth: no current, phase a at earth, the neutral at -V1
        assert!(out[0].fault_currents.iter().all(|i| i.norm() == 0.0));
        for row in 0..2 {
            assert!(close(out[0].voltages[0][row], -e, 1e-12));
        }
        // line-to-line-to-earth: a line-to-line fault; phases b and c at earth
        let z = c(0.0, 0.1) + c(0.05, 0.2);
        assert!(close(out[1].fault_currents[1], e / (z + z), 1e-12));
        assert_eq!(out[1].fault_currents[0], Complex64::ZERO);
        let v = &out[1].voltages;
        let a = Complex64::from_polar(1.0, 2.0 * std::f64::consts::PI / 3.0);
        let vb = v[0][1] + a * a * v[1][1] + a * v[2][1];
        let vc = v[0][1] + a * v[1][1] + a * a * v[2][1];
        assert!(vb.norm() < 1e-12 && vc.norm() < 1e-12);
    }

    /// One grid-forming converter at row 0, a line to row 1.
    fn island(converter: Converter, zl: Complex64, load: Complex64) -> SequenceProblem {
        let y = zl.inv();
        let (admittance, voltage) = match converter.positive {
            Positive::GridForming {
                admittance,
                voltage,
            } => (admittance, voltage),
            _ => (Complex64::ZERO, Complex64::ZERO),
        };
        let negative = match converter.negative {
            Negative::Admittance { admittance, .. } => admittance,
            Negative::Suppressed => Complex64::ZERO,
        };
        let matrix = |shunt: Complex64| {
            CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, shunt + y), (1, 0, -y), (0, 1, -y), (1, 1, y + load)],
            )
        };
        SequenceProblem {
            base_mva: 100.0,
            ybus: [
                CscMatrix::from_triplets(2, 2, &[]),
                matrix(admittance),
                matrix(negative),
            ],
            grounded: [vec![false; 2], vec![true; 2], vec![true; 2]],
            injection: vec![admittance * voltage, Complex64::ZERO],
            converters: vec![converter],
        }
    }

    #[test]
    fn a_grid_forming_converter_is_cut_to_its_limit_at_the_angle_it_would_have() {
        let admittance = c(0.0, -10.0);
        let converter = Converter {
            row: 0,
            limit: 0.3,
            positive: Positive::GridForming {
                admittance,
                voltage: c(1.1, 0.0),
            },
            negative: Negative::Suppressed,
        };
        let problem = island(converter, c(0.02, 0.08), c(0.05, -0.01));
        let fault = SequenceFault {
            row: 1,
            kind: FaultType::ThreePhase,
            impedance: Complex64::ZERO,
        };
        let out =
            &solve_sequence_faults::<DefaultLu>(&problem, &[fault], &SequenceOptions::default())
                .unwrap()[0];
        assert!(out.converged && out.limited[0]);
        let current = out.converter_currents[0][0];
        assert!((current.norm() - 0.3).abs() < 1e-9);
        let free = admittance * (c(1.1, 0.0) - out.voltages[1][0]);
        assert!((current.arg() - free.arg()).abs() < 1e-9);
        // the current flows to the fault and into the load
        let into_line = (out.voltages[1][0] - out.voltages[1][1]) / c(0.02, 0.08);
        assert!(close(into_line, current, 1e-9));
        assert!(close(out.fault_currents[1], into_line, 1e-9));
    }

    #[test]
    fn a_grid_following_converter_feeds_reactive_current_by_its_gain() {
        // a grid-forming converter at row 0 holds the voltage; a grid-following one at row 1
        let admittance = c(0.0, -10.0);
        let mut problem = island(
            Converter {
                row: 0,
                limit: 5.0,
                positive: Positive::GridForming {
                    admittance,
                    voltage: c(1.0, 0.0),
                },
                negative: Negative::Suppressed,
            },
            c(0.01, 0.05),
            c(0.2, -0.05),
        );
        problem.converters.push(Converter {
            row: 1,
            limit: 0.12,
            positive: Positive::GridFollowing {
                rated: 0.1,
                active: 1.0,
                gain: 2.0,
                threshold: 0.9,
                angle: 0.0,
            },
            negative: Negative::Admittance {
                admittance: c(0.2, 0.0),
                share: 0.5,
            },
        });
        // its negative-sequence admittance belongs in the matrix
        let y = c(0.01, 0.05).inv();
        let load = c(0.2, -0.05);
        let extra = c(0.2, 0.0);
        problem.ybus[2] = CscMatrix::from_triplets(
            2,
            2,
            &[(0, 0, y), (1, 0, -y), (0, 1, -y), (1, 1, y + load + extra)],
        );
        let fault = SequenceFault {
            row: 1,
            kind: FaultType::LineToLine,
            impedance: c(0.0, 0.05),
        };
        let out =
            &solve_sequence_faults::<DefaultLu>(&problem, &[fault], &SequenceOptions::default())
                .unwrap()[0];
        assert!(out.converged, "residual {}", out.residual);
        let v1 = out.voltages[1][1];
        let v2 = out.voltages[2][1];
        let [i1, i2] = out.converter_currents[1];
        // Kirchhoff at both rows of the passive network, in both sequences
        let passive = |s: usize, row: usize| {
            let v = &out.voltages[s];
            let own = if row == 1 { load } else { Complex64::ZERO };
            y * (v[row] - v[1 - row]) + own * v[row]
        };
        assert!(close(passive(1, 0), out.converter_currents[0][0], 1e-9));
        assert!(close(passive(1, 1), i1 - out.fault_currents[1], 1e-9));
        assert!(close(passive(2, 1), i2 - out.fault_currents[2], 1e-9));
        assert!(close(passive(2, 0), out.converter_currents[0][1], 1e-9));
        // negative sequence: the admittance, cut to half the limit
        let free = -c(0.2, 0.0) * v2;
        let expected2 = if free.norm() > 0.06 {
            free * (0.06 / free.norm())
        } else {
            free
        };
        assert!(close(i2, expected2, 1e-9));
        // positive sequence: reactive by the gain, active as far as the limit allows, cut to what is left
        let k = 1.2;
        let iq = (2.0 * (0.9 - v1.norm()).max(0.0)).min(k);
        let id = 1.0_f64.min((k * k - iq * iq).max(0.0).sqrt());
        let mut expected1 = c(id, -iq) * 0.1 * Complex64::from_polar(1.0, v1.arg());
        let left = 0.12 - i2.norm();
        if expected1.norm() > left {
            expected1 *= left / expected1.norm();
        }
        assert!(close(i1, expected1, 1e-8), "{i1} {expected1}");
    }

    #[test]
    fn without_a_negative_sequence_path_an_unbalanced_fault_is_refused() {
        let admittance = c(0.0, -10.0);
        let mut problem = island(
            Converter {
                row: 0,
                limit: 1.0,
                positive: Positive::GridForming {
                    admittance,
                    voltage: c(1.0, 0.0),
                },
                negative: Negative::Suppressed,
            },
            c(0.01, 0.05),
            Complex64::ZERO,
        );
        problem.grounded[2] = vec![false; 2];
        let fault = |kind| SequenceFault {
            row: 1,
            kind,
            impedance: Complex64::ZERO,
        };
        let three = solve_sequence_faults::<DefaultLu>(
            &problem,
            &[fault(FaultType::ThreePhase)],
            &SequenceOptions::default(),
        );
        assert!(three.is_ok());
        let two = solve_sequence_faults::<DefaultLu>(
            &problem,
            &[fault(FaultType::LineToLine)],
            &SequenceOptions::default(),
        );
        assert_eq!(
            two.unwrap_err(),
            SequenceError::Undetermined {
                row: 1,
                sequence: 2
            }
        );
    }

    #[test]
    fn the_fault_matrix_of_a_fault_to_earth_without_a_path_is_that_of_a_line_to_line_fault() {
        let z = [None, Some(c(0.1, 0.3)), Some(c(0.12, 0.31))];
        let f = fault_matrix(FaultType::LineToLineToEarth, z);
        let g = fault_matrix(FaultType::LineToLine, z);
        for a in 0..3 {
            for b in 0..3 {
                assert!((f[a][b] - g[a][b]).norm() < 1e-14);
            }
        }
    }
}

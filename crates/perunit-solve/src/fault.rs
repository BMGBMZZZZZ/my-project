//! Three-phase fault currents on a passive network (IEC 60909-0:2016, the
//! equivalent voltage source at the fault location).
//!
//! For a fault at row `k` the current is `c_k / (Z_kk + Z_fault)`, with
//! `Z_kk` the driving-point impedance of the network there: the `k`-th
//! entry of the solution of `Y z = e_k`. The matrix is factorized once and
//! every fault costs one solve. Complex systems are solved as real ones of
//! twice the size, so that every real LU backend serves.
//!
//! Unbalanced faults ([`solve_unbalanced`]) do the same with three
//! networks, one per symmetrical component, and join them at the fault as
//! its kind prescribes.

use std::fmt;

use perunit_numeric::{
    AtOtherFrequency, Complex64, CscMatrix, FaultCurrent, FaultKind, FaultProblem, FaultStudy,
    LARGEST_ROUNDING, SequenceFaultProblem, SourceVoltages, UnbalancedFault, UnbalancedStudy,
    at_frequency,
};

use crate::linear::{LinearError, Pattern, SparseLu};

/// Why fault currents could not be computed.
#[derive(Debug, Clone, PartialEq)]
pub enum FaultError {
    /// A matrix is not `n x n`, or an array does not have one entry per row.
    Shape,
    /// A row asked for, or a current source's row, is not a row of the problem.
    NoSuchRow {
        /// The row.
        row: usize,
    },
    /// A value of the problem is not finite.
    NonFinite {
        /// Name of the offending field.
        field: &'static str,
    },
    /// The admittance matrix is singular: a part of the network has no path
    /// to any source's impedance, or its admittances cancel. The column of a
    /// [`LinearError::Singular`] is a row of the problem in that part.
    Singular(LinearError),
    /// An impedance is so small beside the others that rounding decides what
    /// a fault draws.
    AsGoodAsZero {
        /// A row it is connected to.
        row: usize,
    },
    /// The impedances a fault sees cancel, as an inductance and a
    /// capacitance in resonance do.
    Unlimited {
        /// The row of the fault.
        row: usize,
    },
}

impl FaultError {
    /// The message, with every row called what `name` makes of it.
    pub fn message(&self, name: impl Fn(usize) -> String) -> String {
        match self {
            FaultError::Shape => {
                "the fault problem is not well formed: arrays and matrices differ in size"
                    .to_owned()
            }
            FaultError::NoSuchRow { row } => format!("the fault problem has no row {row}"),
            FaultError::NonFinite { field } => format!(
                "the fault problem is not well formed: `{field}` holds a value that is not finite"
            ),
            FaultError::Singular(LinearError::Singular { column: Some(row) }) => format!(
                "the network cannot be solved for a fault, nothing determines the voltage at {} \
                 during it: no source feeds that part of the network, or its impedances cancel",
                name(*row)
            ),
            FaultError::Singular(source) => {
                format!("the network cannot be solved for a fault: {source}")
            }
            FaultError::AsGoodAsZero { row } => format!(
                "an impedance at {} is as good as zero: beside it the rounding of double precision \
                 decides what a fault draws. Join what it connects (a switch with z_ohm = 0) or \
                 enter a larger one",
                name(*row)
            ),
            FaultError::Unlimited { row } => format!(
                "nothing limits the current of a fault at {}: the impedances it sees cancel, as an \
                 inductance and a capacitance in resonance do",
                name(*row)
            ),
        }
    }
}

impl fmt::Display for FaultError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message(|row| format!("row {row}")))
    }
}

impl std::error::Error for FaultError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            FaultError::Singular(source) => Some(source),
            _ => None,
        }
    }
}

/// The error of a matrix that holds some rows of a problem only, `rows`
/// saying which row of the problem is which of the matrix: with the row of
/// the problem.
pub(crate) fn in_part(err: FaultError, rows: &[Option<usize>]) -> FaultError {
    let of_the_problem = |row: usize| rows.iter().position(|&there| there == Some(row));
    match err {
        FaultError::Singular(LinearError::Singular { column }) => {
            FaultError::Singular(LinearError::Singular {
                column: column.and_then(of_the_problem),
            })
        }
        FaultError::AsGoodAsZero { row } => FaultError::AsGoodAsZero {
            row: of_the_problem(row).expect("every row of the matrix is one of the problem"),
        },
        other => other,
    }
}

/// The matrix of a network factorized, if the impedances that follow from it
/// are any good.
///
/// A diagonal entry is the sum of the admittances at a row, and double
/// precision holds no more than 1e-16 of it. Beside an impedance of next to
/// nothing that is what the others amount to: 3 MVA at 110 kV for one of
/// 1e-12 ohm. The network that is solved is another one then, with a shunt
/// of that size at the row. What such shunts at all rows change of the
/// voltages, `x` with `Y x = shunts` where the voltage is one, is the share
/// by which the impedances are off: no more than [`LARGEST_ROUNDING`], or
/// the network is refused.
///
/// With `4 eps` of its diagonal entry as the shunt of a row, the error in
/// 12 779 random networks with up to 380 such impedances, in chains, stars
/// and meshes, was a twentieth of that share in the median and 0.72 of it at
/// the most.
///
/// The usual impedances are so far from all this that one solve more would
/// be a waste. It is made if a shunt is worth a volt-ampere.
pub(crate) fn factorized<L: SparseLu>(
    matrix: &CscMatrix<Complex64>,
    base_mva: f64,
) -> Result<ComplexLu<L>, FaultError> {
    factorized_after(None, matrix, base_mva)
}

/// The same with the analysis that was made for `before`, a matrix with the
/// same pattern.
fn factorized_after<L: SparseLu>(
    before: Option<ComplexLu<L>>,
    matrix: &CscMatrix<Complex64>,
    base_mva: f64,
) -> Result<ComplexLu<L>, FaultError> {
    /// What a shunt may take at the nominal voltage in any network, in MVA.
    const LEAST_MVA: f64 = 1e-6;
    let mut shunts = vec![0.0; matrix.nrows()];
    // beside the diagonal entry stand as large ones for the same branches
    for (&row, y) in matrix.row_idx().iter().zip(matrix.values()) {
        shunts[row] += 2.0 * f64::EPSILON * y.norm();
    }
    for shunt in &mut shunts {
        if *shunt * base_mva < LEAST_MVA {
            *shunt = 0.0;
        }
    }
    let with_shunt: Vec<usize> = (0..shunts.len()).filter(|&row| shunts[row] > 0.0).collect();
    let lu = match before {
        Some(mut lu) => lu.factorize(matrix).map(|()| lu),
        None => ComplexLu::new(matrix),
    };
    let mut lu = lu.map_err(|source| {
        // It is singular where the elimination ends, which may be anywhere in
        // the part of the network that the impedance is in.
        let part = parts(matrix);
        let there = |row: &&usize| match source {
            LinearError::Singular { column } => {
                column.is_none_or(|column| part[**row] == part[column])
            }
            _ => false,
        };
        let largest = |a: &&usize, b: &&usize| shunts[**a].total_cmp(&shunts[**b]);
        match with_shunt.iter().filter(there).max_by(largest) {
            Some(&row) => FaultError::AsGoodAsZero { row },
            None => FaultError::Singular(source),
        }
    })?;
    if with_shunt.is_empty() {
        return Ok(lu);
    }
    let mut change: Vec<Complex64> = shunts.iter().map(|&shunt| shunt.into()).collect();
    lu.solve_in_place(&mut change)
        .map_err(FaultError::Singular)?;
    // "all below", which a NaN is not
    if change.iter().all(|x| x.norm() <= LARGEST_ROUNDING) {
        return Ok(lu);
    }
    // where a large shunt meets a network that it changes
    let blame = |row: usize| shunts[row] * change[row].norm();
    let row = (with_shunt.into_iter()).max_by(|&a, &b| blame(a).total_cmp(&blame(b)));
    Err(FaultError::AsGoodAsZero {
        row: row.expect("there is a shunt"),
    })
}

/// The part of the network every row is in, as the smallest row of it.
pub(crate) fn parts(y: &CscMatrix<Complex64>) -> Vec<usize> {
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

/// The inverse of the sum of what limits a current; `None` where the terms
/// cancel. What is left of them then is rounding, or less than any data are
/// good for.
pub(crate) fn inverse_sum<const N: usize>(terms: [Complex64; N]) -> Option<Complex64> {
    /// The share of the terms' size up to which their sum is nothing.
    const NOTHING: f64 = 1e-9;
    let sum: Complex64 = terms.iter().sum();
    let size: f64 = terms.iter().map(|term| term.norm()).sum();
    (sum.norm() > NOTHING * size).then(|| sum.inv())
}

/// The matrix of the zero sequence factorized. Every part of it has a way to
/// earth, and yet it can be singular: a coil without resistance that is tuned
/// exactly to the capacitances it compensates carries what they charge by
/// itself. What a fault drives through such a network is nothing, and the
/// voltages are finite; both come out if a loss is added that is no more than
/// rounding.
pub(crate) fn zero_sequence_lu<L: SparseLu>(
    y0: &CscMatrix<Complex64>,
    base_mva: f64,
) -> Result<ComplexLu<L>, FaultError> {
    /// The loss, as a share of what is on the diagonal.
    const LOSS: f64 = 1e-14;
    match factorized(y0, base_mva) {
        Err(FaultError::Singular(LinearError::Singular { .. })) => {
            let mut triplets = Vec::with_capacity(y0.nnz() + y0.ncols());
            for col in 0..y0.ncols() {
                for at in y0.col_range(col) {
                    let (row, y) = (y0.row_idx()[at], y0.values()[at]);
                    let loss = if row == col { LOSS * y.norm() } else { 0.0 };
                    triplets.push((row, col, y + loss));
                }
            }
            let lossy = CscMatrix::from_triplets(y0.nrows(), y0.ncols(), &triplets);
            factorized(&lossy, base_mva)
        }
        other => other,
    }
}

/// A complex matrix factorized as the real matrix `[[G, -B], [B, G]]`.
#[derive(Debug)]
pub struct ComplexLu<L> {
    n: usize,
    lu: L,
    work: Vec<f64>,
}

impl<L: SparseLu> ComplexLu<L> {
    /// Analyses the pattern of `matrix`, which has to be square, and
    /// factorizes it.
    pub fn new(matrix: &CscMatrix<Complex64>) -> Result<Self, LinearError> {
        let n = matrix.nrows();
        let mut col_ptr = Vec::with_capacity(2 * n + 1);
        let mut row_idx = Vec::with_capacity(4 * matrix.nnz());
        col_ptr.push(0);
        // columns of the real parts of the unknowns, then of the imaginary
        // parts, each with the real parts of the equations above the others
        for col in (0..n).chain(0..n) {
            let rows = &matrix.row_idx()[matrix.col_range(col)];
            row_idx.extend(rows);
            row_idx.extend(rows.iter().map(|row| row + n));
            col_ptr.push(row_idx.len());
        }
        let lu = L::analyze(Pattern {
            n: 2 * n,
            col_ptr: &col_ptr,
            row_idx: &row_idx,
        });
        let mut new = Self {
            n,
            lu: lu.map_err(|err| of_complex(err, n))?,
            work: vec![0.0; 2 * n],
        };
        new.factorize(matrix)?;
        Ok(new)
    }

    /// Factorizes another matrix with the pattern of the first.
    pub fn factorize(&mut self, matrix: &CscMatrix<Complex64>) -> Result<(), LinearError> {
        let mut values = Vec::with_capacity(4 * matrix.nnz());
        let entries = |col| matrix.values()[matrix.col_range(col)].iter();
        for col in 0..self.n {
            values.extend(entries(col).map(|y| y.re));
            values.extend(entries(col).map(|y| y.im));
        }
        for col in 0..self.n {
            values.extend(entries(col).map(|y| -y.im));
            values.extend(entries(col).map(|y| y.re));
        }
        let done = self.lu.factorize_afresh(&values);
        done.map_err(|err| of_complex(err, self.n))
    }

    /// Solves `A x = b` in place.
    pub fn solve_in_place(&mut self, rhs: &mut [Complex64]) -> Result<(), LinearError> {
        let n = self.n;
        for (k, value) in rhs.iter().enumerate() {
            self.work[k] = value.re;
            self.work[k + n] = value.im;
        }
        self.lu.solve_in_place(&mut self.work)?;
        for (k, value) in rhs.iter_mut().enumerate() {
            *value = Complex64::new(self.work[k], self.work[k + n]);
        }
        Ok(())
    }

    /// The column `col` of the inverse.
    pub fn inverse_column(&mut self, col: usize) -> Result<Vec<Complex64>, LinearError> {
        let mut out = vec![Complex64::ZERO; self.n];
        self.inverse_column_into(col, &mut out)?;
        Ok(out)
    }

    /// Writes the column `col` of the inverse into `out`.
    pub fn inverse_column_into(
        &mut self,
        col: usize,
        out: &mut [Complex64],
    ) -> Result<(), LinearError> {
        out.fill(Complex64::ZERO);
        out[col] = Complex64::ONE;
        self.solve_in_place(out)
    }
}

/// The real and the imaginary part of an unknown are two columns of the real
/// matrix, and one of the `n` of the complex one.
fn of_complex(err: LinearError, n: usize) -> LinearError {
    match err {
        LinearError::Singular { column } => LinearError::Singular {
            column: column.map(|column| column % n),
        },
        other => other,
    }
}

/// The network of a [`FaultProblem`], factorized.
struct Networks<'a, L> {
    problem: &'a FaultProblem,
    lu: ComplexLu<L>,
}

fn is_finite(z: &Complex64) -> bool {
    z.re.is_finite() && z.im.is_finite()
}

impl<'a, L: SparseLu> Networks<'a, L> {
    /// Checks `problem` and the `rows` to be faulted, and factorizes the
    /// matrix at the frequency of the network.
    fn new(problem: &'a FaultProblem, rows: &[usize]) -> Result<Self, FaultError> {
        let n = problem.n_bus();
        let square = |m: &CscMatrix<Complex64>| m.nrows() == n && m.ncols() == n;
        let other = &problem.other_frequencies;
        if !square(&problem.ybus)
            || !other.iter().all(|other| square(&other.ybus))
            || problem.fault_impedance.len() != n
        {
            return Err(FaultError::Shape);
        }
        for (field, ok) in [
            ("ybus", problem.ybus.values().iter().all(is_finite)),
            (
                "other_frequencies",
                other.iter().all(|other| {
                    is_finite(&other.ratio) && other.ybus.values().iter().all(is_finite)
                }),
            ),
            (
                "voltage_factor",
                problem.voltage_factor.iter().all(|c| c.is_finite()),
            ),
            (
                "fault_impedance",
                problem.fault_impedance.iter().all(is_finite),
            ),
            (
                "current_sources",
                problem.current_sources.iter().all(|source| {
                    source.magnitude.is_finite() && source.angle.is_none_or(f64::is_finite)
                }),
            ),
        ] {
            if !ok {
                return Err(FaultError::NonFinite { field });
            }
        }
        if let Some(&row) = rows
            .iter()
            .chain(problem.current_sources.iter().map(|source| &source.row))
            .chain(&problem.observed)
            .chain(&problem.observed_at_other_frequencies)
            .find(|&&row| row >= n)
        {
            return Err(FaultError::NoSuchRow { row });
        }
        Ok(Self {
            problem,
            lu: factorized(&problem.ybus, problem.base_mva)?,
        })
    }

    /// What a fault at each of the `rows` sees at the other frequencies. The
    /// reactance of the fault itself is one of those that are scaled.
    ///
    /// There can be some dozens of frequencies and thousands of rows. The
    /// matrices are factorized one after the other, all by the analysis of the
    /// first if they have its pattern, and none is kept.
    fn at_other_frequencies(
        &self,
        rows: &[usize],
    ) -> Result<Vec<Vec<AtOtherFrequency>>, FaultError> {
        let problem = self.problem;
        let count = problem.other_frequencies.len();
        let mut there: Vec<_> = rows.iter().map(|_| Vec::with_capacity(count)).collect();
        let mut column = vec![Complex64::ZERO; problem.n_bus()];
        let mut before: Option<(&CscMatrix<Complex64>, ComplexLu<L>)> = None;
        for other in &problem.other_frequencies {
            let matrix = &other.ybus;
            let has_its_pattern = |(before, _): &(&CscMatrix<Complex64>, _)| {
                (before.col_ptr(), before.row_idx()) == (matrix.col_ptr(), matrix.row_idx())
            };
            let lu = before.take().filter(has_its_pattern).map(|(_, lu)| lu);
            let mut lu = factorized_after(lu, matrix, problem.base_mva)?;
            for (&row, there) in rows.iter().zip(&mut there) {
                lu.inverse_column_into(row, &mut column)
                    .map_err(FaultError::Singular)?;
                let zf = at_frequency(problem.fault_impedance[row], other.ratio);
                there.push(AtOtherFrequency {
                    impedance: column[row] + zf,
                    transfer: entries(&column, &problem.observed_at_other_frequencies),
                });
            }
            before = Some((matrix, lu));
        }
        Ok(there)
    }

    /// What the current sources do on their own: one solve for every row
    /// that has some.
    fn what_sources_raise(&mut self) -> Result<SourceVoltages, FaultError> {
        let sources = &self.problem.current_sources;
        let n = self.problem.n_bus();
        let mut raised = SourceVoltages {
            currents: vec![Complex64::ZERO; sources.len()],
            voltages: vec![Complex64::ZERO; n],
            magnitudes: vec![0.0; n],
        };
        let mut in_order: Vec<usize> = (0..sources.len()).collect();
        in_order.sort_by_key(|&k| sources[k].row);
        for at_row in in_order.chunk_by(|&a, &b| sources[a].row == sources[b].row) {
            let row = sources[at_row[0]].row;
            let column = self.lu.inverse_column(row).map_err(FaultError::Singular)?;
            let by_network = -column[row].arg();
            let mut current = Complex64::ZERO;
            let mut magnitude = 0.0;
            for &k in at_row {
                let angle = sources[k].angle.unwrap_or(by_network);
                raised.currents[k] = Complex64::from_polar(sources[k].magnitude, angle);
                current += raised.currents[k];
                magnitude += sources[k].magnitude.abs();
            }
            for (k, z) in column.iter().enumerate() {
                raised.voltages[k] += z * current;
                raised.magnitudes[k] += z.norm() * magnitude;
            }
        }
        Ok(raised)
    }
}

/// The entries of `column` at the rows `observed`.
fn entries(column: &[Complex64], observed: &[usize]) -> Vec<Complex64> {
    observed.iter().map(|&row| column[row]).collect()
}

/// The fault currents of `problem`, each row of `rows` faulted on its own.
///
/// # Errors
///
/// A problem that is not well formed, a row that does not exist, a singular
/// matrix, an impedance that is as good as zero, or a fault whose current
/// nothing limits.
pub fn solve_faults<L: SparseLu>(
    problem: &FaultProblem,
    rows: &[usize],
) -> Result<FaultStudy, FaultError> {
    let mut networks: Networks<'_, L> = Networks::new(problem, rows)?;
    let sources = networks.what_sources_raise()?;
    let at_other_frequencies = networks.at_other_frequencies(rows)?;
    let mut faults = Vec::with_capacity(rows.len());
    for (&row, at_other_frequencies) in rows.iter().zip(at_other_frequencies) {
        let column = networks
            .lu
            .inverse_column(row)
            .map_err(FaultError::Singular)?;
        let zf = problem.fault_impedance[row];
        let impedance = column[row] + zf;
        if inverse_sum([column[row], zf]).is_none() {
            return Err(FaultError::Unlimited { row });
        }
        faults.push(FaultCurrent {
            row,
            impedance,
            from_voltage_source: Complex64::new(problem.voltage_factor[row], 0.0) / impedance,
            from_current_sources: sources.voltages[row] / impedance,
            from_current_sources_by_magnitude: sources.magnitudes[row] / impedance.norm(),
            at_other_frequencies,
            transfer: entries(&column, &problem.observed),
        });
    }
    Ok(FaultStudy { faults, sources })
}

/// The unbalanced faults of `problem` of one kind, each row of `rows`
/// faulted on its own.
///
/// With `E = c` the voltage factor at the row and every impedance
/// including that of the fault:
///
/// * three-phase: `I1 = E / Z1`, as in [`solve_faults`];
/// * line to earth: `I1 = I2 = I0 = E / (Z1 + Z2 + Z0)`;
/// * line to line: `I1 = -I2 = E / (Z1 + Z2)`;
/// * line to line to earth: `I1 = E (Z2 + Z0) / D`, `I2 = -E Z0 / D`,
///   `I0 = -E Z2 / D` with `D = Z1 Z2 + Z1 Z0 + Z2 Z0`, which is finite
///   where `Z2` and `Z0` cancel.
///
/// Where zero-sequence current has no way back, a line-to-earth fault
/// carries no current and a line-to-line-to-earth fault is a line-to-line
/// fault.
///
/// # Errors
///
/// A problem that is not well formed, a row that does not exist, a singular
/// matrix, an impedance that is as good as zero, or a fault whose current
/// nothing limits.
pub fn solve_unbalanced<L: SparseLu>(
    problem: &SequenceFaultProblem,
    kind: FaultKind,
    rows: &[usize],
) -> Result<UnbalancedStudy, FaultError> {
    let n = problem.n_bus();
    let m = problem.y0.nrows();
    let positive = &problem.positive;
    let square = |matrix: &CscMatrix<Complex64>, size: usize| {
        matrix.nrows() == size && matrix.ncols() == size
    };
    if !square(&problem.y2, n) || !square(&problem.y0, m) || problem.zero_row.len() != n {
        return Err(FaultError::Shape);
    }
    // every row of the zero-sequence matrix belongs to one row of the problem
    let mut taken = vec![false; m];
    for &row in problem.zero_row.iter().flatten() {
        if row >= m || std::mem::replace(&mut taken[row], true) {
            return Err(FaultError::Shape);
        }
    }
    if taken.contains(&false) {
        return Err(FaultError::Shape);
    }
    for (field, matrix) in [("y2", &problem.y2), ("y0", &problem.y0)] {
        if !matrix.values().iter().all(is_finite) {
            return Err(FaultError::NonFinite { field });
        }
    }
    let mut networks: Networks<'_, L> = Networks::new(positive, rows)?;
    let singular = FaultError::Singular;
    let mut lu2: ComplexLu<L> = factorized(&problem.y2, positive.base_mva)?;
    let mut lu0: Option<ComplexLu<L>> = if m == 0 {
        None
    } else {
        let lu0 = zero_sequence_lu(&problem.y0, positive.base_mva);
        Some(lu0.map_err(|err| in_part(err, &problem.zero_row))?)
    };
    let sources = networks.what_sources_raise()?;
    let at_other_frequencies = networks.at_other_frequencies(rows)?;

    let mut faults = Vec::with_capacity(rows.len());
    for (&row, at_other_frequencies) in rows.iter().zip(at_other_frequencies) {
        let zf = positive.fault_impedance[row];
        let e = Complex64::new(positive.voltage_factor[row], 0.0);
        let column1 = networks.lu.inverse_column(row).map_err(singular)?;
        let column2 = lu2.inverse_column(row).map_err(singular)?;
        let column0 = match (problem.zero_row[row], lu0.as_mut()) {
            (Some(zero), Some(lu)) => Some(lu.inverse_column(zero).map_err(singular)?),
            _ => None,
        };
        let (own1, own2) = (column1[row], column2[row]);
        let own0 = match (&column0, problem.zero_row[row]) {
            (Some(column), Some(zero)) => Some(column[zero]),
            _ => None,
        };
        let (z1, z2, z0) = (own1 + zf, own2 + zf, own0.map(|own0| own0 + zf));
        let none = Complex64::ZERO;
        let i = match (kind, own0, z0) {
            (FaultKind::ThreePhase, ..) => inverse_sum([own1, zf]).map(|y| [none, e * y, none]),
            (FaultKind::LineToEarth, Some(own0), _) => {
                inverse_sum([own1, own2, own0, 3.0 * zf]).map(|y| [e * y; 3])
            }
            (FaultKind::LineToEarth, ..) => Some([none; 3]),
            (FaultKind::LineToLineToEarth, _, Some(z0)) => inverse_sum([z1 * z2, z1 * z0, z2 * z0])
                .map(|y| [-e * z2 * y, e * (z2 + z0) * y, -e * z0 * y]),
            (FaultKind::LineToLine | FaultKind::LineToLineToEarth, ..) => {
                inverse_sum([own1, own2, 2.0 * zf]).map(|y| [none, e * y, -e * y])
            }
        };
        let i = i.ok_or(FaultError::Unlimited { row })?;
        let observed = &positive.observed;
        let zero = observed
            .iter()
            .map(|&row| match (&column0, problem.zero_row[row]) {
                (Some(column), Some(zero)) => column[zero],
                _ => none,
            })
            .collect();
        faults.push(UnbalancedFault {
            row,
            kind,
            z: [z1, z2],
            z0,
            i,
            at_other_frequencies,
            transfer: [
                zero,
                entries(&column1, observed),
                entries(&column2, observed),
            ],
        });
    }
    Ok(UnbalancedStudy { faults, sources })
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::linear::DefaultLu;
    use perunit_numeric::{CurrentSource, OtherFrequency, phases, r_over_x};

    /// A feeder of impedance `zq` at row 0 and a line `zl` to row 1, and the
    /// same at `ratio` times the frequency.
    fn feeder(zq: Complex64, zl: Complex64, ratio: impl Into<Complex64>) -> FaultProblem {
        let matrix = |zq: Complex64, zl: Complex64| {
            let (yq, yl) = (zq.inv(), zl.inv());
            CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, yq + yl), (1, 0, -yl), (0, 1, -yl), (1, 1, yl)],
            )
        };
        let ratio = ratio.into();
        let at = |z: Complex64| at_frequency(z, ratio);
        FaultProblem {
            base_mva: 100.0,
            ybus: matrix(zq, zl),
            other_frequencies: vec![OtherFrequency {
                ratio,
                ybus: matrix(at(zq), at(zl)),
            }],
            voltage_factor: vec![1.1, 1.1],
            fault_impedance: vec![Complex64::ZERO; 2],
            current_sources: Vec::new(),
            observed: vec![0, 1],
            observed_at_other_frequencies: vec![0],
        }
    }

    #[test]
    fn a_fault_sees_the_impedances_in_series() {
        let (zq, zl) = (Complex64::new(0.002, 0.02), Complex64::new(0.05, 0.04));
        let problem = feeder(zq, zl, 0.4);
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1]).unwrap();
        let [near, far] = &study.faults[..] else {
            panic!()
        };
        assert!((near.impedance - zq).norm() < 1e-15);
        assert!((far.impedance - (zq + zl)).norm() < 1e-15);
        assert!((far.from_voltage_source - 1.1 / (zq + zl)).norm() < 1e-12);
        // at another frequency too, a complex one as well
        for ratio in [0.4.into(), Complex64::new(-0.3, 1.7)] {
            let problem = feeder(zq, zl, ratio);
            let study = solve_faults::<DefaultLu>(&problem, &[1]).unwrap();
            let [there] = &study.faults[0].at_other_frequencies[..] else {
                panic!()
            };
            assert!((there.impedance - at_frequency(zq + zl, ratio)).norm() < 1e-15);
            assert!((there.transfer[0] - at_frequency(zq, ratio)).norm() < 1e-15);
        }
        // during the fault the voltage at the fault is zero, and nearer the
        // feeder what the line's impedance holds
        let v: Vec<Complex64> = far
            .transfer
            .iter()
            .map(|z| 1.1 - z * far.from_voltage_source)
            .collect();
        assert!(v[1].norm() < 1e-12);
        assert!((v[0] - far.from_voltage_source * zl).norm() < 1e-12);

        // an impedance of the fault itself is in series too
        let mut problem = problem;
        problem.fault_impedance[1] = Complex64::new(0.01, 0.0);
        let study = solve_faults::<DefaultLu>(&problem, &[1]).unwrap();
        assert!((study.faults[0].impedance - (zq + zl + 0.01)).norm() < 1e-15);
    }

    /// Impedances in ohm at 110 kV between two rows, or from one to earth.
    fn passive(n: usize, impedances: &[(usize, Option<usize>, Complex64)]) -> FaultProblem {
        let mut entries = Vec::new();
        for &(a, b, z_ohm) in impedances {
            let y = 12_100.0 / z_ohm;
            entries.push((a, a, y));
            if let Some(b) = b {
                entries.extend([(b, b, y), (a, b, -y), (b, a, -y)]);
            }
        }
        FaultProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(n, n, &entries),
            other_frequencies: Vec::new(),
            voltage_factor: vec![1.1; n],
            fault_impedance: vec![Complex64::ZERO; n],
            current_sources: Vec::new(),
            observed: (0..n).collect(),
            observed_at_other_frequencies: Vec::new(),
        }
    }

    #[test]
    fn beside_next_to_no_impedance_a_fault_is_right_or_refused() {
        // Lines at random, and joints of next to no impedance: right is what
        // comes out with the rows that they join as one.
        let mut state = 5u64;
        let mut random = || {
            state = state
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            (state >> 33) as f64 / (1u64 << 31) as f64
        };
        let grid = Complex64::new(1.0, 10.0);
        let (mut right, mut refused, mut worst) = (0, 0, 0.0f64);
        for round in 0..3000 {
            let n = 3 + 10f64.powf(2.0 * random()) as usize;
            let next_to_nothing = 10f64.powf(-6.0 - 12.0 * random());
            let share = 0.2 + 0.8 * random();
            let mut at = vec![0];
            let mut joints = Vec::new();
            let (mut all, mut lines) = (vec![(0, None, grid)], vec![(0, None, grid)]);
            for k in 1..n {
                // in a tree, a chain or a star
                let to = match round % 3 {
                    0 => (random() * k as f64) as usize,
                    1 => k - 1,
                    _ => usize::from(k > 1),
                };
                let angle = 1.57 * random();
                if k > 1 && random() < share {
                    let z = Complex64::from_polar(next_to_nothing * (0.3 + random()), angle);
                    all.push((k, Some(to), z));
                    joints.extend([k, to]);
                    at.push(at[to]);
                } else {
                    let z = Complex64::from_polar(10f64.powf(3.0 * random() - 2.0), angle);
                    let new = at.iter().max().unwrap() + 1;
                    all.push((k, Some(to), z));
                    lines.push((new, Some(at[to]), z));
                    at.push(new);
                }
            }
            for _ in 0..n / 2 {
                let [a, b] = [(); 2].map(|()| (random() * n as f64) as usize);
                let z = Complex64::from_polar(10f64.powf(3.0 * random() - 2.0), 1.57 * random());
                if at[a] != at[b] {
                    all.push((a, Some(b), z));
                    lines.push((at[a], Some(at[b]), z));
                }
            }
            let rows: Vec<usize> = (0..n).collect();
            let joined = passive(at.iter().max().unwrap() + 1, &lines);
            let joined = solve_faults::<DefaultLu>(&joined, &at).unwrap();
            match solve_faults::<DefaultLu>(&passive(n, &all), &rows) {
                Ok(study) => {
                    right += 1;
                    for (fault, expected) in study.faults.iter().zip(&joined.faults) {
                        for (row, z) in fault.transfer.iter().enumerate() {
                            let off = (z - expected.transfer[at[row]]).norm();
                            worst = worst.max(off / expected.impedance.norm());
                        }
                    }
                }
                Err(FaultError::AsGoodAsZero { row }) => {
                    refused += 1;
                    assert!(
                        joints.contains(&row) && next_to_nothing < 1e-8,
                        "{next_to_nothing}"
                    );
                }
                Err(other) => panic!("{other}"),
            }
        }
        assert!(right > 1000 && refused > 1000, "{right}, {refused}");
        assert!((1e-5..LARGEST_ROUNDING).contains(&worst), "{worst}");
    }

    #[test]
    fn a_large_or_a_small_admittance_that_does_no_harm_is_not_refused() {
        let line = Complex64::new(0.1, 0.4);
        // a grid as strong as can be, and a part of the network that hangs
        // on next to no admittance
        let grid = Complex64::new(0.0, 1e-13);
        let hardly = Complex64::new(1e13, 0.0);
        let problem = passive(
            4,
            &[
                (0, None, grid),
                (1, Some(0), line),
                (2, Some(1), hardly),
                (3, Some(2), line),
            ],
        );
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1, 2, 3]).unwrap();
        for (fault, z_ohm) in study.faults.iter().zip([grid, line, hardly, hardly]) {
            let off = fault.impedance * 12_100.0 - z_ohm;
            assert!(off.norm() < 0.05 * z_ohm.norm(), "{fault:?}");
        }
        // next to no capacitance against earth in the zero sequence
        let positive = passive(
            2,
            &[(0, None, Complex64::new(1.0, 10.0)), (1, Some(0), line)],
        );
        let capacitance = Complex64::new(0.0, -1e15);
        let zero = passive(2, &[(0, Some(1), line), (1, None, capacitance)]);
        let problem = SequenceFaultProblem {
            y2: positive.ybus.clone(),
            positive,
            y0: zero.ybus,
            zero_row: vec![Some(0), Some(1)],
        };
        let study = solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToEarth, &[1]).unwrap();
        assert!(study.faults[0].earth_current().norm() < 1e-9);
        assert!((study.faults[0].transfer[0][1] * study.faults[0].i[0] - 1.1).norm() < 1e-9);
    }

    #[test]
    fn next_to_no_impedance_is_found_in_every_network() {
        let (grid, line) = (Complex64::new(1.0, 10.0), Complex64::new(0.1, 0.4));
        let next_to_nothing = Complex64::new(0.0, 1e-14);
        let with = |joint: Complex64| {
            passive(
                3,
                &[(0, None, grid), (1, Some(0), line), (2, Some(1), joint)],
            )
        };
        let solved = |[zero, positive, negative]: [Complex64; 3]| {
            let problem = SequenceFaultProblem {
                positive: with(positive),
                y2: with(negative).ybus,
                // the first row has no place in the zero sequence
                y0: passive(2, &[(0, None, grid), (1, Some(0), zero)]).ybus,
                zero_row: vec![None, Some(0), Some(1)],
            };
            solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToEarth, &[1])
        };
        assert!(solved([line; 3]).is_ok());
        for sequence in 0..3 {
            let mut joints = [line; 3];
            joints[sequence] = next_to_nothing;
            let err = solved(joints).unwrap_err();
            assert!(matches!(err, FaultError::AsGoodAsZero { row: 1 | 2 }));
        }
        // and at another frequency, where it alone is that small
        let mut problem = with(line);
        problem.other_frequencies.push(OtherFrequency {
            ratio: 0.4.into(),
            ybus: with(next_to_nothing).ybus,
        });
        let err = solve_faults::<DefaultLu>(&problem, &[0]).unwrap_err();
        assert!(matches!(err, FaultError::AsGoodAsZero { row: 1 | 2 }));
        assert_eq!(
            FaultError::AsGoodAsZero { row: 2 }.to_string(),
            "an impedance at row 2 is as good as zero: beside it the rounding of double precision \
             decides what a fault draws. Join what it connects (a switch with z_ohm = 0) or enter \
             a larger one"
        );
    }

    #[test]
    fn a_current_source_feeds_the_fault_at_its_own_row_in_full() {
        let (zq, zl) = (Complex64::new(0.002, 0.02), Complex64::new(0.05, 0.04));
        let mut problem = feeder(zq, zl, 0.4);
        problem.current_sources = vec![CurrentSource {
            row: 1,
            magnitude: 0.3,
            angle: None,
        }];
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1]).unwrap();
        // at its own row all of it; at the feeder what the divider leaves
        assert!((study.faults[1].from_current_sources.norm() - 0.3).abs() < 1e-12);
        assert!((study.faults[0].from_current_sources.norm() - 0.3).abs() < 1e-12);
        // its angle is the negative of the impedance's at its row
        assert!((study.sources.currents[0].arg() + (zq + zl).arg()).abs() < 1e-12);
        problem.current_sources[0].angle = Some(-0.5);
        let study = solve_faults::<DefaultLu>(&problem, &[1]).unwrap();
        assert!((study.sources.currents[0].arg() + 0.5).abs() < 1e-12);
    }

    #[test]
    fn the_networks_at_other_frequencies_need_not_have_the_same_entries() {
        // the analysis of one factorization serves for the next only where it
        // fits: in the middle the line is not there
        let mut problem = feeder(ZQ, ZL, 0.4);
        problem.observed_at_other_frequencies = vec![0, 1];
        let alone = [(0, 0, ZQ.inv()), (1, 1, ZL.inv())];
        problem.other_frequencies.push(OtherFrequency {
            ratio: Complex64::ONE,
            ybus: CscMatrix::from_triplets(2, 2, &alone),
        });
        let mut last = feeder(ZQ, ZL, 0.1).other_frequencies;
        problem.other_frequencies.append(&mut last);
        let study = solve_faults::<DefaultLu>(&problem, &[1, 0]).unwrap();
        for fault in &study.faults {
            assert_eq!(fault.at_other_frequencies.len(), 3);
            for (k, there) in fault.at_other_frequencies.iter().enumerate() {
                let mut one = problem.clone();
                one.other_frequencies = vec![problem.other_frequencies[k].clone()];
                let by_itself = solve_faults::<DefaultLu>(&one, &[fault.row]).unwrap();
                assert_eq!(
                    by_itself.faults[0].at_other_frequencies,
                    std::slice::from_ref(there)
                );
            }
        }
        let there = &study.faults[0].at_other_frequencies;
        assert!((there[0].impedance - at_frequency(ZQ + ZL, 0.4.into())).norm() < 1e-14);
        assert!((there[1].impedance - ZL).norm() < 1e-14);
        assert_eq!(there[1].transfer[0], Complex64::ZERO);
    }

    #[test]
    fn a_network_at_another_frequency_is_solved_as_if_it_were_the_only_one() {
        // A meshed network whose branches are resistances, reactances and
        // everything between: at one frequency the ones are large, at the next
        // the others. Only the pattern may be taken over from one to the next.
        let n = 40;
        let mut branches = vec![(0, None, Complex64::new(0.1, 1.0))];
        for k in 1..n {
            let z = Complex64::from_polar(10f64.powi((k * 7 % 5) as i32 - 2), 0.4 * (k % 5) as f64);
            branches.push((k, Some(k - 1), z));
            branches.push((k, Some(k * 13 % k), z * 3.0));
        }
        let ratios = [
            Complex64::new(1e-6, 0.0),
            Complex64::new(0.0, 300.0),
            Complex64::new(-0.2, 1e-3),
            Complex64::new(1e4, 1e4),
        ];
        let at = |ratio: Complex64| {
            let there = branches
                .iter()
                .map(|&(a, b, z)| (a, b, at_frequency(z, ratio)));
            OtherFrequency {
                ratio,
                ybus: passive(n, &there.collect::<Vec<_>>()).ybus,
            }
        };
        let mut problem = passive(n, &branches);
        problem.observed_at_other_frequencies = (0..n).collect();
        problem.other_frequencies = ratios.map(at).to_vec();
        let together = solve_faults::<DefaultLu>(&problem, &[n - 1]).unwrap();
        for (k, ratio) in ratios.into_iter().enumerate() {
            problem.other_frequencies = vec![at(ratio)];
            let alone = solve_faults::<DefaultLu>(&problem, &[n - 1]).unwrap();
            let [together, alone] = [(&together, k), (&alone, 0)]
                .map(|(study, k)| study.faults[0].at_other_frequencies[k].clone());
            assert_eq!(together, alone, "{ratio}");
        }
    }

    #[test]
    fn what_is_not_asked_for_is_not_there() {
        let mut problem = sequences(ZQ * 3.0, ZL * 4.0, [true, true]);
        problem.positive.observed = vec![1];
        let lower = feeder(ZQ, ZL, 0.1).other_frequencies.remove(0);
        problem.positive.other_frequencies.push(lower);
        let three = solve_faults::<DefaultLu>(&problem.positive, &[1]).unwrap();
        let two = solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLine, &[1]).unwrap();
        let (three, two) = (&three.faults[0], &two.faults[0]);
        let z = ZQ + ZL;
        assert_eq!(three.transfer.len(), 1);
        assert!((three.transfer[0] - z).norm() < 1e-14);
        assert!((two.transfer[1][0] - z).norm() < 1e-14);
        assert_eq!(three.at_other_frequencies.len(), 2);
        for (there, ratio) in three.at_other_frequencies.iter().zip([0.4, 0.1]) {
            assert!((there.impedance - at_frequency(z, ratio.into())).norm() < 1e-14);
            assert_eq!(there.transfer.len(), 1);
        }
        assert_eq!(two.at_other_frequencies, three.at_other_frequencies);

        problem.positive.observed.clear();
        problem.positive.observed_at_other_frequencies.clear();
        let three = solve_faults::<DefaultLu>(&problem.positive, &[1]).unwrap();
        assert!(three.faults[0].transfer.is_empty());
        assert!(three.faults[0].at_other_frequencies[1].transfer.is_empty());
        problem.positive.other_frequencies.clear();
        let three = solve_faults::<DefaultLu>(&problem.positive, &[1]).unwrap();
        assert!(three.faults[0].at_other_frequencies.is_empty());
        // a row that is to be observed has to exist
        let of_the_network = FaultProblem {
            observed: vec![2],
            ..problem.positive.clone()
        };
        let elsewhere = FaultProblem {
            observed_at_other_frequencies: vec![2],
            ..problem.positive
        };
        for bad in [of_the_network, elsewhere] {
            assert_eq!(
                solve_faults::<DefaultLu>(&bad, &[1]).unwrap_err(),
                FaultError::NoSuchRow { row: 2 }
            );
        }
    }

    #[test]
    fn what_cannot_be_solved_is_an_error() {
        let (zq, zl) = (Complex64::new(0.002, 0.02), Complex64::new(0.05, 0.04));
        let problem = feeder(zq, zl, 0.4);
        assert_eq!(
            solve_faults::<DefaultLu>(&problem, &[2]).unwrap_err(),
            FaultError::NoSuchRow { row: 2 }
        );
        let mut bad = problem.clone();
        bad.voltage_factor[0] = f64::NAN;
        assert_eq!(
            solve_faults::<DefaultLu>(&bad, &[0]).unwrap_err(),
            FaultError::NonFinite {
                field: "voltage_factor"
            }
        );
        let mut bad = problem.clone();
        bad.fault_impedance.pop();
        assert_eq!(
            solve_faults::<DefaultLu>(&bad, &[0]).unwrap_err(),
            FaultError::Shape
        );
        // nothing feeds the network
        let yl = zl.inv();
        let mut bad = problem;
        bad.ybus =
            CscMatrix::from_triplets(2, 2, &[(0, 0, yl), (1, 0, -yl), (0, 1, -yl), (1, 1, yl)]);
        let error = solve_faults::<DefaultLu>(&bad, &[0]).unwrap_err();
        assert!(matches!(
            error,
            FaultError::Singular(LinearError::Singular {
                column: Some(0 | 1)
            })
        ));
        assert!(
            error
                .message(|_| "bus 7".to_owned())
                .contains("nothing determines the voltage at bus 7 during it")
        );
    }

    /// The feeder of the other tests in three sequences: the zero sequence
    /// with impedances `z0q` and `z0l`, and only at the rows given.
    fn sequences(z0q: Complex64, z0l: Complex64, earthed: [bool; 2]) -> SequenceFaultProblem {
        let (zq, zl) = (Complex64::new(0.002, 0.02), Complex64::new(0.05, 0.04));
        let positive = feeder(zq, zl, 0.4);
        let (yq, yl) = (z0q.inv(), z0l.inv());
        let (y0, zero_row) = match earthed {
            [true, true] => (
                CscMatrix::from_triplets(
                    2,
                    2,
                    &[(0, 0, yq + yl), (1, 0, -yl), (0, 1, -yl), (1, 1, yl)],
                ),
                vec![Some(0), Some(1)],
            ),
            [true, false] => (
                CscMatrix::from_triplets(1, 1, &[(0, 0, yq)]),
                vec![Some(0), None],
            ),
            _ => (CscMatrix::from_triplets(0, 0, &[]), vec![None, None]),
        };
        SequenceFaultProblem {
            y2: positive.ybus.clone(),
            positive,
            y0,
            zero_row,
        }
    }

    const ZQ: Complex64 = Complex64::new(0.002, 0.02);
    const ZL: Complex64 = Complex64::new(0.05, 0.04);

    #[test]
    fn with_equal_sequence_impedances_a_line_to_earth_fault_is_a_three_phase_fault() {
        let problem = sequences(ZQ, ZL, [true, true]);
        let three = solve_faults::<DefaultLu>(&problem.positive, &[0, 1]).unwrap();
        let one = solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToEarth, &[0, 1])
            .unwrap()
            .faults;
        for (one, three) in one.iter().zip(&three.faults) {
            let [a, b, c] = one.phase_currents();
            assert!((a - three.from_voltage_source).norm() < 1e-12);
            assert!(b.norm() < 1e-12 && c.norm() < 1e-12);
            assert!((one.earth_current() - a).norm() < 1e-12);
            assert!((one.initial_current() - three.from_voltage_source.norm()).abs() < 1e-12);
            assert_eq!(one.at_other_frequencies, three.at_other_frequencies);
        }
    }

    #[test]
    fn a_line_to_line_fault_is_the_three_phase_fault_times_half_the_root_of_three() {
        let problem = sequences(ZQ * 3.0, ZL * 4.0, [true, true]);
        let three = solve_faults::<DefaultLu>(&problem.positive, &[1]).unwrap();
        let two = &solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLine, &[1])
            .unwrap()
            .faults[0];
        let [a, b, c] = two.phase_currents();
        let expected = three.faults[0].from_voltage_source.norm() * 3.0_f64.sqrt() / 2.0;
        assert!(a.norm() < 1e-12 && (b + c).norm() < 1e-12);
        assert!((b.norm() - expected).abs() < 1e-12);
        assert!((two.initial_current() - expected).abs() < 1e-12);
        assert_eq!(two.earth_current(), Complex64::ZERO);
    }

    #[test]
    fn a_line_to_line_to_earth_fault_by_hand() {
        let (z0q, z0l) = (ZQ * 3.0, ZL * 4.0);
        let problem = sequences(z0q, z0l, [true, true]);
        let fault = &solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLineToEarth, &[1])
            .unwrap()
            .faults[0];
        let (z1, z0) = (ZQ + ZL, z0q + z0l);
        assert!((fault.z[0] - z1).norm() < 1e-14 && (fault.z[1] - z1).norm() < 1e-14);
        assert!((fault.z0.unwrap() - z0).norm() < 1e-14);
        let i1 = 1.1 / (z1 + z1 * z0 / (z1 + z0));
        assert!((fault.i[1] - i1).norm() < 1e-12);
        let [a, b, c] = fault.phase_currents();
        // the sound phase carries nothing; what the two others carry goes to earth
        assert!(a.norm() < 1e-12);
        assert!((b + c - fault.earth_current()).norm() < 1e-12);
        // IEC 60909-0, equation (9): |IkE2E| = sqrt(3) c / |Z1 + 2 Z0| for Z2 = Z1
        let earth = 3.0_f64.sqrt() * 1.1 / (z1 + z0 * 2.0).norm() * 3.0_f64.sqrt();
        assert!((fault.earth_current().norm() - earth).abs() < 1e-12);
        // at the fault the voltages of the two faulted phases are zero
        let [zero, positive, negative] = &fault.transfer;
        let v = phases([
            -zero[1] * fault.i[0],
            1.1 - positive[1] * fault.i[1],
            -negative[1] * fault.i[2],
        ]);
        assert!(v[1].norm() < 1e-12 && v[2].norm() < 1e-12 && v[0].norm() > 0.5);
    }

    #[test]
    fn without_a_way_back_no_current_goes_to_earth() {
        // the zero sequence ends at row 0
        let problem = sequences(ZQ * 3.0, ZL, [true, false]);
        let kinds = [
            FaultKind::LineToEarth,
            FaultKind::LineToLineToEarth,
            FaultKind::LineToLine,
        ];
        let [one, two_earth, two] = kinds.map(|kind| {
            solve_unbalanced::<DefaultLu>(&problem, kind, &[1])
                .unwrap()
                .faults
        });
        assert_eq!(one[0].z0, None);
        assert_eq!(one[0].i, [Complex64::ZERO; 3]);
        assert_eq!(two_earth[0].i, two[0].i);
        assert!(one[0].transfer[0].iter().all(|z| z.norm() == 0.0));
        // at row 0 it is there
        let near = &solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToEarth, &[0])
            .unwrap()
            .faults[0];
        assert!((near.z0.unwrap() - ZQ * 3.0).norm() < 1e-14);
        assert!((near.i[0] - 1.1 / (ZQ * 5.0)).norm() < 1e-10);
        assert_eq!(near.transfer[0][1], Complex64::ZERO);
        // and with no zero sequence at all
        let problem = sequences(ZQ, ZL, [false, false]);
        let none = solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToEarth, &[0, 1])
            .unwrap()
            .faults;
        assert!(none.iter().all(|fault| fault.initial_current() == 0.0));
    }

    #[test]
    fn the_impedance_of_the_fault_is_in_every_sequence() {
        let mut problem = sequences(ZQ * 3.0, ZL * 4.0, [true, true]);
        let zf = Complex64::new(0.03, 0.0);
        problem.positive.fault_impedance[1] = zf;
        let (z1, z0) = (ZQ + ZL, ZQ * 3.0 + ZL * 4.0);
        let solve = |kind| {
            solve_unbalanced::<DefaultLu>(&problem, kind, &[1])
                .unwrap()
                .faults[0]
                .initial_current()
        };
        let one = 3.0 * 1.1 / (z1 * 2.0 + z0 + zf * 3.0).norm();
        assert!((solve(FaultKind::LineToEarth) - one).abs() < 1e-12);
        let two = 3.0_f64.sqrt() * 1.1 / ((z1 + zf) * 2.0).norm();
        assert!((solve(FaultKind::LineToLine) - two).abs() < 1e-12);
    }

    #[test]
    fn method_c_scales_the_reactance_of_the_fault_as_it_does_every_other() {
        // One path: R/X at the equivalent frequency is that of the path,
        // the impedance of the fault included, whatever kind of fault.
        let mut problem = sequences(ZQ * 3.0, ZL * 4.0, [true, true]);
        let zf = Complex64::new(0.01, 0.03);
        problem.positive.fault_impedance[1] = zf;
        let z = ZQ + ZL + zf;
        let three = solve_faults::<DefaultLu>(&problem.positive, &[1]).unwrap();
        let one = solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToEarth, &[1]).unwrap();
        let ratio_at = |there: &[AtOtherFrequency]| r_over_x(there[0].impedance) * 0.4;
        let (three, one) = (&three.faults[0], &one.faults[0]);
        for there in [&three.at_other_frequencies, &one.at_other_frequencies] {
            let found = ratio_at(there);
            assert!((found - z.re / z.im).abs() < 1e-12, "{found}");
        }
        // a series capacitor larger than all reactance: the method has no factor
        problem.positive.fault_impedance[1] = Complex64::new(0.01, -1.0);
        let three = solve_faults::<DefaultLu>(&problem.positive, &[1]).unwrap();
        assert!(ratio_at(&three.faults[0].at_other_frequencies).is_nan());
        assert!(three.faults[0].from_voltage_source.norm() > 0.0);
    }

    /// Two current sources at row 0 and one at row 1, with the voltages they
    /// raise worked out from the impedances of the feeder and the line.
    fn with_current_sources(problem: &mut FaultProblem) -> ([Complex64; 2], [f64; 2]) {
        let source = |row, magnitude, angle| CurrentSource {
            row,
            magnitude,
            angle,
        };
        problem.current_sources = vec![
            source(0, 0.2, None),
            source(1, 0.3, None),
            source(0, 0.1, Some(0.0)),
        ];
        // Z00 = Z01 = Z10 = ZQ, Z11 = ZQ + ZL
        let far = ZQ + ZL;
        let i0 = Complex64::from_polar(0.2, -ZQ.arg()) + 0.1;
        let i1 = Complex64::from_polar(0.3, -far.arg());
        (
            [ZQ * i0 + ZQ * i1, ZQ * i0 + far * i1],
            [ZQ.norm() * 0.6, ZQ.norm() * 0.3 + far.norm() * 0.3],
        )
    }

    #[test]
    fn the_shares_of_current_sources_add_by_magnitude_as_the_standard_has_it() {
        let mut problem = feeder(ZQ, ZL, 0.4);
        let (voltages, magnitudes) = with_current_sources(&mut problem);
        problem.fault_impedance[1] = Complex64::new(0.01, 0.02);
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1]).unwrap();
        for (row, fault) in study.faults.iter().enumerate() {
            let z = fault.impedance;
            assert!((study.sources.voltages[row] - voltages[row]).norm() < 1e-14);
            assert!((fault.from_current_sources - voltages[row] / z).norm() < 1e-12);
            let by_magnitude = magnitudes[row] / z.norm();
            assert!((fault.from_current_sources_by_magnitude - by_magnitude).abs() < 1e-12);
            assert!(fault.from_current_sources.norm() < 0.97 * by_magnitude);
        }
        // every source by itself, in the order of the problem
        let expected = [(0.2, -ZQ.arg()), (0.3, -(ZQ + ZL).arg()), (0.1, 0.0)];
        for (current, (magnitude, angle)) in study.sources.currents.iter().zip(expected) {
            assert!((current - Complex64::from_polar(magnitude, angle)).norm() < 1e-14);
        }
        // alone a source adds the same either way
        problem.current_sources.truncate(1);
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1]).unwrap();
        for fault in &study.faults {
            let difference =
                fault.from_current_sources.norm() - fault.from_current_sources_by_magnitude;
            assert!(difference.abs() < 1e-14);
        }
    }

    #[test]
    fn current_sources_raise_the_voltage_that_drives_an_unbalanced_fault() {
        let mut problem = sequences(ZQ * 3.0, ZL * 4.0, [true, true]);
        let without = solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLine, &[1]).unwrap();
        assert!(without.sources.magnitudes.iter().all(|&v| v == 0.0));
        let (voltages, magnitudes) = with_current_sources(&mut problem.positive);
        let study = solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLine, &[1]).unwrap();
        assert!((study.sources.voltages[1] - voltages[1]).norm() < 1e-14);
        assert!((study.sources.magnitudes[1] - magnitudes[1]).abs() < 1e-14);
        // the currents of the voltage source are what they were
        assert_eq!(study.faults, without.faults);
        // a source at a row the problem does not have
        problem.positive.current_sources[0].row = 2;
        assert_eq!(
            solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLine, &[1]).unwrap_err(),
            FaultError::NoSuchRow { row: 2 }
        );
    }

    #[test]
    fn a_sequence_problem_that_is_not_well_formed_is_an_error() {
        let good = sequences(ZQ, ZL, [true, false]);
        let solve = |problem: &SequenceFaultProblem| {
            solve_unbalanced::<DefaultLu>(problem, FaultKind::LineToEarth, &[0])
        };
        let mut bad = good.clone();
        bad.zero_row = vec![Some(0), Some(0)];
        assert_eq!(solve(&bad).unwrap_err(), FaultError::Shape);
        let mut bad = good.clone();
        bad.zero_row = vec![None, None];
        assert_eq!(solve(&bad).unwrap_err(), FaultError::Shape);
        let mut bad = good.clone();
        bad.zero_row.pop();
        assert_eq!(solve(&bad).unwrap_err(), FaultError::Shape);
        let mut bad = good.clone();
        bad.y0.values_mut()[0] = Complex64::new(f64::NAN, 0.0);
        assert_eq!(
            solve(&bad).unwrap_err(),
            FaultError::NonFinite { field: "y0" }
        );
        assert_eq!(
            solve_unbalanced::<DefaultLu>(&good, FaultKind::LineToLine, &[5]).unwrap_err(),
            FaultError::NoSuchRow { row: 5 }
        );
    }
}

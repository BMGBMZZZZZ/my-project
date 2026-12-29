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
    Complex64, CscMatrix, CurrentSource, FaultKind, FaultProblem, SequenceFaultProblem,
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
    /// to any source's impedance. The column of a [`LinearError::Singular`]
    /// is a row of the problem in that part.
    Singular(LinearError),
}

impl FaultError {
    /// The message, with every row called what `name` makes of it.
    pub fn message(&self, name: impl Fn(usize) -> String) -> String {
        let unfed = "the network cannot be solved for a fault, no source feeds a part of it";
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
                "{unfed}: nothing determines the voltage at {} during the fault",
                name(*row)
            ),
            FaultError::Singular(source) => format!("{unfed}: {source}"),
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

/// The error of a singular matrix that holds some rows of a problem only,
/// `rows` saying which row of the problem is which of the matrix: with the
/// row of the problem.
pub(crate) fn singular_in_part(source: LinearError, rows: &[Option<usize>]) -> FaultError {
    FaultError::Singular(match source {
        LinearError::Singular { column } => LinearError::Singular {
            column: column.and_then(|column| rows.iter().position(|&row| row == Some(column))),
        },
        other => other,
    })
}

/// A complex matrix factorized as the real matrix `[[G, -B], [B, G]]`.
#[derive(Debug)]
pub struct ComplexLu<L> {
    n: usize,
    lu: L,
    work: Vec<f64>,
}

impl<L: SparseLu> ComplexLu<L> {
    /// Factorizes `matrix`, which has to be square.
    pub fn new(matrix: &CscMatrix<Complex64>) -> Result<Self, LinearError> {
        let n = matrix.nrows();
        let (mut col_ptr, mut row_idx, mut values) = (
            Vec::with_capacity(2 * n + 1),
            Vec::with_capacity(4 * matrix.nnz()),
            Vec::with_capacity(4 * matrix.nnz()),
        );
        col_ptr.push(0);
        // columns of the real parts of the unknowns, then of the imaginary parts
        for half in 0..2 {
            for col in 0..n {
                let range = matrix.col_range(col);
                for lower in 0..2 {
                    for p in range.clone() {
                        let y = matrix.values()[p];
                        row_idx.push(matrix.row_idx()[p] + lower * n);
                        values.push(match (half, lower) {
                            (0, 0) | (1, 1) => y.re,
                            (0, 1) => y.im,
                            _ => -y.im,
                        });
                    }
                }
                col_ptr.push(row_idx.len());
            }
        }
        // real and imaginary part of one unknown are one column of `matrix`
        let of_matrix = |source| match source {
            LinearError::Singular { column } => LinearError::Singular {
                column: column.map(|column| column % n),
            },
            other => other,
        };
        let mut lu = L::analyze(Pattern {
            n: 2 * n,
            col_ptr: &col_ptr,
            row_idx: &row_idx,
        })
        .map_err(of_matrix)?;
        lu.factorize(&values).map_err(of_matrix)?;
        Ok(Self {
            n,
            lu,
            work: vec![0.0; 2 * n],
        })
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
        out[col] = Complex64::ONE;
        self.solve_in_place(&mut out)?;
        Ok(out)
    }
}

/// A fault at one row.
#[derive(Debug, Clone, PartialEq)]
pub struct FaultCurrent {
    /// The row of the fault.
    pub row: usize,
    /// The impedance the driving voltage sees: that of the network at the
    /// row plus that of the fault itself, per unit.
    pub impedance: Complex64,
    /// The initial symmetrical short-circuit current that the equivalent
    /// voltage source drives, per unit.
    pub from_voltage_source: Complex64,
    /// What the current sources add to the current at the fault, per unit,
    /// as phasors: with the angles they were given or took.
    pub from_current_sources: Complex64,
    /// What they add if the share of every source counts by its magnitude,
    /// per unit: `sum |Z_kj| I_j / |Z_kk|`, the sum of IEC 60909-0, in which
    /// the impedances are absolute values. Never less than the phasors.
    pub from_current_sources_by_magnitude: f64,
    /// `R/X` at the fault as method C takes it for the peak current: of the
    /// network at the equivalent frequency, times `fc / f`. NaN where that
    /// impedance is none of resistances and inductances (see
    /// [`perunit_numeric::r_over_x`]).
    pub r_over_x_equivalent_frequency: f64,
    /// The column of the impedance matrix for the row of the fault, per
    /// unit, if it was asked for: the voltage a current of 1 p.u. fed in at
    /// the fault raises at every row. A current `I` drawn by the fault
    /// changes the voltages by this times `-I`.
    pub transfer: Option<Vec<Complex64>>,
}

/// The fault currents of `problem`, each row of `rows` faulted on its own.
/// With `keep_transfer` every fault keeps its column of the impedance
/// matrix, which the currents in the branches are found from: one entry per
/// row of the problem for every fault.
///
/// # Errors
///
/// A problem that is not well formed, a row that does not exist, or a
/// singular matrix.
pub fn solve_faults<L: SparseLu>(
    problem: &FaultProblem,
    rows: &[usize],
    keep_transfer: bool,
) -> Result<FaultStudy, FaultError> {
    let n = problem.n_bus();
    let square = |m: &CscMatrix<Complex64>| m.nrows() == n && m.ncols() == n;
    if !square(&problem.ybus)
        || !square(&problem.ybus_equivalent_frequency)
        || problem.fault_impedance.len() != n
    {
        return Err(FaultError::Shape);
    }
    let finite = |z: &Complex64| z.re.is_finite() && z.im.is_finite();
    for (field, ok) in [
        ("ybus", problem.ybus.values().iter().all(finite)),
        (
            "ybus_equivalent_frequency",
            problem
                .ybus_equivalent_frequency
                .values()
                .iter()
                .all(finite),
        ),
        (
            "voltage_factor",
            problem.voltage_factor.iter().all(|c| c.is_finite()),
        ),
        (
            "fault_impedance",
            problem.fault_impedance.iter().all(finite),
        ),
        ("current_sources", sources_are_finite(problem)),
        ("frequency_ratio", problem.frequency_ratio.is_finite()),
    ] {
        if !ok {
            return Err(FaultError::NonFinite { field });
        }
    }
    if let Some(&row) = rows
        .iter()
        .chain(problem.current_sources.iter().map(|source| &source.row))
        .find(|&&row| row >= n)
    {
        return Err(FaultError::NoSuchRow { row });
    }

    let mut lu: ComplexLu<L> = ComplexLu::new(&problem.ybus).map_err(FaultError::Singular)?;
    let mut at_equivalent_frequency: ComplexLu<L> =
        ComplexLu::new(&problem.ybus_equivalent_frequency).map_err(FaultError::Singular)?;

    let sources = what_sources_raise(&mut lu, &problem.current_sources)?;

    let mut faults = Vec::with_capacity(rows.len());
    for &row in rows {
        let column = lu.inverse_column(row).map_err(FaultError::Singular)?;
        let impedance = column[row] + problem.fault_impedance[row];
        let current = Complex64::new(problem.voltage_factor[row], 0.0) / impedance;
        let other = at_equivalent_frequency
            .inverse_column(row)
            .map_err(FaultError::Singular)?[row];
        faults.push(FaultCurrent {
            row,
            impedance,
            from_voltage_source: current,
            from_current_sources: sources.voltages[row] / impedance,
            from_current_sources_by_magnitude: sources.magnitudes[row] / impedance.norm(),
            r_over_x_equivalent_frequency: r_over_x_of_method_c(problem, row, other),
            transfer: keep_transfer.then_some(column),
        });
    }
    Ok(FaultStudy { faults, sources })
}

fn sources_are_finite(problem: &FaultProblem) -> bool {
    problem
        .current_sources
        .iter()
        .all(|source| source.magnitude.is_finite() && source.angle.is_none_or(f64::is_finite))
}

/// `R/X` of method C for a fault at `row`, where the network has the
/// impedance `z` at the equivalent frequency. The reactance of the fault
/// itself is one of the reactances the method scales.
fn r_over_x_of_method_c(problem: &FaultProblem, row: usize, z: Complex64) -> f64 {
    let ratio = problem.frequency_ratio;
    let zf = problem.fault_impedance[row];
    perunit_numeric::r_over_x(z + Complex64::new(zf.re, zf.im * ratio)) * ratio
}

/// What the current sources do to the network on their own, before any
/// fault, per unit, one entry per row.
#[derive(Debug, Clone, PartialEq)]
pub struct SourceVoltages {
    /// The current they feed in, with the angles they were given or took.
    pub currents: Vec<Complex64>,
    /// The voltage those currents raise.
    pub voltages: Vec<Complex64>,
    /// The sum of the magnitudes of what each source raises by itself,
    /// `sum |Z_kj| I_j`: at least the magnitude of the voltage above.
    pub magnitudes: Vec<f64>,
}

/// One solve for every row that has a current source.
fn what_sources_raise<L: SparseLu>(
    lu: &mut ComplexLu<L>,
    sources: &[CurrentSource],
) -> Result<SourceVoltages, FaultError> {
    let n = lu.n;
    let mut raised = SourceVoltages {
        currents: vec![Complex64::ZERO; n],
        voltages: vec![Complex64::ZERO; n],
        magnitudes: vec![0.0; n],
    };
    let mut in_order: Vec<&CurrentSource> = sources.iter().collect();
    in_order.sort_by_key(|source| source.row);
    for at_row in in_order.chunk_by(|a, b| a.row == b.row) {
        let row = at_row[0].row;
        let column = lu.inverse_column(row).map_err(FaultError::Singular)?;
        let by_network = -column[row].arg();
        let mut current = Complex64::ZERO;
        let mut magnitude = 0.0;
        for source in at_row {
            current += Complex64::from_polar(source.magnitude, source.angle.unwrap_or(by_network));
            magnitude += source.magnitude.abs();
        }
        raised.currents[row] = current;
        for (k, z) in column.iter().enumerate() {
            raised.voltages[k] += z * current;
            raised.magnitudes[k] += z.norm() * magnitude;
        }
    }
    Ok(raised)
}

/// The faults of a problem, and what its current sources do to the network.
#[derive(Debug, Clone, PartialEq)]
pub struct FaultStudy {
    /// One entry per row asked for, in that order.
    pub faults: Vec<FaultCurrent>,
    /// What its current sources do to the network.
    pub sources: SourceVoltages,
}

/// One unbalanced fault, in symmetrical components of the first phase.
///
/// Every sequence network is seen through the impedance of the fault
/// itself as well: `Z1 + Zf`, `Z2 + Zf`, `Z0 + Zf`. That is a fault
/// impedance in each faulted line, and what the three-phase calculation
/// does with it.
#[derive(Debug, Clone, PartialEq)]
pub struct UnbalancedFault {
    /// The row of the fault.
    pub row: usize,
    /// What it joins.
    pub kind: FaultKind,
    /// The positive- and the negative-sequence impedance at the row, each
    /// with that of the fault, per unit.
    pub z: [Complex64; 2],
    /// The zero-sequence impedance at the row with that of the fault, per
    /// unit; `None` if zero-sequence current has no way back from the row.
    pub z0: Option<Complex64>,
    /// The currents into the fault in the zero, the positive and the
    /// negative sequence that the equivalent voltage source drives, per
    /// unit. What the current sources add is in proportion: see
    /// [`UnbalancedStudy`].
    pub i: [Complex64; 3],
    /// `R/X` at the fault as method C takes it for the peak current: that
    /// of the three-phase fault at the same row.
    pub r_over_x_equivalent_frequency: f64,
    /// If asked for: for the zero, the positive and the negative sequence
    /// the column of the impedance matrix for the row of the fault, one
    /// entry per row of the problem, per unit. The sequence current `I`
    /// into the fault changes the sequence voltages by this times `-I`.
    /// Where zero-sequence current has no way back the entry is zero.
    pub transfer: Option<[Vec<Complex64>; 3]>,
}

/// Phase quantities from their zero, positive and negative sequence
/// components of the first phase.
pub fn phases([zero, positive, negative]: [Complex64; 3]) -> [Complex64; 3] {
    let a = Complex64::from_polar(1.0, 2.0 * std::f64::consts::FRAC_PI_3);
    let a2 = a.conj();
    [
        zero + positive + negative,
        zero + a2 * positive + a * negative,
        zero + a * positive + a2 * negative,
    ]
}

impl UnbalancedFault {
    /// The currents into the fault in the three phases that the equivalent
    /// voltage source drives, per unit of the base current.
    pub fn phase_currents(&self) -> [Complex64; 3] {
        phases(self.i)
    }

    /// The current into earth, per unit: three times the zero-sequence one.
    pub fn earth_current(&self) -> Complex64 {
        self.i[0] * 3.0
    }

    /// The initial symmetrical short-circuit current of the fault, per
    /// unit: that of the faulted line, and for two faulted lines the larger.
    pub fn initial_current(&self) -> f64 {
        let [a, b, c] = self.phase_currents().map(|i| i.norm());
        match self.kind {
            FaultKind::ThreePhase | FaultKind::LineToEarth => a,
            FaultKind::LineToLine | FaultKind::LineToLineToEarth => b.max(c),
        }
    }
}

/// The unbalanced faults of a problem, and what its current sources do to
/// the positive-sequence network.
///
/// A current source feeds the positive sequence and is open in the two
/// others. The voltage it raises at the row of a fault adds to the one that
/// drives the fault, `c`, and every sequence current of the fault grows in
/// proportion: by `1 + voltages[row] / c` as phasors, and by
/// `1 + magnitudes[row] / c` where the shares of the sources count by their
/// magnitude, as IEC 60909-0 adds them.
#[derive(Debug, Clone, PartialEq)]
pub struct UnbalancedStudy {
    /// One entry per row asked for, in that order.
    pub faults: Vec<UnbalancedFault>,
    /// What the current sources do to the positive-sequence network.
    pub sources: SourceVoltages,
}

/// The unbalanced faults of `problem` of one kind, each row of `rows`
/// faulted on its own. With `keep_transfer` every fault keeps its columns
/// of the three impedance matrices.
///
/// With `E = c` the voltage factor at the row and every impedance
/// including that of the fault:
///
/// * three-phase: `I1 = E / Z1`, as in [`solve_faults`];
/// * line to earth: `I1 = I2 = I0 = E / (Z1 + Z2 + Z0)`;
/// * line to line: `I1 = -I2 = E / (Z1 + Z2)`;
/// * line to line to earth: `I1 = E / (Z1 + Z2 Z0 / (Z2 + Z0))`,
///   `I2 = -I1 Z0 / (Z2 + Z0)`, `I0 = -I1 Z2 / (Z2 + Z0)`.
///
/// Where zero-sequence current has no way back, a line-to-earth fault
/// carries no current and a line-to-line-to-earth fault is a line-to-line
/// fault.
///
/// # Errors
///
/// A problem that is not well formed, a row that does not exist, or a
/// singular matrix.
pub fn solve_unbalanced<L: SparseLu>(
    problem: &SequenceFaultProblem,
    kind: FaultKind,
    rows: &[usize],
    keep_transfer: bool,
) -> Result<UnbalancedStudy, FaultError> {
    let n = problem.n_bus();
    let m = problem.y0.nrows();
    let positive = &problem.positive;
    let square = |matrix: &CscMatrix<Complex64>, size: usize| {
        matrix.nrows() == size && matrix.ncols() == size
    };
    if !square(&positive.ybus, n)
        || !square(&positive.ybus_equivalent_frequency, n)
        || !square(&problem.y2, n)
        || !square(&problem.y0, m)
        || positive.fault_impedance.len() != n
        || problem.zero_row.len() != n
    {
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
    let finite = |z: &Complex64| z.re.is_finite() && z.im.is_finite();
    for (field, ok) in [
        ("ybus", positive.ybus.values().iter().all(finite)),
        (
            "ybus_equivalent_frequency",
            positive
                .ybus_equivalent_frequency
                .values()
                .iter()
                .all(finite),
        ),
        ("y2", problem.y2.values().iter().all(finite)),
        ("y0", problem.y0.values().iter().all(finite)),
        (
            "voltage_factor",
            positive.voltage_factor.iter().all(|c| c.is_finite()),
        ),
        (
            "fault_impedance",
            positive.fault_impedance.iter().all(finite),
        ),
        ("current_sources", sources_are_finite(positive)),
        ("frequency_ratio", positive.frequency_ratio.is_finite()),
    ] {
        if !ok {
            return Err(FaultError::NonFinite { field });
        }
    }
    if let Some(&row) = rows
        .iter()
        .chain(positive.current_sources.iter().map(|source| &source.row))
        .find(|&&row| row >= n)
    {
        return Err(FaultError::NoSuchRow { row });
    }

    let singular = FaultError::Singular;
    let mut lu1: ComplexLu<L> = ComplexLu::new(&positive.ybus).map_err(singular)?;
    let mut lu2: ComplexLu<L> = ComplexLu::new(&problem.y2).map_err(singular)?;
    let mut lu0: Option<ComplexLu<L>> = if m == 0 {
        None
    } else {
        Some(
            ComplexLu::new(&problem.y0)
                .map_err(|source| singular_in_part(source, &problem.zero_row))?,
        )
    };
    let mut at_equivalent_frequency: ComplexLu<L> =
        ComplexLu::new(&positive.ybus_equivalent_frequency).map_err(singular)?;
    let sources = what_sources_raise(&mut lu1, &positive.current_sources)?;

    let mut faults = Vec::with_capacity(rows.len());
    for &row in rows {
        let zf = positive.fault_impedance[row];
        let e = Complex64::new(positive.voltage_factor[row], 0.0);
        let column1 = lu1.inverse_column(row).map_err(singular)?;
        let column2 = lu2.inverse_column(row).map_err(singular)?;
        let column0 = match (problem.zero_row[row], lu0.as_mut()) {
            (Some(zero), Some(lu)) => Some(lu.inverse_column(zero).map_err(singular)?),
            _ => None,
        };
        let (z1, z2) = (column1[row] + zf, column2[row] + zf);
        let z0 = match (&column0, problem.zero_row[row]) {
            (Some(column), Some(zero)) => Some(column[zero] + zf),
            _ => None,
        };
        let none = Complex64::ZERO;
        let i = match (kind, z0) {
            (FaultKind::ThreePhase, _) => [none, e / z1, none],
            (FaultKind::LineToEarth, Some(z0)) => [e / (z1 + z2 + z0); 3],
            (FaultKind::LineToEarth, None) => [none; 3],
            (FaultKind::LineToLine, _) | (FaultKind::LineToLineToEarth, None) => {
                let i1 = e / (z1 + z2);
                [none, i1, -i1]
            }
            (FaultKind::LineToLineToEarth, Some(z0)) => {
                let i1 = e / (z1 + z2 * z0 / (z2 + z0));
                [-i1 * z2 / (z2 + z0), i1, -i1 * z0 / (z2 + z0)]
            }
        };
        let other = at_equivalent_frequency
            .inverse_column(row)
            .map_err(singular)?[row];
        let transfer = keep_transfer.then(|| {
            let mut zero = vec![none; n];
            if let Some(column) = &column0 {
                for (full, reduced) in problem.zero_row.iter().enumerate() {
                    if let Some(reduced) = *reduced {
                        zero[full] = column[reduced];
                    }
                }
            }
            [zero, column1, column2]
        });
        faults.push(UnbalancedFault {
            row,
            kind,
            z: [z1, z2],
            z0,
            i,
            r_over_x_equivalent_frequency: r_over_x_of_method_c(positive, row, other),
            transfer,
        });
    }
    Ok(UnbalancedStudy { faults, sources })
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::linear::DefaultLu;

    /// A feeder of impedance `zq` at row 0 and a line `zl` to row 1.
    fn feeder(zq: Complex64, zl: Complex64, scale: f64) -> FaultProblem {
        let matrix = |zq: Complex64, zl: Complex64| {
            let (yq, yl) = (zq.inv(), zl.inv());
            CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, yq + yl), (1, 0, -yl), (0, 1, -yl), (1, 1, yl)],
            )
        };
        let at = |z: Complex64| Complex64::new(z.re, z.im * scale);
        FaultProblem {
            base_mva: 100.0,
            ybus: matrix(zq, zl),
            ybus_equivalent_frequency: matrix(at(zq), at(zl)),
            frequency_ratio: scale,
            voltage_factor: vec![1.1, 1.1],
            fault_impedance: vec![Complex64::ZERO; 2],
            current_sources: Vec::new(),
        }
    }

    #[test]
    fn a_fault_sees_the_impedances_in_series() {
        let (zq, zl) = (Complex64::new(0.002, 0.02), Complex64::new(0.05, 0.04));
        let problem = feeder(zq, zl, 0.4);
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1], true).unwrap();
        let [near, far] = &study.faults[..] else {
            panic!()
        };
        assert!((near.impedance - zq).norm() < 1e-15);
        assert!((far.impedance - (zq + zl)).norm() < 1e-15);
        assert!((far.from_voltage_source - 1.1 / (zq + zl)).norm() < 1e-12);
        // R/X is that of the network itself where all of it scales alike
        let z = zq + zl;
        assert!((far.r_over_x_equivalent_frequency - z.re / z.im).abs() < 1e-12);
        // during the fault the voltage at the fault is zero, and nearer the
        // feeder what the line's impedance holds
        let v: Vec<Complex64> = far
            .transfer
            .as_ref()
            .unwrap()
            .iter()
            .map(|z| 1.1 - z * far.from_voltage_source)
            .collect();
        assert!(v[1].norm() < 1e-12);
        assert!((v[0] - far.from_voltage_source * zl).norm() < 1e-12);

        // an impedance of the fault itself is in series too
        let mut problem = problem;
        problem.fault_impedance[1] = Complex64::new(0.01, 0.0);
        let study = solve_faults::<DefaultLu>(&problem, &[1], false).unwrap();
        assert!((study.faults[0].impedance - (zq + zl + 0.01)).norm() < 1e-15);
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
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1], false).unwrap();
        // at its own row all of it; at the feeder what the divider leaves
        assert!((study.faults[1].from_current_sources.norm() - 0.3).abs() < 1e-12);
        assert!((study.faults[0].from_current_sources.norm() - 0.3).abs() < 1e-12);
        // its angle is the negative of the impedance's at its row
        assert!((study.sources.currents[1].arg() + (zq + zl).arg()).abs() < 1e-12);
        problem.current_sources[0].angle = Some(-0.5);
        let study = solve_faults::<DefaultLu>(&problem, &[1], false).unwrap();
        assert!((study.sources.currents[1].arg() + 0.5).abs() < 1e-12);
    }

    #[test]
    fn what_cannot_be_solved_is_an_error() {
        let (zq, zl) = (Complex64::new(0.002, 0.02), Complex64::new(0.05, 0.04));
        let problem = feeder(zq, zl, 0.4);
        assert_eq!(
            solve_faults::<DefaultLu>(&problem, &[2], false).unwrap_err(),
            FaultError::NoSuchRow { row: 2 }
        );
        let mut bad = problem.clone();
        bad.voltage_factor[0] = f64::NAN;
        assert_eq!(
            solve_faults::<DefaultLu>(&bad, &[0], false).unwrap_err(),
            FaultError::NonFinite {
                field: "voltage_factor"
            }
        );
        let mut bad = problem.clone();
        bad.fault_impedance.pop();
        assert_eq!(
            solve_faults::<DefaultLu>(&bad, &[0], false).unwrap_err(),
            FaultError::Shape
        );
        // nothing feeds the network
        let yl = zl.inv();
        let mut bad = problem;
        bad.ybus =
            CscMatrix::from_triplets(2, 2, &[(0, 0, yl), (1, 0, -yl), (0, 1, -yl), (1, 1, yl)]);
        let error = solve_faults::<DefaultLu>(&bad, &[0], false).unwrap_err();
        assert!(matches!(
            error,
            FaultError::Singular(LinearError::Singular {
                column: Some(0 | 1)
            })
        ));
        assert!(
            error
                .message(|_| "bus 7".to_owned())
                .ends_with("nothing determines the voltage at bus 7 during the fault")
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
        let three = solve_faults::<DefaultLu>(&problem.positive, &[0, 1], false).unwrap();
        let one = solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToEarth, &[0, 1], false)
            .unwrap()
            .faults;
        for (one, three) in one.iter().zip(&three.faults) {
            let [a, b, c] = one.phase_currents();
            assert!((a - three.from_voltage_source).norm() < 1e-12);
            assert!(b.norm() < 1e-12 && c.norm() < 1e-12);
            assert!((one.earth_current() - a).norm() < 1e-12);
            assert!((one.initial_current() - three.from_voltage_source.norm()).abs() < 1e-12);
            assert_eq!(
                one.r_over_x_equivalent_frequency,
                three.r_over_x_equivalent_frequency
            );
        }
    }

    #[test]
    fn a_line_to_line_fault_is_the_three_phase_fault_times_half_the_root_of_three() {
        let problem = sequences(ZQ * 3.0, ZL * 4.0, [true, true]);
        let three = solve_faults::<DefaultLu>(&problem.positive, &[1], false).unwrap();
        let two = &solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLine, &[1], false)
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
        let fault =
            &solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLineToEarth, &[1], true)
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
        let [zero, positive, negative] = fault.transfer.as_ref().unwrap();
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
            solve_unbalanced::<DefaultLu>(&problem, kind, &[1], true)
                .unwrap()
                .faults
        });
        assert_eq!(one[0].z0, None);
        assert_eq!(one[0].i, [Complex64::ZERO; 3]);
        assert_eq!(two_earth[0].i, two[0].i);
        assert!(
            one[0].transfer.as_ref().unwrap()[0]
                .iter()
                .all(|z| z.norm() == 0.0)
        );
        // at row 0 it is there
        let near = &solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToEarth, &[0], true)
            .unwrap()
            .faults[0];
        assert!((near.z0.unwrap() - ZQ * 3.0).norm() < 1e-14);
        assert!((near.i[0] - 1.1 / (ZQ * 5.0)).norm() < 1e-10);
        assert_eq!(near.transfer.as_ref().unwrap()[0][1], Complex64::ZERO);
        // and with no zero sequence at all
        let problem = sequences(ZQ, ZL, [false, false]);
        let none = solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToEarth, &[0, 1], false)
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
            solve_unbalanced::<DefaultLu>(&problem, kind, &[1], false)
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
        let three = solve_faults::<DefaultLu>(&problem.positive, &[1], false).unwrap();
        let one =
            solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToEarth, &[1], false).unwrap();
        for found in [
            three.faults[0].r_over_x_equivalent_frequency,
            one.faults[0].r_over_x_equivalent_frequency,
        ] {
            assert!((found - z.re / z.im).abs() < 1e-12, "{found}");
        }
        // a series capacitor larger than all reactance: the method has no factor
        problem.positive.fault_impedance[1] = Complex64::new(0.01, -1.0);
        let three = solve_faults::<DefaultLu>(&problem.positive, &[1], false).unwrap();
        assert!(three.faults[0].r_over_x_equivalent_frequency.is_nan());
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
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1], false).unwrap();
        for (row, fault) in study.faults.iter().enumerate() {
            let z = fault.impedance;
            assert!((study.sources.voltages[row] - voltages[row]).norm() < 1e-14);
            assert!((fault.from_current_sources - voltages[row] / z).norm() < 1e-12);
            let by_magnitude = magnitudes[row] / z.norm();
            assert!((fault.from_current_sources_by_magnitude - by_magnitude).abs() < 1e-12);
            assert!(fault.from_current_sources.norm() < 0.97 * by_magnitude);
        }
        // alone a source adds the same either way
        problem.current_sources.truncate(1);
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1], false).unwrap();
        for fault in &study.faults {
            let difference =
                fault.from_current_sources.norm() - fault.from_current_sources_by_magnitude;
            assert!(difference.abs() < 1e-14);
        }
    }

    #[test]
    fn current_sources_raise_the_voltage_that_drives_an_unbalanced_fault() {
        let mut problem = sequences(ZQ * 3.0, ZL * 4.0, [true, true]);
        let without =
            solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLine, &[1], false).unwrap();
        assert!(without.sources.magnitudes.iter().all(|&v| v == 0.0));
        let (voltages, magnitudes) = with_current_sources(&mut problem.positive);
        let study =
            solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLine, &[1], false).unwrap();
        assert!((study.sources.voltages[1] - voltages[1]).norm() < 1e-14);
        assert!((study.sources.magnitudes[1] - magnitudes[1]).abs() < 1e-14);
        // the currents of the voltage source are what they were
        assert_eq!(study.faults, without.faults);
        // a source at a row the problem does not have
        problem.positive.current_sources[0].row = 2;
        assert_eq!(
            solve_unbalanced::<DefaultLu>(&problem, FaultKind::LineToLine, &[1], false)
                .unwrap_err(),
            FaultError::NoSuchRow { row: 2 }
        );
    }

    #[test]
    fn a_sequence_problem_that_is_not_well_formed_is_an_error() {
        let good = sequences(ZQ, ZL, [true, false]);
        let solve = |problem: &SequenceFaultProblem| {
            solve_unbalanced::<DefaultLu>(problem, FaultKind::LineToEarth, &[0], false)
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
            solve_unbalanced::<DefaultLu>(&good, FaultKind::LineToLine, &[5], false).unwrap_err(),
            FaultError::NoSuchRow { row: 5 }
        );
    }
}

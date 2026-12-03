//! Three-phase fault currents on a passive network (IEC 60909-0:2016, the
//! equivalent voltage source at the fault location).
//!
//! For a fault at row `k` the current is `c_k / (Z_kk + Z_fault)`, with
//! `Z_kk` the driving-point impedance of the network there: the `k`-th
//! entry of the solution of `Y z = e_k`. The matrix is factorized once and
//! every fault costs one solve. Complex systems are solved as real ones of
//! twice the size, so that every real LU backend serves.
//!
//! A problem with a zero-sequence network gets the driving-point impedance
//! of that network too, for faults to earth; what a fault of which kind
//! draws from these impedances is the caller's to say.

use std::fmt;

use perunit_numeric::{Complex64, CscMatrix, FaultProblem, ZeroSequence};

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
    /// to any source's impedance.
    Singular(LinearError),
    /// The zero-sequence matrix is singular in a part of the network that
    /// was said to have a path to earth.
    SingularZeroSequence(LinearError),
}

impl fmt::Display for FaultError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            FaultError::Shape => write!(
                f,
                "the fault problem is not well formed: arrays and matrices differ in size"
            ),
            FaultError::NoSuchRow { row } => {
                write!(f, "the fault problem has no row {row}")
            }
            FaultError::NonFinite { field } => write!(
                f,
                "the fault problem is not well formed: `{field}` holds a value that is not finite"
            ),
            FaultError::Singular(source) => write!(
                f,
                "the network cannot be solved for a fault, no source feeds a part of it: {source}"
            ),
            FaultError::SingularZeroSequence(source) => write!(
                f,
                "the zero-sequence network cannot be solved where it has a path to earth: {source}"
            ),
        }
    }
}

impl std::error::Error for FaultError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            FaultError::Singular(source) | FaultError::SingularZeroSequence(source) => Some(source),
            _ => None,
        }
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
        let mut lu = L::analyze(Pattern {
            n: 2 * n,
            col_ptr: &col_ptr,
            row_idx: &row_idx,
        })?;
        lu.factorize(&values)?;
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
    /// What the current sources add to the current at the fault, per unit.
    pub from_current_sources: Complex64,
    /// `R/X` at the fault as method C takes it for the peak current: of the
    /// network at the equivalent frequency, times `fc / f`.
    pub r_over_x_equivalent_frequency: f64,
    /// The impedance of the zero-sequence network at the row plus that of
    /// the fault itself, per unit, if the problem has a zero-sequence
    /// network: infinite in both parts where the row's part of it has no
    /// path to earth.
    pub impedance_zero: Option<Complex64>,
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
        (
            "current_sources",
            problem.current_sources.iter().all(|source| {
                source.magnitude.is_finite() && source.angle.is_none_or(f64::is_finite)
            }),
        ),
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
    let mut zero = problem
        .zero_sequence
        .as_ref()
        .map(EarthedPart::<L>::new)
        .transpose()?;

    let mut lu: ComplexLu<L> = ComplexLu::new(&problem.ybus).map_err(FaultError::Singular)?;
    let mut at_equivalent_frequency: ComplexLu<L> =
        ComplexLu::new(&problem.ybus_equivalent_frequency).map_err(FaultError::Singular)?;

    // The voltages the current sources alone raise in the network.
    let mut injected = vec![Complex64::ZERO; n];
    for source in &problem.current_sources {
        let angle = match source.angle {
            Some(angle) => angle,
            None => {
                let column = lu
                    .inverse_column(source.row)
                    .map_err(FaultError::Singular)?;
                -column[source.row].arg()
            }
        };
        injected[source.row] += Complex64::from_polar(source.magnitude, angle);
    }
    let source_currents = injected.clone();
    if !problem.current_sources.is_empty() {
        lu.solve_in_place(&mut injected)
            .map_err(FaultError::Singular)?;
    }

    let mut faults = Vec::with_capacity(rows.len());
    for &row in rows {
        let column = lu.inverse_column(row).map_err(FaultError::Singular)?;
        let impedance = column[row] + problem.fault_impedance[row];
        let current = Complex64::new(problem.voltage_factor[row], 0.0) / impedance;
        let other = at_equivalent_frequency
            .inverse_column(row)
            .map_err(FaultError::Singular)?[row]
            + problem.fault_impedance[row];
        let impedance_zero = match zero.as_mut() {
            Some(part) => Some(part.impedance(row)? + problem.fault_impedance[row]),
            None => None,
        };
        faults.push(FaultCurrent {
            row,
            impedance,
            from_voltage_source: current,
            from_current_sources: injected[row] / impedance,
            r_over_x_equivalent_frequency: other.re / other.im * problem.frequency_ratio,
            impedance_zero,
            transfer: keep_transfer.then_some(column),
        });
    }
    Ok(FaultStudy {
        faults,
        source_currents,
        source_voltages: injected,
    })
}

/// The part of a zero-sequence network that has a path to earth, factorized.
struct EarthedPart<L> {
    /// The position of every row in the part, `None` for a row outside.
    position: Vec<Option<usize>>,
    lu: Option<ComplexLu<L>>,
}

impl<L: SparseLu> EarthedPart<L> {
    fn new(zero: &ZeroSequence) -> Result<Self, FaultError> {
        let n = zero.earthed.len();
        if zero.ybus.nrows() != n || zero.ybus.ncols() != n {
            return Err(FaultError::Shape);
        }
        if !zero
            .ybus
            .values()
            .iter()
            .all(|z| z.re.is_finite() && z.im.is_finite())
        {
            return Err(FaultError::NonFinite {
                field: "zero_sequence",
            });
        }
        let mut position = vec![None; n];
        let mut m = 0;
        for (row, &earthed) in zero.earthed.iter().enumerate() {
            if earthed {
                position[row] = Some(m);
                m += 1;
            }
        }
        let mut triplets = Vec::with_capacity(zero.ybus.nnz());
        for col in 0..n {
            for p in zero.ybus.col_range(col) {
                let (row, y) = (zero.ybus.row_idx()[p], zero.ybus.values()[p]);
                match (position[row], position[col]) {
                    (Some(i), Some(j)) => triplets.push((i, j, y)),
                    (None, None) => {}
                    // a coupling across the border of the earthed part
                    _ if y != Complex64::ZERO => return Err(FaultError::Shape),
                    _ => {}
                }
            }
        }
        let lu = if m == 0 {
            None
        } else {
            Some(
                ComplexLu::new(&CscMatrix::from_triplets(m, m, &triplets))
                    .map_err(FaultError::SingularZeroSequence)?,
            )
        };
        Ok(Self { position, lu })
    }

    /// The driving-point impedance at `row`; infinite outside the part.
    fn impedance(&mut self, row: usize) -> Result<Complex64, FaultError> {
        match (self.position[row], self.lu.as_mut()) {
            (Some(i), Some(lu)) => Ok(lu
                .inverse_column(i)
                .map_err(FaultError::SingularZeroSequence)?[i]),
            _ => Ok(Complex64::new(f64::INFINITY, f64::INFINITY)),
        }
    }
}

/// The faults of a problem, and what its current sources do to the network.
#[derive(Debug, Clone, PartialEq)]
pub struct FaultStudy {
    /// One entry per row asked for, in that order.
    pub faults: Vec<FaultCurrent>,
    /// The current the current sources feed in at every row, per unit, with
    /// the angles they were given or took.
    pub source_currents: Vec<Complex64>,
    /// The voltages those currents alone raise at every row, per unit.
    pub source_voltages: Vec<Complex64>,
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::linear::DefaultLu;
    use perunit_numeric::CurrentSource;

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
            zero_sequence: None,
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
        assert!((study.source_currents[1].arg() + (zq + zl).arg()).abs() < 1e-12);
        problem.current_sources[0].angle = Some(-0.5);
        let study = solve_faults::<DefaultLu>(&problem, &[1], false).unwrap();
        assert!((study.source_currents[1].arg() + 0.5).abs() < 1e-12);
    }

    #[test]
    fn the_zero_sequence_is_infinite_where_it_has_no_path_to_earth() {
        let (zq, zl) = (Complex64::new(0.002, 0.02), Complex64::new(0.05, 0.04));
        let (z0q, z0l) = (Complex64::new(0.004, 0.03), Complex64::new(0.15, 0.12));
        let mut problem = feeder(zq, zl, 0.4);
        let (yq, yl) = (z0q.inv(), z0l.inv());
        let line = [(0, 0, yq + yl), (1, 0, -yl), (0, 1, -yl), (1, 1, yl)];
        problem.zero_sequence = Some(ZeroSequence {
            ybus: CscMatrix::from_triplets(2, 2, &line),
            earthed: vec![true, true],
        });
        problem.fault_impedance[1] = Complex64::new(0.01, 0.0);
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1], false).unwrap();
        assert!((study.faults[0].impedance_zero.unwrap() - z0q).norm() < 1e-15);
        // in series, and the fault's own impedance once, as in the positive sequence
        let far = study.faults[1].impedance_zero.unwrap();
        assert!((far - (z0q + z0l + 0.01)).norm() < 1e-14);

        // the line's far end without a path to earth: a transformer's
        // delta winding, say, with nothing behind it
        problem.zero_sequence = Some(ZeroSequence {
            ybus: CscMatrix::from_triplets(2, 2, &[(0, 0, yq)]),
            earthed: vec![true, false],
        });
        let study = solve_faults::<DefaultLu>(&problem, &[0, 1], false).unwrap();
        assert!((study.faults[0].impedance_zero.unwrap() - z0q).norm() < 1e-15);
        let open = study.faults[1].impedance_zero.unwrap();
        assert!(open.re == f64::INFINITY && open.im == f64::INFINITY);
        // nothing earthed at all
        problem.zero_sequence = Some(ZeroSequence {
            ybus: CscMatrix::from_triplets(2, 2, &[]),
            earthed: vec![false, false],
        });
        let study = solve_faults::<DefaultLu>(&problem, &[0], false).unwrap();
        assert!(study.faults[0].impedance_zero.unwrap().re.is_infinite());

        // a coupling across the border of the earthed part is not well formed
        problem.zero_sequence = Some(ZeroSequence {
            ybus: CscMatrix::from_triplets(2, 2, &line),
            earthed: vec![true, false],
        });
        assert_eq!(
            solve_faults::<DefaultLu>(&problem, &[0], false).unwrap_err(),
            FaultError::Shape
        );
        // a part said to be earthed that is not
        problem.zero_sequence = Some(ZeroSequence {
            ybus: CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, yl), (1, 0, -yl), (0, 1, -yl), (1, 1, yl)],
            ),
            earthed: vec![true, true],
        });
        assert!(matches!(
            solve_faults::<DefaultLu>(&problem, &[0], false),
            Err(FaultError::SingularZeroSequence(_))
        ));
        // without a zero-sequence network there is no zero-sequence impedance
        problem.zero_sequence = None;
        let study = solve_faults::<DefaultLu>(&problem, &[0], false).unwrap();
        assert_eq!(study.faults[0].impedance_zero, None);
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
        assert!(matches!(
            solve_faults::<DefaultLu>(&bad, &[0], false),
            Err(FaultError::Singular(_))
        ));
    }
}

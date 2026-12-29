//! The DC power flow: one linear solve for the voltage angles.

use std::fmt;

use perunit_numeric::DcProblem;

use crate::linear::{LinearError, Pattern, SparseLu};

/// Why a DC power flow could not be solved.
#[derive(Clone, Debug, PartialEq)]
pub enum DcError {
    /// A per-bus array does not have one entry per bus, or the matrix is not `n x n`.
    Shape,
    /// No bus has a given angle.
    NoReference,
    /// An injection, a given angle or an entry of the matrix is not finite.
    NonFinite {
        /// Name of the offending field.
        field: &'static str,
    },
    /// The susceptance matrix of the buses without a given angle is singular:
    /// a part of the network has no path of finite reactance to a reference bus.
    Singular {
        /// A bus in that part, if the backend says for which column it found
        /// no pivot.
        bus: Option<usize>,
        /// What the linear solver reported.
        source: LinearError,
    },
}

impl DcError {
    /// The message, with every bus called what `name` makes of its position.
    pub fn message(&self, name: impl Fn(usize) -> String) -> String {
        match self {
            DcError::Shape => {
                "the DC problem is not well formed: arrays and matrix differ in size".to_owned()
            }
            DcError::NoReference => "the DC problem has no reference bus".to_owned(),
            DcError::NonFinite { field } => format!(
                "the DC problem is not well formed: `{field}` holds a value that is not finite"
            ),
            DcError::Singular { bus: None, source } => {
                format!("the DC problem cannot be solved: {source}")
            }
            DcError::Singular { bus: Some(bus), .. } => format!(
                "the DC problem cannot be solved: the reactances leave the angle at {} \
                 undetermined (they cancel, or lead to no reference bus)",
                name(*bus)
            ),
        }
    }
}

impl fmt::Display for DcError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message(|bus| format!("bus {bus}")))
    }
}

impl std::error::Error for DcError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            DcError::Singular { source, .. } => Some(source),
            _ => None,
        }
    }
}

/// Solves a DC power flow and returns the angle of every bus in radians.
///
/// The backend is a type parameter, as in the Newton solver:
/// `solve_dc::<perunit_solve::linear::DefaultLu>(&problem)`.
pub fn solve_dc<L: SparseLu>(problem: &DcProblem) -> Result<Vec<f64>, DcError> {
    let n = problem.n_bus();
    if problem.b.nrows() != n || problem.b.ncols() != n || problem.reference.len() != n {
        return Err(DcError::Shape);
    }
    if problem.reference.iter().all(Option::is_none) {
        return Err(DcError::NoReference);
    }
    let finite = |x: &f64| x.is_finite();
    if !problem.p.iter().all(finite) {
        return Err(DcError::NonFinite { field: "p" });
    }
    if !problem.reference.iter().flatten().all(finite) {
        return Err(DcError::NonFinite { field: "reference" });
    }
    if !problem.b.values().iter().all(finite) {
        return Err(DcError::NonFinite { field: "b" });
    }
    // Position of every bus without a given angle among the unknowns.
    let mut unknown = vec![usize::MAX; n];
    let mut count = 0;
    for bus in 0..n {
        if problem.reference[bus].is_none() {
            unknown[bus] = count;
            count += 1;
        }
    }
    let mut theta: Vec<f64> = problem
        .reference
        .iter()
        .map(|angle| angle.unwrap_or(0.0))
        .collect();
    if count == 0 {
        return Ok(theta);
    }

    // B restricted to the unknowns, and the right-hand side with the known
    // angles moved over.
    let mut col_ptr = Vec::with_capacity(count + 1);
    let mut row_idx = Vec::new();
    let mut values = Vec::new();
    let mut rhs = vec![0.0; count];
    for bus in 0..n {
        if unknown[bus] != usize::MAX {
            rhs[unknown[bus]] = problem.p[bus];
        }
    }
    col_ptr.push(0);
    for col in 0..n {
        for position in problem.b.col_range(col) {
            let row = problem.b.row_idx()[position];
            let value = problem.b.values()[position];
            match (unknown[row] != usize::MAX, problem.reference[col]) {
                (true, None) => {
                    row_idx.push(unknown[row]);
                    values.push(value);
                }
                (true, Some(angle)) => rhs[unknown[row]] -= value * angle,
                (false, _) => {}
            }
        }
        if unknown[col] != usize::MAX {
            col_ptr.push(row_idx.len());
        }
    }

    let singular = |source: LinearError| DcError::Singular {
        bus: match source {
            LinearError::Singular { column } => {
                column.and_then(|column| unknown.iter().position(|&k| k == column))
            }
            _ => None,
        },
        source,
    };
    let mut lu = L::analyze(Pattern {
        n: count,
        col_ptr: &col_ptr,
        row_idx: &row_idx,
    })
    .map_err(singular)?;
    lu.factorize(&values).map_err(singular)?;
    lu.solve_in_place(&mut rhs).map_err(singular)?;
    for bus in 0..n {
        if unknown[bus] != usize::MAX {
            theta[bus] = rhs[unknown[bus]];
        }
    }
    Ok(theta)
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::linear::DefaultLu as Lu;
    use perunit_numeric::CscMatrix;

    /// Buses in a row joined by branches of susceptance `b`.
    fn chain(b: &[f64], p: Vec<f64>, reference: Vec<Option<f64>>) -> DcProblem {
        let n = b.len() + 1;
        let mut triplets = Vec::new();
        for (i, &b) in b.iter().enumerate() {
            triplets.extend([(i, i, b), (i + 1, i + 1, b), (i, i + 1, -b), (i + 1, i, -b)]);
        }
        DcProblem {
            b: CscMatrix::from_triplets(n, n, &triplets),
            p,
            reference,
        }
    }

    #[test]
    fn angles_fall_along_a_feeder() {
        // 1 p.u. drawn at the end of two branches of 10 p.u. susceptance each.
        let problem = chain(
            &[10.0, 10.0],
            vec![0.0, 0.0, -1.0],
            vec![Some(0.0), None, None],
        );
        let theta = solve_dc::<Lu>(&problem).unwrap();
        assert!(
            (theta[1] + 0.1).abs() < 1e-14 && (theta[2] + 0.2).abs() < 1e-14,
            "{theta:?}"
        );
    }

    #[test]
    fn the_reference_angle_shifts_all_angles() {
        let problem = chain(
            &[10.0, 10.0],
            vec![0.0, 0.0, -1.0],
            vec![Some(0.5), None, None],
        );
        let theta = solve_dc::<Lu>(&problem).unwrap();
        assert!(
            (theta[0] - 0.5).abs() < 1e-14 && (theta[2] - 0.3).abs() < 1e-14,
            "{theta:?}"
        );
    }

    #[test]
    fn a_reference_in_the_middle_and_only_references() {
        let problem = chain(
            &[10.0, 10.0],
            vec![-1.0, 0.0, 1.0],
            vec![None, Some(0.0), None],
        );
        let theta = solve_dc::<Lu>(&problem).unwrap();
        assert!(
            (theta[0] + 0.1).abs() < 1e-14 && (theta[2] - 0.1).abs() < 1e-14,
            "{theta:?}"
        );

        let problem = chain(&[10.0], vec![0.0, 0.0], vec![Some(0.1), Some(-0.2)]);
        assert_eq!(solve_dc::<Lu>(&problem).unwrap(), [0.1, -0.2]);
    }

    #[test]
    fn what_cannot_be_solved_is_an_error() {
        let problem = chain(&[10.0], vec![0.0, 0.0], vec![None, None]);
        assert_eq!(solve_dc::<Lu>(&problem), Err(DcError::NoReference));

        let mut problem = chain(&[10.0], vec![0.0, 0.0], vec![Some(0.0), None]);
        problem.reference.pop();
        assert_eq!(solve_dc::<Lu>(&problem), Err(DcError::Shape));

        // Bus 2 hangs on nothing: its row of the matrix is zero.
        let mut problem = chain(&[10.0, 10.0], vec![0.0; 3], vec![Some(0.0), None, None]);
        problem.b = CscMatrix::from_triplets(
            3,
            3,
            &[
                (0, 0, 10.0),
                (1, 1, 10.0),
                (0, 1, -10.0),
                (1, 0, -10.0),
                (2, 2, 0.0),
            ],
        );
        assert!(matches!(
            solve_dc::<Lu>(&problem),
            Err(DcError::Singular { bus: Some(2), .. })
        ));

        // what is not a number is not passed through as a result
        let problem = chain(&[10.0], vec![0.0, f64::NAN], vec![Some(0.0), None]);
        assert_eq!(
            solve_dc::<Lu>(&problem),
            Err(DcError::NonFinite { field: "p" })
        );
        let problem = chain(&[10.0], vec![0.0, 0.0], vec![Some(f64::NAN), None]);
        assert_eq!(
            solve_dc::<Lu>(&problem),
            Err(DcError::NonFinite { field: "reference" })
        );
        let problem = chain(&[f64::INFINITY], vec![0.0, 0.0], vec![Some(0.0), None]);
        assert_eq!(
            solve_dc::<Lu>(&problem),
            Err(DcError::NonFinite { field: "b" })
        );
    }
}

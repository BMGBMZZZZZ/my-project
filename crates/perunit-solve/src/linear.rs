//! Sparse direct solvers behind one small trait.
//!
//! Power-flow solvers factorize many matrices that share one sparsity pattern:
//! every Newton iteration, every time step, every contingency that leaves the
//! topology alone. [`SparseLu`] is shaped around that. Analysing the pattern
//! (fill-reducing ordering, workspace sizing) happens once in
//! [`SparseLu::analyze`]; [`SparseLu::factorize`] then only does numeric work
//! and reuses the memory of the previous factorization.
//!
//! The transposed solve is part of the trait on purpose: adjoint sensitivities
//! need `Jᵀ x = b` with the factors that the forward solve already paid for.

use std::fmt;

#[cfg(feature = "faer")]
mod faer_lu;
#[cfg(feature = "klu")]
mod klu_lu;

#[cfg(feature = "faer")]
pub use faer_lu::{FaerLu, FaerOrdering};
#[cfg(feature = "klu")]
pub use klu_lu::KluLu;

/// The backend used when none is named: the pure-Rust one.
#[cfg(feature = "faer")]
pub type DefaultLu = FaerLu;

/// The backend used when none is named. Without the `faer` feature this is KLU.
#[cfg(all(feature = "klu", not(feature = "faer")))]
pub type DefaultLu = KluLu;

/// The sparsity pattern of a square matrix in compressed sparse column form.
///
/// Row indices must be strictly increasing within each column. A pattern taken
/// from a [`perunit_numeric::CscMatrix`] always satisfies this.
#[derive(Clone, Copy, Debug)]
pub struct Pattern<'a> {
    /// Matrix dimension.
    pub n: usize,
    /// Column pointers, `n + 1` entries.
    pub col_ptr: &'a [usize],
    /// Row index of every stored entry.
    pub row_idx: &'a [usize],
}

impl Pattern<'_> {
    /// Number of stored entries.
    pub fn nnz(&self) -> usize {
        self.row_idx.len()
    }
}

/// An error from a sparse LU backend.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum LinearError {
    /// The matrix is singular, structurally or numerically.
    Singular {
        /// The column of the matrix for which no usable pivot was found, if
        /// the backend reports one: the first in its elimination order that
        /// is a combination of those before it.
        column: Option<usize>,
    },
    /// The pattern handed to [`SparseLu::analyze`] is not a valid square CSC
    /// pattern, or is too large for the backend's index type.
    InvalidPattern,
    /// `values` does not have one entry per stored position of the pattern.
    ValueCount {
        /// Number of stored positions in the analysed pattern.
        expected: usize,
        /// Length that was passed.
        found: usize,
    },
    /// The right-hand side does not have one entry per row.
    RhsLength {
        /// Matrix dimension.
        expected: usize,
        /// Length that was passed.
        found: usize,
    },
    /// A solve was requested before a successful factorization.
    NotFactorized,
    /// The backend failed for a reason that is not about the matrix, such as
    /// running out of memory.
    Backend(&'static str),
}

impl fmt::Display for LinearError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match *self {
            Self::Singular {
                column: Some(column),
            } => write!(f, "the matrix is singular (no pivot for column {column})"),
            Self::Singular { column: None } => write!(f, "the matrix is singular"),
            Self::InvalidPattern => write!(f, "the sparsity pattern is not valid for this backend"),
            Self::ValueCount { expected, found } => {
                write!(
                    f,
                    "got {found} values for a pattern with {expected} stored entries"
                )
            }
            Self::RhsLength { expected, found } => {
                write!(
                    f,
                    "the right-hand side has {found} entries, expected {expected}"
                )
            }
            Self::NotFactorized => write!(f, "solve called before a successful factorization"),
            Self::Backend(message) => write!(f, "sparse LU backend failure: {message}"),
        }
    }
}

impl std::error::Error for LinearError {}

/// One step of an elimination: where in the matrix its pivot was, and which
/// sign it had.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Pivot {
    /// The row of the matrix that it was in.
    pub row: usize,
    /// The column.
    pub column: usize,
    /// Whether it was below zero.
    pub is_negative: bool,
}

/// What a determinant has its sign from: it is the product of the pivots, one
/// in every row and every column, with the sign of the permutation that leads
/// from the rows to the columns. That one falls into cycles, and here is a row
/// of each cycle that turns the sign, with the pivots in it. A matrix of
/// blocks that share no row and no column has whole cycles in each of them.
pub(crate) fn cycles_that_turn(pivots: &[Pivot]) -> Vec<usize> {
    let mut of_row = vec![None; pivots.len()];
    for pivot in pivots {
        of_row[pivot.row] = Some(pivot);
    }
    let mut out = Vec::new();
    for first in 0..of_row.len() {
        if of_row[first].is_none() {
            continue;
        }
        // a cycle of one row turns nothing by itself, and one of two does
        let mut turns = true;
        let mut row = first;
        while let Some(pivot) = of_row[row].take() {
            turns = turns == pivot.is_negative;
            row = pivot.column;
        }
        if turns {
            out.push(first);
        }
    }
    out
}

/// Sparse LU factorization of real square matrices that share one pattern.
pub trait SparseLu: Sized {
    /// Short backend name for reports and benchmarks.
    const NAME: &'static str;

    /// Analyses a sparsity pattern. Call once per pattern.
    fn analyze(pattern: Pattern<'_>) -> Result<Self, LinearError>;

    /// Factorizes the matrix whose stored values are `values`, in the order of
    /// the analysed pattern. May be called any number of times.
    ///
    /// After an error the previous factorization is gone.
    fn factorize(&mut self, values: &[f64]) -> Result<(), LinearError>;

    /// The same with the largest pivots that this matrix has, whatever those
    /// of the last one were. That is for matrices that are not much alike, or
    /// whose entries on the diagonal are not among the large ones.
    fn factorize_afresh(&mut self, values: &[f64]) -> Result<(), LinearError> {
        self.factorize(values)
    }

    /// Solves `A x = b` in place: `rhs` holds `b` on entry and `x` on return.
    fn solve_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError>;

    /// Solves `Aᵀ x = b` in place with the same factors.
    fn solve_transpose_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError>;

    /// The pivots of the current factorization, in the order of its steps.
    /// `None` without one, and from a backend that does not tell them.
    fn pivots(&self) -> Option<Vec<Pivot>> {
        None
    }

    /// Stored entries in `L` plus `U` of the current factorization, if the
    /// backend can tell. A measure of fill-in.
    fn factor_nnz(&self) -> Option<usize> {
        None
    }
}

#[cfg(any(feature = "faer", feature = "klu"))]
fn check_pattern(pattern: Pattern<'_>) -> Result<(), LinearError> {
    let Pattern {
        n,
        col_ptr,
        row_idx,
    } = pattern;
    if col_ptr.len() != n + 1 || col_ptr[0] != 0 || col_ptr[n] != row_idx.len() {
        return Err(LinearError::InvalidPattern);
    }
    for col in 0..n {
        let (start, end) = (col_ptr[col], col_ptr[col + 1]);
        if start > end || end > row_idx.len() {
            return Err(LinearError::InvalidPattern);
        }
        let rows = &row_idx[start..end];
        if rows.iter().any(|&row| row >= n) || rows.windows(2).any(|pair| pair[0] >= pair[1]) {
            return Err(LinearError::InvalidPattern);
        }
    }
    Ok(())
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
pub(crate) mod testing {
    //! Checks every backend has to pass.

    use super::{LinearError, Pattern, SparseLu, cycles_that_turn};
    use proptest::prelude::*;

    /// A square CSC matrix as plain arrays.
    #[derive(Clone, Debug)]
    pub(crate) struct TestMatrix {
        pub n: usize,
        pub col_ptr: Vec<usize>,
        pub row_idx: Vec<usize>,
        pub values: Vec<f64>,
    }

    impl TestMatrix {
        pub(crate) fn pattern(&self) -> Pattern<'_> {
            Pattern {
                n: self.n,
                col_ptr: &self.col_ptr,
                row_idx: &self.row_idx,
            }
        }

        pub(crate) fn from_dense(dense: &[Vec<f64>]) -> Self {
            let n = dense.len();
            let (mut col_ptr, mut row_idx, mut values) = (vec![0], Vec::new(), Vec::new());
            for col in 0..n {
                for (row, dense_row) in dense.iter().enumerate() {
                    if dense_row[col] != 0.0 {
                        row_idx.push(row);
                        values.push(dense_row[col]);
                    }
                }
                col_ptr.push(row_idx.len());
            }
            Self {
                n,
                col_ptr,
                row_idx,
                values,
            }
        }

        /// `y = A x`, or `y = Aᵀ x` when `transpose` is set.
        pub(crate) fn mul(&self, x: &[f64], transpose: bool) -> Vec<f64> {
            let mut y = vec![0.0; self.n];
            for col in 0..self.n {
                for p in self.col_ptr[col]..self.col_ptr[col + 1] {
                    let row = self.row_idx[p];
                    if transpose {
                        y[col] += self.values[p] * x[row];
                    } else {
                        y[row] += self.values[p] * x[col];
                    }
                }
            }
            y
        }
    }

    /// Random sparse matrices that are strictly diagonally dominant by columns,
    /// hence comfortably non-singular.
    fn well_conditioned() -> impl Strategy<Value = TestMatrix> {
        (2usize..40).prop_flat_map(|n| {
            proptest::collection::vec((0..n, 0..n, -1.0f64..1.0), 0..4 * n).prop_map(
                move |entries| {
                    let mut dense = vec![vec![0.0f64; n]; n];
                    for (row, col, value) in entries {
                        if row != col {
                            dense[row][col] = value;
                        }
                    }
                    for col in 0..n {
                        let off: f64 = (0..n).map(|row| dense[row][col].abs()).sum();
                        dense[col][col] = off + 1.0;
                    }
                    TestMatrix::from_dense(&dense)
                },
            )
        })
    }

    fn max_abs_diff(a: &[f64], b: &[f64]) -> f64 {
        a.iter()
            .zip(b)
            .map(|(x, y)| (x - y).abs())
            .fold(0.0, f64::max)
    }

    /// The determinant, by its first column.
    fn determinant(dense: &[Vec<f64>]) -> f64 {
        if dense.is_empty() {
            return 1.0;
        }
        let without = |gone: usize| -> Vec<Vec<f64>> {
            let kept = (0..dense.len()).filter(|&row| row != gone);
            kept.map(|row| dense[row][1..].to_vec()).collect()
        };
        (0..dense.len())
            .filter(|&row| dense[row][0] != 0.0)
            .map(|row| {
                let sign = if row % 2 == 0 { 1.0 } else { -1.0 };
                sign * dense[row][0] * determinant(&without(row))
            })
            .sum()
    }

    /// The pivots of a backend, if it tells them, have the sign of the
    /// determinant between them, and those of every block have that of its own.
    fn pivots_have_the_sign<L: SparseLu>() {
        let blocks = proptest::collection::vec(
            proptest::collection::vec(proptest::collection::vec(-1.0f64..1.0, 4), 4),
            1..4,
        );
        proptest!(|(blocks in blocks, sizes in proptest::collection::vec(1usize..5, 3),
                    shift in 0usize..12)| {
            // the blocks one after another, and the rows turned by some
            let mut at = Vec::new();
            for (which, (block, &size)) in blocks.iter().zip(&sizes).enumerate() {
                at.extend((0..size).map(|k| (which, block, size, k)));
            }
            let n = at.len();
            let row_of = |k: usize| (k + shift) % n;
            let mut dense = vec![vec![0.0; n]; n];
            for (i, &(a, block, _, row)) in at.iter().enumerate() {
                for (j, &(b, _, _, column)) in at.iter().enumerate() {
                    // some of them zero, which makes the elimination look for others
                    if a == b && block[row][column] > -0.7 {
                        dense[row_of(i)][j] = block[row][column];
                    }
                }
            }
            let matrix = TestMatrix::from_dense(&dense);
            let mut lu = L::analyze(matrix.pattern()).unwrap();
            prop_assert_eq!(lu.pivots(), None);
            prop_assume!(determinant(&dense).abs() > 1e-9);
            lu.factorize(&matrix.values).unwrap();
            let Some(pivots) = lu.pivots() else {
                return Ok(());
            };
            let block_of_row = |row: usize| at[(row + n - shift % n) % n].0;
            for pivot in &pivots {
                prop_assert_eq!(block_of_row(pivot.row), at[pivot.column].0);
            }
            let turns = cycles_that_turn(&pivots);
            let is_negative = turns.len() % 2 == 1;
            prop_assert_eq!(is_negative, determinant(&dense) < 0.0);
        });
        // blocks that lie on the diagonal: the sign of each is in its cycles
        let two = |a: f64, b: f64| {
            vec![
                vec![a, 1.0, 0.0, 0.0],
                vec![1.0, 0.0, 0.0, 0.0],
                vec![0.0, 0.0, b, 0.5],
                vec![0.0, 0.0, 0.5, 1.0],
            ]
        };
        for (a, b, turned) in [(0.5, 1.0, vec![0]), (-0.5, 0.1, vec![0, 1])] {
            let matrix = TestMatrix::from_dense(&two(a, b));
            let mut lu = L::analyze(matrix.pattern()).unwrap();
            lu.factorize(&matrix.values).unwrap();
            if let Some(pivots) = lu.pivots() {
                let mut signs = [false; 2];
                for row in cycles_that_turn(&pivots) {
                    signs[row / 2] ^= true;
                }
                let blocks: Vec<usize> = (0..2).filter(|&k| signs[k]).collect();
                assert_eq!(blocks, turned, "{}", L::NAME);
            }
        }
    }

    /// Runs the shared conformance checks against backend `L`.
    pub(crate) fn conformance<L: SparseLu>() {
        pivots_have_the_sign::<L>();

        // A matrix that needs row pivoting: the leading diagonal entry is zero.
        let pivoting = TestMatrix::from_dense(&[
            vec![0.0, 2.0, 0.0],
            vec![1.0, 1.0, 0.0],
            vec![0.0, 3.0, 4.0],
        ]);
        let mut lu = L::analyze(pivoting.pattern()).expect("analysis succeeds");
        assert_eq!(
            lu.solve_in_place(&mut [0.0; 3]),
            Err(LinearError::NotFactorized)
        );
        lu.factorize(&pivoting.values).expect("matrix is regular");
        let x_true = [1.0, -2.0, 0.5];
        let mut x = pivoting.mul(&x_true, false);
        lu.solve_in_place(&mut x).unwrap();
        assert!(
            max_abs_diff(&x, &x_true) < 1e-12,
            "{}: forward solve",
            L::NAME
        );
        let mut xt = pivoting.mul(&x_true, true);
        lu.solve_transpose_in_place(&mut xt).unwrap();
        assert!(
            max_abs_diff(&xt, &x_true) < 1e-12,
            "{}: transposed solve",
            L::NAME
        );

        // Same pattern, new values: the second factorization must not remember
        // the first one's numbers.
        let scaled: Vec<f64> = pivoting.values.iter().map(|v| v * -3.0).collect();
        lu.factorize(&scaled).expect("still regular");
        let mut x = pivoting.mul(&x_true, false);
        lu.solve_in_place(&mut x).unwrap();
        let expected: Vec<f64> = x_true.iter().map(|v| v / -3.0).collect();
        assert!(
            max_abs_diff(&x, &expected) < 1e-12,
            "{}: refactorization",
            L::NAME
        );

        // Wrong argument sizes are reported, not trusted.
        assert_eq!(
            lu.factorize(&scaled[1..]),
            Err(LinearError::ValueCount {
                expected: scaled.len(),
                found: scaled.len() - 1
            })
        );
        lu.factorize(&scaled).unwrap();
        assert_eq!(
            lu.solve_in_place(&mut [0.0; 2]),
            Err(LinearError::RhsLength {
                expected: 3,
                found: 2
            })
        );

        // A structurally singular matrix (empty second column).
        let singular = TestMatrix::from_dense(&[vec![1.0, 0.0], vec![1.0, 0.0]]);
        let outcome =
            L::analyze(singular.pattern()).and_then(|mut lu| lu.factorize(&singular.values));
        assert!(
            matches!(outcome, Err(LinearError::Singular { .. })),
            "{}: structural singularity went unnoticed: {outcome:?}",
            L::NAME
        );

        // A numerically singular matrix with a full pattern (two equal columns).
        let singular = TestMatrix::from_dense(&[vec![1.0, 1.0], vec![2.0, 2.0]]);
        let outcome =
            L::analyze(singular.pattern()).and_then(|mut lu| lu.factorize(&singular.values));
        assert!(
            matches!(outcome, Err(LinearError::Singular { .. })),
            "{}: numerical singularity went unnoticed: {outcome:?}",
            L::NAME
        );

        // The column without a pivot is one of the matrix, whatever the order
        // of elimination: column 3 of a chain holds nothing but zeros.
        let mut dense = vec![vec![0.0; 6]; 6];
        for k in 0..6 {
            dense[k][k] = 4.0;
            if k > 0 {
                dense[k][k - 1] = -1.0;
                dense[k - 1][k] = -1.0;
            }
        }
        dense[0][5] = -1.0;
        let regular = TestMatrix::from_dense(&dense);
        let mut lu = L::analyze(regular.pattern()).unwrap();
        lu.factorize(&regular.values).unwrap();
        for column in 0..6 {
            let mut values = regular.values.clone();
            values[regular.col_ptr[column]..regular.col_ptr[column + 1]].fill(0.0);
            assert_eq!(
                lu.factorize(&values),
                Err(LinearError::Singular {
                    column: Some(column)
                }),
                "{}",
                L::NAME
            );
        }

        // Malformed patterns are rejected up front.
        let bad = Pattern {
            n: 2,
            col_ptr: &[0, 2, 2],
            row_idx: &[1, 0],
        };
        assert!(matches!(L::analyze(bad), Err(LinearError::InvalidPattern)));

        let mut runner = proptest::test_runner::TestRunner::new(ProptestConfig::with_cases(64));
        runner
            .run(&well_conditioned(), |matrix| {
                let mut lu = L::analyze(matrix.pattern()).unwrap();
                lu.factorize(&matrix.values).unwrap();
                let x_true: Vec<f64> = (0..matrix.n).map(|i| 1.0 + (i as f64) * 0.25).collect();
                for transpose in [false, true] {
                    let mut x = matrix.mul(&x_true, transpose);
                    if transpose {
                        lu.solve_transpose_in_place(&mut x).unwrap();
                    } else {
                        lu.solve_in_place(&mut x).unwrap();
                    }
                    prop_assert!(max_abs_diff(&x, &x_true) < 1e-9);
                }
                Ok(())
            })
            .unwrap();
    }
}

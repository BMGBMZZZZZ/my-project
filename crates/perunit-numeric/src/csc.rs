use std::fmt;
use std::ops::{AddAssign, Range};

use crate::Complex64;

/// A sparse matrix in compressed sparse column (CSC) form.
///
/// Invariants, checked once in [`CscMatrix::try_new`] and impossible to break
/// afterwards because the structure is immutable:
///
/// * `col_ptr` has `ncols + 1` entries, starts at 0, never decreases and ends
///   at the number of stored entries;
/// * row indices are in range and strictly increasing within each column, so
///   there are no duplicates.
///
/// Values may be changed in place ([`CscMatrix::values_mut`]); the pattern may
/// not. That is what lets solvers analyse a pattern once and reuse the result.
#[derive(Clone, Debug, PartialEq)]
pub struct CscMatrix<T> {
    nrows: usize,
    ncols: usize,
    col_ptr: Vec<usize>,
    row_idx: Vec<usize>,
    values: Vec<T>,
}

/// Why a set of arrays is not a valid [`CscMatrix`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CscError {
    /// `col_ptr` must have `ncols + 1` entries.
    ColPtrLength {
        /// `ncols + 1`.
        expected: usize,
        /// Length that was passed.
        found: usize,
    },
    /// `col_ptr` must start at 0, never decrease and end at the entry count.
    ColPtrNotMonotone {
        /// First column whose range is invalid.
        col: usize,
    },
    /// `row_idx` and `values` must both have `col_ptr[ncols]` entries.
    EntryCount {
        /// `col_ptr[ncols]`.
        expected: usize,
        /// Length of `row_idx`.
        row_idx: usize,
        /// Length of `values`.
        values: usize,
    },
    /// A row index is not smaller than `nrows`.
    RowOutOfBounds {
        /// Column that holds the entry.
        col: usize,
        /// The offending row index.
        row: usize,
    },
    /// Row indices within a column must be strictly increasing.
    RowsNotSorted {
        /// Column that holds the entries.
        col: usize,
    },
}

impl fmt::Display for CscError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match *self {
            Self::ColPtrLength { expected, found } => {
                write!(f, "col_ptr has {found} entries, expected {expected}")
            }
            Self::ColPtrNotMonotone { col } => {
                write!(f, "col_ptr is not a valid column range at column {col}")
            }
            Self::EntryCount {
                expected,
                row_idx,
                values,
            } => write!(
                f,
                "col_ptr announces {expected} entries but row_idx has {row_idx} and values has {values}"
            ),
            Self::RowOutOfBounds { col, row } => {
                write!(f, "row index {row} in column {col} is out of bounds")
            }
            Self::RowsNotSorted { col } => {
                write!(f, "row indices in column {col} are not strictly increasing")
            }
        }
    }
}

impl std::error::Error for CscError {}

impl<T> CscMatrix<T> {
    /// Builds a matrix from raw CSC arrays after checking every invariant.
    pub fn try_new(
        nrows: usize,
        ncols: usize,
        col_ptr: Vec<usize>,
        row_idx: Vec<usize>,
        values: Vec<T>,
    ) -> Result<Self, CscError> {
        if col_ptr.len() != ncols + 1 {
            return Err(CscError::ColPtrLength {
                expected: ncols + 1,
                found: col_ptr.len(),
            });
        }
        if col_ptr[0] != 0 {
            return Err(CscError::ColPtrNotMonotone { col: 0 });
        }
        let nnz = col_ptr[ncols];
        if row_idx.len() != nnz || values.len() != nnz {
            return Err(CscError::EntryCount {
                expected: nnz,
                row_idx: row_idx.len(),
                values: values.len(),
            });
        }
        for col in 0..ncols {
            let (start, end) = (col_ptr[col], col_ptr[col + 1]);
            if start > end || end > nnz {
                return Err(CscError::ColPtrNotMonotone { col });
            }
            let rows = &row_idx[start..end];
            if let Some(&row) = rows.iter().find(|&&row| row >= nrows) {
                return Err(CscError::RowOutOfBounds { col, row });
            }
            if rows.windows(2).any(|pair| pair[0] >= pair[1]) {
                return Err(CscError::RowsNotSorted { col });
            }
        }
        Ok(Self {
            nrows,
            ncols,
            col_ptr,
            row_idx,
            values,
        })
    }

    /// Number of rows.
    pub fn nrows(&self) -> usize {
        self.nrows
    }

    /// Number of columns.
    pub fn ncols(&self) -> usize {
        self.ncols
    }

    /// Number of stored entries (explicit zeros count).
    pub fn nnz(&self) -> usize {
        self.values.len()
    }

    /// Column pointers: column `j` occupies `col_ptr[j]..col_ptr[j + 1]`.
    pub fn col_ptr(&self) -> &[usize] {
        &self.col_ptr
    }

    /// Row index of every stored entry, column by column.
    pub fn row_idx(&self) -> &[usize] {
        &self.row_idx
    }

    /// Value of every stored entry, aligned with [`Self::row_idx`].
    pub fn values(&self) -> &[T] {
        &self.values
    }

    /// Mutable access to the values. The pattern stays fixed.
    pub fn values_mut(&mut self) -> &mut [T] {
        &mut self.values
    }

    /// The range of entry positions that belong to column `col`.
    ///
    /// # Panics
    ///
    /// Panics if `col` is not a column of the matrix.
    pub fn col_range(&self, col: usize) -> Range<usize> {
        self.col_ptr[col]..self.col_ptr[col + 1]
    }

    /// Position of entry `(row, col)` in [`Self::values`], if it is stored.
    ///
    /// # Panics
    ///
    /// Panics if `col` is not a column of the matrix. A `row` out of range is
    /// simply not stored and gives `None`.
    pub fn position(&self, row: usize, col: usize) -> Option<usize> {
        let range = self.col_range(col);
        let start = range.start;
        self.row_idx[range]
            .binary_search(&row)
            .ok()
            .map(|offset| start + offset)
    }

    /// Every stored entry as `(row, col, value)`, column by column.
    pub fn entries(&self) -> impl Iterator<Item = (usize, usize, T)>
    where
        T: Copy,
    {
        (0..self.ncols).flat_map(move |col| {
            let range = self.col_range(col);
            range.map(move |at| (self.row_idx[at], col, self.values[at]))
        })
    }

    /// Whether `other` has exactly the same dimensions and sparsity pattern.
    pub fn same_pattern<U>(&self, other: &CscMatrix<U>) -> bool {
        self.nrows == other.nrows
            && self.ncols == other.ncols
            && self.col_ptr == other.col_ptr
            && self.row_idx == other.row_idx
    }
}

impl<T: Copy + AddAssign> CscMatrix<T> {
    /// Builds a matrix from `(row, col, value)` triplets in any order.
    /// Entries that address the same position are added up.
    ///
    /// # Panics
    ///
    /// Panics if a triplet is out of bounds.
    pub fn from_triplets(nrows: usize, ncols: usize, triplets: &[(usize, usize, T)]) -> Self {
        let mut sorted: Vec<(usize, usize, T)> = triplets.to_vec();
        for &(row, col, _) in &sorted {
            assert!(
                row < nrows && col < ncols,
                "triplet ({row}, {col}) is out of bounds"
            );
        }
        sorted.sort_by_key(|&(row, col, _)| (col, row));

        let mut col_ptr = vec![0usize; ncols + 1];
        let mut row_idx = Vec::with_capacity(sorted.len());
        let mut values: Vec<T> = Vec::with_capacity(sorted.len());
        let mut last: Option<(usize, usize)> = None;
        for (row, col, value) in sorted {
            if last == Some((row, col)) {
                let slot = values.last_mut().expect("a previous entry exists");
                *slot += value;
            } else {
                row_idx.push(row);
                values.push(value);
                col_ptr[col + 1] += 1;
                last = Some((row, col));
            }
        }
        for col in 0..ncols {
            col_ptr[col + 1] += col_ptr[col];
        }
        Self {
            nrows,
            ncols,
            col_ptr,
            row_idx,
            values,
        }
    }
}

impl CscMatrix<Complex64> {
    /// Computes `y = A x`.
    ///
    /// # Panics
    ///
    /// Panics if `x` or `y` do not match the matrix dimensions.
    pub fn mul_vec_into(&self, x: &[Complex64], y: &mut [Complex64]) {
        assert_eq!(x.len(), self.ncols, "x must have one entry per column");
        assert_eq!(y.len(), self.nrows, "y must have one entry per row");
        y.fill(Complex64::ZERO);
        for (col, &xj) in x.iter().enumerate() {
            let range = self.col_range(col);
            for (&row, &value) in self.row_idx[range.clone()].iter().zip(&self.values[range]) {
                y[row] += value * xj;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_invalid_arrays() {
        let ok = CscMatrix::try_new(2, 2, vec![0, 1, 2], vec![0, 1], vec![1.0, 2.0]);
        assert!(ok.is_ok());

        let short = CscMatrix::try_new(2, 2, vec![0, 2], vec![0, 1], vec![1.0, 2.0]);
        assert_eq!(
            short,
            Err(CscError::ColPtrLength {
                expected: 3,
                found: 2
            })
        );

        let count = CscMatrix::try_new(2, 2, vec![0, 1, 2], vec![0], vec![1.0, 2.0]);
        assert_eq!(
            count,
            Err(CscError::EntryCount {
                expected: 2,
                row_idx: 1,
                values: 2
            })
        );

        let decreasing = CscMatrix::try_new(2, 2, vec![0, 2, 1], vec![0], vec![1.0]);
        assert_eq!(decreasing, Err(CscError::ColPtrNotMonotone { col: 0 }));

        let out_of_bounds = CscMatrix::try_new(2, 2, vec![0, 1, 2], vec![0, 2], vec![1.0, 2.0]);
        assert_eq!(
            out_of_bounds,
            Err(CscError::RowOutOfBounds { col: 1, row: 2 })
        );

        let unsorted = CscMatrix::try_new(2, 1, vec![0, 2], vec![1, 0], vec![1.0, 2.0]);
        assert_eq!(unsorted, Err(CscError::RowsNotSorted { col: 0 }));

        let duplicate = CscMatrix::try_new(2, 1, vec![0, 2], vec![1, 1], vec![1.0, 2.0]);
        assert_eq!(duplicate, Err(CscError::RowsNotSorted { col: 0 }));
    }

    #[test]
    fn a_matrix_gives_back_its_entries() {
        let entries = [(0, 0, 2.0), (2, 0, 3.0), (1, 2, 5.0), (2, 2, 0.0)];
        let m = CscMatrix::from_triplets(3, 3, &entries);
        assert!(m.entries().eq(entries));
    }

    #[test]
    fn triplets_are_sorted_and_summed() {
        let m = CscMatrix::from_triplets(
            3,
            3,
            &[
                (2, 2, 1.0),
                (0, 0, 2.0),
                (1, 0, 3.0),
                (0, 0, 4.0),
                (0, 2, 5.0),
            ],
        );
        assert_eq!(m.col_ptr(), &[0, 2, 2, 4]);
        assert_eq!(m.row_idx(), &[0, 1, 0, 2]);
        assert_eq!(m.values(), &[6.0, 3.0, 5.0, 1.0]);
        assert_eq!(m.position(1, 0), Some(1));
        assert_eq!(m.position(1, 1), None);

        let rebuilt = CscMatrix::try_new(
            3,
            3,
            m.col_ptr().to_vec(),
            m.row_idx().to_vec(),
            m.values().to_vec(),
        );
        assert_eq!(rebuilt.as_ref(), Ok(&m));
    }

    #[test]
    fn complex_matrix_vector_product() {
        let j = Complex64::new(0.0, 1.0);
        let m = CscMatrix::from_triplets(
            2,
            2,
            &[
                (0, 0, Complex64::new(1.0, 0.0)),
                (1, 0, j),
                (1, 1, Complex64::new(2.0, 0.0)),
            ],
        );
        let x = [Complex64::new(1.0, 1.0), Complex64::new(0.0, -1.0)];
        let mut y = [Complex64::ZERO; 2];
        m.mul_vec_into(&x, &mut y);
        assert_eq!(y[0], Complex64::new(1.0, 1.0));
        assert_eq!(y[1], j * x[0] + Complex64::new(2.0, 0.0) * x[1]);
    }

    #[test]
    fn remaining_invalid_layouts_are_rejected() {
        let not_from_zero = CscMatrix::try_new(2, 2, vec![1, 1, 2], vec![0, 1], vec![1.0, 2.0]);
        assert_eq!(not_from_zero, Err(CscError::ColPtrNotMonotone { col: 0 }));

        let short_values = CscMatrix::try_new(2, 2, vec![0, 1, 2], vec![0, 1], vec![1.0]);
        assert_eq!(
            short_values,
            Err(CscError::EntryCount {
                expected: 2,
                row_idx: 2,
                values: 1
            })
        );

        let past_the_end = CscMatrix::try_new(2, 2, vec![0, 3, 2], vec![0, 1], vec![1.0, 2.0]);
        assert_eq!(past_the_end, Err(CscError::ColPtrNotMonotone { col: 0 }));
    }

    #[test]
    fn product_overwrites_the_output_and_patterns_compare() {
        let m = CscMatrix::from_triplets(
            2,
            2,
            &[
                (0, 0, Complex64::new(2.0, 0.0)),
                (1, 1, Complex64::new(0.0, 1.0)),
            ],
        );
        let x = [Complex64::ONE, Complex64::ONE];
        let mut y = [Complex64::new(7.0, 7.0); 2];
        m.mul_vec_into(&x, &mut y);
        assert_eq!(y, [Complex64::new(2.0, 0.0), Complex64::new(0.0, 1.0)]);

        let same = CscMatrix::from_triplets(2, 2, &[(0, 0, 1.0), (1, 1, 5.0)]);
        let other = CscMatrix::from_triplets(2, 2, &[(0, 0, 1.0), (0, 1, 5.0)]);
        let wider = CscMatrix::from_triplets(2, 3, &[(0, 0, 1.0), (1, 1, 5.0)]);
        assert!(m.same_pattern(&same));
        assert!(!m.same_pattern(&other));
        assert!(!m.same_pattern(&wider));
        assert_eq!(m.position(5, 0), None, "a row out of range is not stored");
    }
}

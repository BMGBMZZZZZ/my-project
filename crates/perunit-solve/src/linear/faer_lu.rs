//! Pure-Rust sparse LU on top of [faer](https://docs.rs/faer).

use std::fmt;

use faer::dyn_stack::{MemBuffer, MemStack, StackReq};
use faer::perm::PermRef;
use faer::sparse::linalg::LuError;
use faer::sparse::linalg::amd;
use faer::sparse::linalg::lu::simplicial::{self, SimplicialLu};
use faer::sparse::{SparseColMatRef, SymbolicSparseColMat};
use faer::{Conj, MatMut, Par};

use super::{LinearError, Pattern, Pivot, SparseLu, check_pattern};

/// Sparse LU in pure Rust: approximate-minimum-degree ordering of `A + Aᵀ`
/// followed by faer's left-looking (Gilbert-Peierls) factorization with
/// partial pivoting.
///
/// The ordering is computed once in [`SparseLu::analyze`]. Every
/// [`SparseLu::factorize`] call pivots afresh, so it is numerically as robust
/// as the first one; the price is that there is no cheaper "refactor with the
/// old pivots" path. `docs/adr/0002-linear-solver.md` has the measurements
/// behind the choice of ordering.
pub struct FaerLu {
    pattern: SymbolicSparseColMat<usize>,
    col_perm: Vec<usize>,
    col_perm_inv: Vec<usize>,
    row_perm: Vec<usize>,
    row_perm_inv: Vec<usize>,
    lu: SimplicialLu<usize, f64>,
    workspace: MemBuffer,
    factorized: bool,
}

/// Column orderings [`FaerLu`] can be built with.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum FaerOrdering {
    /// Approximate minimum degree on the pattern of `A + Aᵀ`. The default, and
    /// the right choice for matrices with a (nearly) symmetric pattern such as
    /// power-flow Jacobians.
    #[default]
    Amd,
    /// Keep the columns in their given order. Only useful to measure what the
    /// ordering buys.
    Natural,
}

impl fmt::Debug for FaerLu {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("FaerLu")
            .field("n", &self.pattern.nrows())
            .field("nnz", &self.pattern.row_idx().len())
            .field("factorized", &self.factorized)
            .finish_non_exhaustive()
    }
}

impl FaerLu {
    /// Like [`SparseLu::analyze`], with an explicit column ordering.
    pub fn analyze_with(pattern: Pattern<'_>, ordering: FaerOrdering) -> Result<Self, LinearError> {
        check_pattern(pattern)?;
        let n = pattern.n;
        let nnz = pattern.nnz();
        let pattern = SymbolicSparseColMat::<usize>::new_checked(
            n,
            n,
            pattern.col_ptr.to_vec(),
            None,
            pattern.row_idx.to_vec(),
        );

        let mut col_perm: Vec<usize> = (0..n).collect();
        let mut col_perm_inv: Vec<usize> = (0..n).collect();
        if ordering == FaerOrdering::Amd {
            let mut scratch = alloc(amd::order_scratch::<usize>(n, nnz))?;
            amd::order(
                &mut col_perm,
                &mut col_perm_inv,
                pattern.as_ref(),
                amd::Control::default(),
                MemStack::new(&mut scratch),
            )
            .map_err(|_| LinearError::Backend("fill-reducing ordering failed"))?;
        }

        let workspace = alloc(StackReq::any_of(&[
            simplicial::factorize_simplicial_numeric_lu_scratch::<usize, f64>(n, n),
            simplicial::solve_in_place_scratch::<usize, f64>(n, 1, Par::Seq),
            simplicial::solve_transpose_in_place_scratch::<usize, f64>(n, 1, Par::Seq),
        ]))?;

        Ok(Self {
            pattern,
            col_perm,
            col_perm_inv,
            row_perm: vec![0; n],
            row_perm_inv: vec![0; n],
            lu: SimplicialLu::new(),
            workspace,
            factorized: false,
        })
    }

    fn n(&self) -> usize {
        self.pattern.nrows()
    }

    /// Smallest and largest pivot magnitude of the current factorization.
    ///
    /// Their ratio is a cheap, optimistic indicator of how close the matrix is
    /// to singular (the same quantity KLU reports as `rcond`).
    pub fn pivot_range(&self) -> Option<(f64, f64)> {
        if !self.factorized || self.n() == 0 {
            return None;
        }
        let u = self.lu.u_factor_unsorted();
        let (col_ptr, values) = (u.col_ptr(), u.val());
        let pivots = (0..self.n()).map(|col| values[col_ptr[col + 1] - 1].abs());
        Some(pivots.fold((f64::INFINITY, 0.0), |(lo, hi), p| (lo.min(p), hi.max(p))))
    }

    fn check_rhs(&self, rhs: &[f64]) -> Result<(), LinearError> {
        if !self.factorized {
            return Err(LinearError::NotFactorized);
        }
        if rhs.len() != self.n() {
            return Err(LinearError::RhsLength {
                expected: self.n(),
                found: rhs.len(),
            });
        }
        Ok(())
    }
}

fn alloc(req: StackReq) -> Result<MemBuffer, LinearError> {
    MemBuffer::try_new(req).map_err(|_| LinearError::Backend("out of memory"))
}

impl SparseLu for FaerLu {
    const NAME: &'static str = "faer";

    fn analyze(pattern: Pattern<'_>) -> Result<Self, LinearError> {
        Self::analyze_with(pattern, FaerOrdering::default())
    }

    fn factorize(&mut self, values: &[f64]) -> Result<(), LinearError> {
        self.factorized = false;
        let nnz = self.pattern.row_idx().len();
        if values.len() != nnz {
            return Err(LinearError::ValueCount {
                expected: nnz,
                found: values.len(),
            });
        }
        let n = self.n();
        let matrix = SparseColMatRef::<'_, usize, f64>::new(self.pattern.as_ref(), values);
        let col_perm = PermRef::<'_, usize>::new_checked(&self.col_perm, &self.col_perm_inv, n);
        simplicial::factorize_simplicial_numeric_lu(
            &mut self.row_perm,
            &mut self.row_perm_inv,
            &mut self.lu,
            matrix,
            col_perm,
            MemStack::new(&mut self.workspace),
        )
        .map_err(|err| match err {
            LuError::SymbolicSingular { index } => LinearError::Singular {
                column: Some(self.col_perm[index]),
            },
            LuError::Generic(_) => LinearError::Backend("out of memory"),
        })?;

        // Partial pivoting happily divides by a zero pivot. Catch that here so
        // a singular matrix is an error and not a vector of NaNs later on.
        let u = self.lu.u_factor_unsorted();
        let (col_ptr, u_values) = (u.col_ptr(), u.val());
        for col in 0..n {
            let pivot = u_values[col_ptr[col + 1] - 1];
            if pivot == 0.0 || !pivot.is_finite() {
                return Err(LinearError::Singular {
                    column: Some(self.col_perm[col]),
                });
            }
        }
        self.factorized = true;
        Ok(())
    }

    fn solve_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError> {
        self.check_rhs(rhs)?;
        let n = self.n();
        self.lu.solve_in_place_with_conj(
            PermRef::<'_, usize>::new_checked(&self.row_perm, &self.row_perm_inv, n),
            PermRef::<'_, usize>::new_checked(&self.col_perm, &self.col_perm_inv, n),
            Conj::No,
            MatMut::from_column_major_slice_mut(rhs, n, 1),
            Par::Seq,
            MemStack::new(&mut self.workspace),
        );
        Ok(())
    }

    fn solve_transpose_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError> {
        self.check_rhs(rhs)?;
        let n = self.n();
        self.lu.solve_transpose_in_place_with_conj(
            PermRef::<'_, usize>::new_checked(&self.row_perm, &self.row_perm_inv, n),
            PermRef::<'_, usize>::new_checked(&self.col_perm, &self.col_perm_inv, n),
            Conj::No,
            MatMut::from_column_major_slice_mut(rhs, n, 1),
            Par::Seq,
            MemStack::new(&mut self.workspace),
        );
        Ok(())
    }

    fn pivots(&self) -> Option<Vec<Pivot>> {
        if !self.factorized {
            return None;
        }
        let u = self.lu.u_factor_unsorted();
        let (col_ptr, values) = (u.col_ptr(), u.val());
        let steps = (0..self.n()).map(|step| Pivot {
            row: self.row_perm[step],
            column: self.col_perm[step],
            is_negative: values[col_ptr[step + 1] - 1] < 0.0,
        });
        Some(steps.collect())
    }

    fn factor_nnz(&self) -> Option<usize> {
        self.factorized.then(|| {
            self.lu.l_factor_unsorted().compute_nnz() + self.lu.u_factor_unsorted().compute_nnz()
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::linear::testing::{self, TestMatrix};

    #[test]
    fn passes_backend_conformance() {
        testing::conformance::<FaerLu>();
    }

    #[test]
    fn natural_ordering_gives_the_same_solution() {
        let matrix = TestMatrix::from_dense(&[
            vec![4.0, 1.0, 0.0, 0.0],
            vec![1.0, 4.0, 1.0, 0.0],
            vec![0.0, 1.0, 4.0, 1.0],
            vec![2.0, 0.0, 1.0, 4.0],
        ]);
        let x_true = [1.0, 2.0, 3.0, 4.0];
        let mut solutions = Vec::new();
        for ordering in [FaerOrdering::Amd, FaerOrdering::Natural] {
            let mut lu = FaerLu::analyze_with(matrix.pattern(), ordering).unwrap();
            lu.factorize(&matrix.values).unwrap();
            let mut x = matrix.mul(&x_true, false);
            lu.solve_in_place(&mut x).unwrap();
            solutions.push(x);
        }
        for (a, b) in solutions[0].iter().zip(&solutions[1]) {
            assert!((a - b).abs() < 1e-12);
        }
        for (a, b) in solutions[0].iter().zip(&x_true) {
            assert!((a - b).abs() < 1e-12);
        }
    }

    #[test]
    fn reports_fill_and_pivots() {
        let matrix = TestMatrix::from_dense(&[vec![2.0, 0.0], vec![0.0, 8.0]]);
        let mut lu = FaerLu::analyze(matrix.pattern()).unwrap();
        assert_eq!(lu.factor_nnz(), None);
        assert_eq!(lu.pivot_range(), None);
        lu.factorize(&matrix.values).unwrap();
        // L holds a unit diagonal, U the pivots: 2 + 2 entries.
        assert_eq!(lu.factor_nnz(), Some(4));
        assert_eq!(lu.pivot_range(), Some((2.0, 8.0)));
        assert_eq!(lu.pivots().unwrap().len(), 2);
    }
}

//! KLU (SuiteSparse) behind the [`SparseLu`] trait. Enabled by the `klu` feature.
//!
//! This is the only module of the workspace that contains `unsafe` code: it is
//! a thin wrapper around the C API. KLU is LGPL-2.1-or-later and gets linked
//! statically, which is why the feature is off by default.
#![allow(unsafe_code)]

use std::fmt;
use std::mem::MaybeUninit;
use std::ptr;

use klu_sys::{KluCommon, KluNumeric, KluSymbolic};

use super::{LinearError, Pattern, SparseLu, check_pattern};

const KLU_OK: i32 = 0;
const KLU_SINGULAR: i32 = 1;

/// Sparse LU through KLU: block triangular form, AMD ordering and a
/// left-looking factorization, as used by most circuit and power-flow codes.
///
/// The first [`SparseLu::factorize`] call pivots. Later calls reuse that pivot
/// order (`klu_refactor`), which is KLU's fast path for a sequence of matrices
/// with slowly changing values; if a reused pivot turns out to be zero the
/// matrix is factorized from scratch with fresh pivoting.
pub struct KluLu {
    n: i32,
    col_ptr: Vec<i32>,
    row_idx: Vec<i32>,
    common: Box<KluCommon>,
    symbolic: *mut KluSymbolic,
    numeric: *mut KluNumeric,
    factorized: bool,
}

// SAFETY: the KLU objects are plain heap allocations without thread affinity
// and `KluLu` owns them exclusively, so moving it to another thread is fine.
// It is deliberately not `Sync`: every KLU call mutates `common`.
unsafe impl Send for KluLu {}

impl fmt::Debug for KluLu {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("KluLu")
            .field("n", &self.n)
            .field("nnz", &self.row_idx.len())
            .field("factorized", &self.factorized)
            .finish_non_exhaustive()
    }
}

impl KluLu {
    fn values_ptr(values: &[f64]) -> *mut f64 {
        // KLU declares the value array non-const but only reads from it.
        values.as_ptr().cast_mut()
    }

    fn free_numeric(&mut self) {
        if !self.numeric.is_null() {
            // SAFETY: `numeric` came from `klu_factor` with this `common` and
            // has not been freed; KLU resets the pointer to null.
            unsafe { klu_sys::klu_free_numeric(&mut self.numeric, &mut *self.common) };
            self.numeric = ptr::null_mut();
        }
    }

    /// Factorizes with fresh partial pivoting (`klu_factor`), discarding any
    /// remembered pivot order. [`SparseLu::factorize`] does this on its first
    /// call and whenever the remembered order fails; call it directly to force
    /// it, for example after the values have changed a lot.
    pub fn factorize_with_pivoting(&mut self, values: &[f64]) -> Result<(), LinearError> {
        self.factorized = false;
        if values.len() != self.row_idx.len() {
            return Err(LinearError::ValueCount {
                expected: self.row_idx.len(),
                found: values.len(),
            });
        }
        self.free_numeric();
        let (ap, ai, ax) = (
            self.col_ptr.as_ptr(),
            self.row_idx.as_ptr(),
            Self::values_ptr(values),
        );
        // SAFETY: the arrays describe the analysed pattern, `values` has one
        // entry per stored position and `symbolic` is live.
        self.numeric = unsafe { klu_sys::klu_factor(ap, ai, ax, self.symbolic, &mut *self.common) };
        if self.numeric.is_null() || self.common.status != KLU_OK {
            let singular = self.common.status == KLU_SINGULAR;
            // KLU gives the column of the matrix, or `n` or -1 for none
            let column = usize::try_from(self.common.singular_col)
                .ok()
                .filter(|&column| column < self.col_ptr.len() - 1);
            self.free_numeric();
            return Err(if singular {
                LinearError::Singular { column }
            } else {
                LinearError::Backend("klu_factor failed")
            });
        }
        self.factorized = true;
        Ok(())
    }

    /// Reciprocal condition estimate of the current factorization as KLU
    /// computes it: the ratio of the smallest to the largest pivot magnitude.
    pub fn rcond(&mut self) -> Option<f64> {
        if !self.factorized {
            return None;
        }
        // SAFETY: both objects are live and belong to `common`.
        let ok = unsafe { klu_sys::klu_rcond(self.symbolic, self.numeric, &mut *self.common) };
        (ok != 0).then_some(self.common.rcond)
    }

    fn check_rhs(&self, rhs: &[f64]) -> Result<(), LinearError> {
        if !self.factorized {
            return Err(LinearError::NotFactorized);
        }
        if rhs.len() != self.n as usize {
            return Err(LinearError::RhsLength {
                expected: self.n as usize,
                found: rhs.len(),
            });
        }
        Ok(())
    }
}

impl Drop for KluLu {
    fn drop(&mut self) {
        self.free_numeric();
        if !self.symbolic.is_null() {
            // SAFETY: `symbolic` came from `klu_analyze` with this `common`.
            unsafe { klu_sys::klu_free_symbolic(&mut self.symbolic, &mut *self.common) };
        }
    }
}

impl SparseLu for KluLu {
    const NAME: &'static str = "klu";

    fn analyze(pattern: Pattern<'_>) -> Result<Self, LinearError> {
        check_pattern(pattern)?;
        let to_i32 = |x: usize| i32::try_from(x).map_err(|_| LinearError::InvalidPattern);
        let n = to_i32(pattern.n)?;
        let col_ptr = pattern
            .col_ptr
            .iter()
            .map(|&p| to_i32(p))
            .collect::<Result<Vec<_>, _>>()?;
        let row_idx = pattern
            .row_idx
            .iter()
            .map(|&r| to_i32(r))
            .collect::<Result<Vec<_>, _>>()?;

        let mut common = MaybeUninit::<KluCommon>::zeroed();
        // SAFETY: `klu_defaults` initializes every field of the struct, and
        // all-zero bytes are a valid `KluCommon` to begin with (plain numbers,
        // a null pointer and a `None` callback).
        let mut common = unsafe {
            klu_sys::klu_defaults(common.as_mut_ptr());
            Box::new(common.assume_init())
        };

        // SAFETY: the arrays describe a valid n x n CSC pattern (checked above)
        // and outlive the call; KLU copies what it needs.
        let symbolic =
            unsafe { klu_sys::klu_analyze(n, col_ptr.as_ptr(), row_idx.as_ptr(), &mut *common) };
        if symbolic.is_null() {
            return Err(match common.status {
                KLU_SINGULAR => LinearError::Singular { column: None },
                KLU_OK => LinearError::Backend("klu_analyze returned no result"),
                _ => LinearError::Backend("klu_analyze failed"),
            });
        }
        Ok(Self {
            n,
            col_ptr,
            row_idx,
            common,
            symbolic,
            numeric: ptr::null_mut(),
            factorized: false,
        })
    }

    fn factorize(&mut self, values: &[f64]) -> Result<(), LinearError> {
        self.factorized = false;
        if values.len() != self.row_idx.len() {
            return Err(LinearError::ValueCount {
                expected: self.row_idx.len(),
                found: values.len(),
            });
        }
        if !self.numeric.is_null() {
            let (ap, ai, ax) = (
                self.col_ptr.as_ptr(),
                self.row_idx.as_ptr(),
                Self::values_ptr(values),
            );
            // SAFETY: pattern, symbolic and numeric objects belong together and
            // `values` has one entry per stored position.
            let ok = unsafe {
                klu_sys::klu_refactor(ap, ai, ax, self.symbolic, self.numeric, &mut *self.common)
            };
            if ok != 0 && self.common.status == KLU_OK {
                self.factorized = true;
                return Ok(());
            }
            // The old pivot order does not work for these values: start over.
        }
        self.factorize_with_pivoting(values)
    }

    fn factorize_afresh(&mut self, values: &[f64]) -> Result<(), LinearError> {
        // KLU keeps to the diagonal down to a thousandth of the largest entry
        let usual = std::mem::replace(&mut self.common.tol, 1.0);
        let done = self.factorize_with_pivoting(values);
        self.common.tol = usual;
        done
    }

    fn solve_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError> {
        self.check_rhs(rhs)?;
        // SAFETY: the factorization is live and `rhs` has `n` entries.
        let ok = unsafe {
            klu_sys::klu_solve(
                self.symbolic,
                self.numeric,
                self.n,
                1,
                rhs.as_mut_ptr(),
                &mut *self.common,
            )
        };
        if ok != 0 {
            Ok(())
        } else {
            Err(LinearError::Backend("klu_solve failed"))
        }
    }

    fn solve_transpose_in_place(&mut self, rhs: &mut [f64]) -> Result<(), LinearError> {
        self.check_rhs(rhs)?;
        // SAFETY: the factorization is live and `rhs` has `n` entries.
        let ok = unsafe {
            klu_sys::klu_tsolve(
                self.symbolic,
                self.numeric,
                self.n,
                1,
                rhs.as_mut_ptr(),
                &mut *self.common,
            )
        };
        if ok != 0 {
            Ok(())
        } else {
            Err(LinearError::Backend("klu_tsolve failed"))
        }
    }

    /// Entries of `L` and `U` inside the diagonal blocks. Entries in the
    /// off-diagonal blocks of the block triangular form are not counted.
    fn factor_nnz(&self) -> Option<usize> {
        if !self.factorized {
            return None;
        }
        // SAFETY: `klu_numeric` starts with the `int` fields n, nblocks, lnz,
        // unz (klu.h); the pointer is live and suitably aligned for `i32`.
        let header = unsafe { &*self.numeric.cast::<[i32; 4]>() };
        usize::try_from(header[2])
            .ok()
            .zip(usize::try_from(header[3]).ok())
            .map(|(l, u)| l + u)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::linear::testing::{self, TestMatrix};

    #[test]
    fn passes_backend_conformance() {
        testing::conformance::<KluLu>();
    }

    #[test]
    fn refactor_falls_back_to_fresh_pivoting() {
        // First matrix pivots on the diagonal. The second one has a zero there,
        // so the remembered pivot order is unusable.
        let first = TestMatrix::from_dense(&[vec![4.0, 1.0], vec![1.0, 3.0]]);
        let mut lu = KluLu::analyze(first.pattern()).unwrap();
        lu.factorize(&first.values).unwrap();
        assert!(lu.rcond().unwrap() > 0.1);

        let second = TestMatrix {
            values: vec![0.0, 1.0, 1.0, 3.0],
            ..first
        };
        lu.factorize(&second.values).unwrap();
        let x_true = [2.0, -1.0];
        let mut x = second.mul(&x_true, false);
        lu.solve_in_place(&mut x).unwrap();
        assert!((x[0] - x_true[0]).abs() < 1e-12 && (x[1] - x_true[1]).abs() < 1e-12);
    }

    #[test]
    fn reports_fill() {
        let matrix = TestMatrix::from_dense(&[vec![2.0, 1.0], vec![1.0, 8.0]]);
        let mut lu = KluLu::analyze(matrix.pattern()).unwrap();
        assert_eq!(lu.factor_nnz(), None);
        lu.factorize(&matrix.values).unwrap();
        // Dense 2 x 2: L and U each hold their diagonal plus one entry.
        assert_eq!(lu.factor_nnz(), Some(6));
    }
}

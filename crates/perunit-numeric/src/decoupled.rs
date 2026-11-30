use crate::CscMatrix;

/// The two constant matrices of a fast-decoupled power flow, per-unit,
/// `n x n` each: `b_p` relates active power to voltage angles, `b_q`
/// reactive power to voltage magnitudes.
///
/// The compile layer builds them from the branches (which resistances,
/// shunts, ratios and phase shifts each leaves out is what tells the
/// variants of the method apart); the solve layer factorizes the parts it
/// needs once and iterates. They steer the iteration only: the solution is
/// that of the [`PfProblem`](crate::PfProblem) they come with.
#[derive(Clone, Debug, PartialEq)]
pub struct DecoupledMatrices {
    /// For the angles: active power over voltage magnitude against angle.
    pub b_p: CscMatrix<f64>,
    /// For the magnitudes: reactive power over voltage magnitude against magnitude.
    pub b_q: CscMatrix<f64>,
}

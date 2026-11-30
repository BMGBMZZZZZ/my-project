use crate::CscMatrix;

/// A DC power flow: the linear problem `B theta = p` for the voltage angles,
/// with the angles of the reference buses given.
///
/// The compile layer builds it from branch reactances, off-nominal ratios and
/// phase shifts; the solve layer solves it without knowing where it came
/// from. Its solution is the start vector pandapower calls `init="dc"`.
#[derive(Clone, Debug, PartialEq)]
pub struct DcProblem {
    /// Bus susceptance matrix, per-unit, `n x n`, symmetric.
    pub b: CscMatrix<f64>,
    /// Net active power injected at each bus, per-unit, less what phase
    /// shifters and shunt conductances take.
    pub p: Vec<f64>,
    /// The angle in radians at every reference bus, `None` elsewhere.
    pub reference: Vec<Option<f64>>,
}

impl DcProblem {
    /// Number of buses.
    pub fn n_bus(&self) -> usize {
        self.p.len()
    }
}

//! The compile layer of perunit: from components to numbers.
//!
//! **Status: placeholder (arrives in M1, switches and islands in M2).**
//!
//! Pipeline:
//!
//! 1. topology analysis: closed bus-bus switches merge buses, open switches
//!    disconnect branch ends;
//! 2. electrical islands: connected components, each needs a reference bus;
//! 3. per-unit conversion and element models (pi and T equivalents, tap
//!    changers, phase shifters, shunts), aligned with pandapower's conventions;
//! 4. assembly of the bus admittance matrix and the injection vectors into a
//!    `perunit_numeric::PfProblem`, plus the index maps that lead from every
//!    row of the numeric problem back to the component that produced it.
//!
//! Contract: depends on `perunit-model` and `perunit-numeric`. It knows
//! nothing about solvers, and solvers know nothing about components.

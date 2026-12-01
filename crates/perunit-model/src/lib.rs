//! The model layer of perunit: what a network *is*.
//!
//! **Status: placeholder (arrives in M1).**
//!
//! This crate will hold the component tables (buses, lines, two- and
//! three-winding transformers, switches, loads, generators, shunts, external
//! grids, ...) with the same columns, units and index semantics as pandapower,
//! so that a row here can always be traced back to `net.line.loc[42]`.
//!
//! Contract:
//!
//! * plain data in engineering units (kV, MW, Mvar, ohm per km, percent), no
//!   per-unit values and no topology processing;
//! * no dependency on any other perunit crate;
//! * the data layout (struct-of-arrays tables or an entity-component store)
//!   is decided in an ADR at the start of M1.

//! The batch layer of perunit: many power flows, one loop in Rust.
//!
//! **Status: placeholder (arrives in M3).**
//!
//! Time series, N-1 and multi-scenario studies. This layer orchestrates: it
//! calls the compile layer and the solve layer, reuses symbolic
//! factorizations across problems that share a structure, warm-starts from
//! neighbouring solutions and spreads independent problems over threads.
//!
//! Contract: may depend on every lower layer; nothing depends on it except
//! the API layer.

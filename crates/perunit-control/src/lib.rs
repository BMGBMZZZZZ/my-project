//! The controller layer of perunit.
//!
//! **Status: placeholder (reactive limits in M2, tap changers after).**
//!
//! Discrete and continuous controls that sit around, or inside, the power
//! flow: generator reactive limits, transformer tap changers, voltage
//! regulation. Like the batch layer this is orchestration on top of the
//! compile and solve layers.
//!
//! Contract: may depend on every lower layer; nothing depends on it except
//! the batch layer and the API layer.

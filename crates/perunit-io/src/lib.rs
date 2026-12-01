//! File formats of perunit (part of the API layer).
//!
//! **Status: placeholder (pandapower JSON arrives in M1, MATPOWER in M2).**
//!
//! Readers and writers translate between files and the tables of
//! `perunit-model`. They do not interpret the network electrically.
//!
//! Planned formats:
//!
//! * pandapower JSON as written by `pandapower.to_json` (format version 3.x):
//!   a JSON object whose tables are themselves JSON documents encoded as
//!   strings (`"orient": "split"`), with a `dtype` map per table;
//! * MATPOWER case files;
//! * CIM/CGMES later, if there is demand.
//!
//! Contract: depends on `perunit-model` only.

//! File formats of perunit (part of the API layer).
//!
//! Readers translate between files and the tables of `perunit-model`. They do
//! not interpret the network electrically: a reader that succeeds has found
//! well-formed tables, not a network that makes sense.
//!
//! Formats:
//!
//! * [`pandapower`]: JSON as written by `pandapower.to_json`, format version 3;
//! * [`matpower`]: MATPOWER case files, case format version 2;
//! * CIM/CGMES: later, if there is demand.
//!
//! Contract: depends on `perunit-model` only (and on a JSON parser).
//!
//! ```
//! # fn main() -> Result<(), perunit_io::pandapower::ReadError> {
//! let file = r#"{"_module": "pandapower.auxiliary", "_class": "pandapowerNet", "_object": {
//!     "format_version": "3.3.0", "f_hz": 50, "sn_mva": 100,
//!     "bus": {"_module": "pandas.core.frame", "_class": "DataFrame", "orient": "split",
//!             "_object": "{\"columns\":[\"vn_kv\"],\"index\":[0,1],\"data\":[[110.0],[20.0]]}"}}}"#;
//! let (net, report) = perunit_io::pandapower::read_str(file)?;
//! assert_eq!(net.buses.vn_kv, [110.0, 20.0]);
//! assert_eq!(net.sn_mva, 100.0);
//! assert!(report.unsupported.is_empty());
//! # Ok(())
//! # }
//! ```

pub mod matpower;
pub mod pandapower;

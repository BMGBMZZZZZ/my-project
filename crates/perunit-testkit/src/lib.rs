//! Test support for perunit. Not published.
//!
//! * Loads the pandapower reference data that `validation/generate_reference.py`
//!   writes into `validation/reference/`.
//! * Holds the conformance thresholds and the comparison that decides whether
//!   a result "agrees with pandapower".
//!
//! The functions here panic with a descriptive message when the reference data
//! is missing or malformed. That is the right behaviour for test code: the
//! fix is always "regenerate the reference", never "handle the error".

use std::fs;
use std::path::{Path, PathBuf};

use perunit_numeric::{BusType, Complex64, CscMatrix, PfProblem};
use serde::Deserialize;

/// Largest voltage magnitude deviation from the reference that still counts
/// as agreement, per-unit.
pub const VM_TOLERANCE_PU: f64 = 1e-6;

/// Largest voltage angle deviation from the reference that still counts as
/// agreement, degrees.
pub const VA_TOLERANCE_DEGREE: f64 = 1e-4;

/// One reference case at the solver boundary: the problem pandapower handed to
/// its Newton kernel and the voltages it got back.
#[derive(Clone, Debug)]
pub struct ReferenceCase {
    /// Case name, which is also the directory name.
    pub name: String,
    /// The numeric problem. `v_start` is the start vector pandapower used
    /// (DC initialisation), so iteration counts are comparable.
    pub problem: PfProblem,
    /// Voltages pandapower's kernel returned, per-unit.
    pub v_ref: Vec<Complex64>,
    /// Newton steps pandapower took.
    pub iterations: usize,
    /// pandapower bus index of every row of `net.bus`.
    pub bus_index: Vec<i64>,
    /// Position in the numeric problem of every row of `net.bus`. Buses that
    /// are fused by closed bus-bus switches share a position; positions at or
    /// beyond `problem.n_bus()` mark buses that are not part of the problem.
    pub bus_lookup: Vec<usize>,
}

#[derive(Deserialize)]
struct ComplexArray {
    re: Vec<f64>,
    im: Vec<f64>,
}

impl ComplexArray {
    fn into_vec(self, what: &str) -> Vec<Complex64> {
        assert_eq!(
            self.re.len(),
            self.im.len(),
            "{what}: re and im differ in length"
        );
        self.re
            .into_iter()
            .zip(self.im)
            .map(|(re, im)| Complex64::new(re, im))
            .collect()
    }
}

#[derive(Deserialize)]
struct YbusFile {
    format: String,
    indptr: Vec<usize>,
    indices: Vec<usize>,
    re: Vec<f64>,
    im: Vec<f64>,
}

#[derive(Deserialize)]
struct KernelFile {
    reference_format: u32,
    base_mva: f64,
    n_bus: usize,
    ybus: YbusFile,
    sbus: ComplexArray,
    v0: ComplexArray,
    #[serde(rename = "ref")]
    reference: Vec<usize>,
    pv: Vec<usize>,
    pq: Vec<usize>,
    v: ComplexArray,
    iterations: usize,
    bus_index: Vec<i64>,
    bus_lookup: Vec<usize>,
}

#[derive(Deserialize)]
struct IndexFile {
    reference_format: u32,
    cases: Vec<String>,
}

/// The reference format this loader understands.
const REFERENCE_FORMAT: u32 = 1;

/// Directory that holds the reference cases.
///
/// `PERUNIT_REFERENCE_DIR` overrides the default, which is
/// `validation/reference` in this repository.
///
/// The repository is located at run time: cargo tells every test, bench and
/// example it starts where the package being run lives, and the reference
/// directory is searched upwards from there. The location known at compile
/// time is only the fallback, because it goes stale when a checkout is moved
/// or copied together with its `target/`.
pub fn reference_dir() -> PathBuf {
    if let Some(dir) = std::env::var_os("PERUNIT_REFERENCE_DIR") {
        return PathBuf::from(dir);
    }
    let compiled_in = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../validation/reference");
    let Some(running_from) = std::env::var_os("CARGO_MANIFEST_DIR") else {
        return compiled_in;
    };
    Path::new(&running_from)
        .ancestors()
        .map(|dir| dir.join("validation/reference"))
        .find(|candidate| candidate.join("index.json").is_file())
        .unwrap_or(compiled_in)
}

fn read_json<T: for<'de> Deserialize<'de>>(path: &Path) -> T {
    let text = fs::read_to_string(path).unwrap_or_else(|err| {
        panic!(
            "cannot read reference file {}: {err}\n\
             regenerate it with `python validation/generate_reference.py`",
            path.display()
        )
    });
    serde_json::from_str(&text)
        .unwrap_or_else(|err| panic!("cannot parse reference file {}: {err}", path.display()))
}

/// Names of all reference cases, in the order of `index.json` (small to large,
/// transmission first).
pub fn case_names() -> Vec<String> {
    let index: IndexFile = read_json(&reference_dir().join("index.json"));
    assert_eq!(
        index.reference_format, REFERENCE_FORMAT,
        "unsupported reference format"
    );
    index.cases
}

/// Loads one reference case by name.
pub fn load_case(name: &str) -> ReferenceCase {
    let file: KernelFile = read_json(&reference_dir().join(name).join("kernel.json"));
    assert_eq!(
        file.reference_format, REFERENCE_FORMAT,
        "{name}: unsupported reference format"
    );
    assert_eq!(
        file.ybus.format, "csc",
        "{name}: Ybus must be stored column-wise"
    );
    let n = file.n_bus;

    let values: Vec<Complex64> = file
        .ybus
        .re
        .iter()
        .zip(&file.ybus.im)
        .map(|(&re, &im)| Complex64::new(re, im))
        .collect();
    let ybus = CscMatrix::try_new(n, n, file.ybus.indptr, file.ybus.indices, values)
        .unwrap_or_else(|err| panic!("{name}: invalid Ybus: {err}"));

    let mut bus_types = vec![BusType::Pq; n];
    let mut seen = vec![false; n];
    for (list, bus_type) in [
        (&file.reference, BusType::Ref),
        (&file.pv, BusType::Pv),
        (&file.pq, BusType::Pq),
    ] {
        for &bus in list {
            assert!(
                !seen[bus],
                "{name}: bus {bus} appears in more than one of ref/pv/pq"
            );
            seen[bus] = true;
            bus_types[bus] = bus_type;
        }
    }
    assert!(
        seen.iter().all(|&s| s),
        "{name}: some buses are in none of ref/pv/pq"
    );

    let problem = PfProblem {
        base_mva: file.base_mva,
        ybus,
        bus_types,
        s_sched: file.sbus.into_vec("sbus"),
        v_start: file.v0.into_vec("v0"),
        i_sched: Vec::new(),
    };
    problem
        .validate()
        .unwrap_or_else(|err| panic!("{name}: invalid reference problem: {err}"));
    let v_ref = file.v.into_vec("v");
    assert_eq!(
        v_ref.len(),
        n,
        "{name}: reference voltages have the wrong length"
    );

    ReferenceCase {
        name: name.to_owned(),
        problem,
        v_ref,
        iterations: file.iterations,
        bus_index: file.bus_index,
        bus_lookup: file.bus_lookup,
    }
}

/// Loads every reference case.
pub fn load_all() -> Vec<ReferenceCase> {
    case_names().iter().map(|name| load_case(name)).collect()
}

impl ReferenceCase {
    /// The problem with a flat start: reference and PV buses keep their
    /// setpoint magnitude, PQ buses start at 1.0 p.u., and every angle is that
    /// of the first reference bus.
    pub fn with_flat_start(&self) -> PfProblem {
        let mut problem = self.problem.clone();
        let reference = problem
            .bus_types
            .iter()
            .position(|&t| t == BusType::Ref)
            .expect("a validated problem has a reference bus");
        let angle = problem.v_start[reference].arg();
        for (v, &bus_type) in problem.v_start.iter_mut().zip(&problem.bus_types) {
            *v = match bus_type {
                BusType::Ref => *v,
                BusType::Pv => Complex64::from_polar(v.norm(), angle),
                BusType::Pq => Complex64::from_polar(1.0, angle),
            };
        }
        problem
    }
}

/// How far a set of bus voltages is from the reference.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct VoltageDeviation {
    /// Largest magnitude deviation, per-unit.
    pub vm_pu: f64,
    /// Bus (position in the numeric problem) with the largest magnitude deviation.
    pub vm_bus: usize,
    /// Largest angle deviation, degrees.
    pub va_degree: f64,
    /// Bus with the largest angle deviation.
    pub va_bus: usize,
}

impl VoltageDeviation {
    /// Compares `v` with `v_ref` bus by bus.
    ///
    /// # Panics
    ///
    /// Panics if the slices differ in length.
    pub fn between(v: &[Complex64], v_ref: &[Complex64]) -> Self {
        assert_eq!(v.len(), v_ref.len(), "voltage vectors differ in length");
        let mut dev = Self {
            vm_pu: 0.0,
            vm_bus: 0,
            va_degree: 0.0,
            va_bus: 0,
        };
        for (bus, (a, b)) in v.iter().zip(v_ref).enumerate() {
            let vm = (a.norm() - b.norm()).abs();
            // The angle of a / b is the angle difference, already wrapped to (-180, 180].
            let va = (a / b).arg().to_degrees().abs();
            // A NaN counts as the worst possible deviation and sticks.
            if vm.is_nan() || vm > dev.vm_pu {
                (dev.vm_pu, dev.vm_bus) = (vm, bus);
            }
            if va.is_nan() || va > dev.va_degree {
                (dev.va_degree, dev.va_bus) = (va, bus);
            }
        }
        dev
    }

    /// Whether both deviations are within the conformance thresholds.
    pub fn within_tolerance(&self) -> bool {
        self.vm_pu < VM_TOLERANCE_PU && self.va_degree < VA_TOLERANCE_DEGREE
    }

    /// Panics with a readable report if the deviation is out of tolerance.
    #[track_caller]
    pub fn assert_within_tolerance(&self, context: &str) {
        assert!(
            self.within_tolerance(),
            "{context}: does not agree with pandapower: \
             |dVm| = {:.3e} p.u. at bus {} (limit {VM_TOLERANCE_PU:.0e}), \
             |dVa| = {:.3e} deg at bus {} (limit {VA_TOLERANCE_DEGREE:.0e})",
            self.vm_pu,
            self.vm_bus,
            self.va_degree,
            self.va_bus,
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reference_cases_load_and_are_self_consistent() {
        let names = case_names();
        assert!(
            names.len() >= 7,
            "expected at least the seven M0 cases, found {names:?}"
        );
        for case in load_all() {
            let n = case.problem.n_bus();
            assert_eq!(case.bus_index.len(), case.bus_lookup.len(), "{}", case.name);

            // The reference voltages must satisfy the reference problem.
            let mut i = vec![Complex64::ZERO; n];
            case.problem.ybus.mul_vec_into(&case.v_ref, &mut i);
            let mut worst = 0.0f64;
            for bus in 0..n {
                let ds = case.v_ref[bus] * i[bus].conj() - case.problem.s_sched[bus];
                worst = worst.max(match case.problem.bus_types[bus] {
                    BusType::Ref => 0.0,
                    BusType::Pv => ds.re.abs(),
                    BusType::Pq => ds.re.abs().max(ds.im.abs()),
                });
            }
            assert!(
                worst < 1e-9,
                "{}: reference mismatch {worst:.2e} p.u.",
                case.name
            );
        }
    }

    #[test]
    fn deviation_measures_magnitude_and_wrapped_angle() {
        let reference = [
            Complex64::from_polar(1.0, 179.0f64.to_radians()),
            Complex64::ONE,
        ];
        let v = [
            Complex64::from_polar(1.002, -179.0f64.to_radians()),
            Complex64::ONE,
        ];
        let dev = VoltageDeviation::between(&v, &reference);
        assert!((dev.vm_pu - 0.002).abs() < 1e-12);
        assert!(
            (dev.va_degree - 2.0).abs() < 1e-9,
            "angle difference wraps: {}",
            dev.va_degree
        );
        assert_eq!((dev.vm_bus, dev.va_bus), (0, 0));
        assert!(!dev.within_tolerance());
        assert!(VoltageDeviation::between(&reference, &reference).within_tolerance());

        let nan = [Complex64::new(f64::NAN, 0.0), Complex64::ONE];
        assert!(!VoltageDeviation::between(&nan, &reference).within_tolerance());
    }

    #[test]
    fn flat_start_keeps_setpoints() {
        let case = load_case("case14");
        let flat = case.with_flat_start();
        for bus in 0..flat.n_bus() {
            let (before, after) = (case.problem.v_start[bus], flat.v_start[bus]);
            match flat.bus_types[bus] {
                BusType::Ref => assert_eq!(before, after),
                BusType::Pv => assert!((before.norm() - after.norm()).abs() < 1e-15),
                BusType::Pq => assert!((after.norm() - 1.0).abs() < 1e-15),
            }
        }
    }
}

/// One of pandapower's result tables, as the reference stores it.
#[derive(Clone, Debug)]
pub struct ReferenceTable {
    /// The name of the table: `res_bus`, `res_line`, ...
    pub name: String,
    /// The names of the columns.
    pub columns: Vec<String>,
    /// The row labels.
    pub index: Vec<i64>,
    /// The values, row by row; NaN where pandapower has none.
    pub data: Vec<Vec<f64>>,
}

impl ReferenceTable {
    /// The values of a column.
    ///
    /// # Panics
    ///
    /// Panics if the table has no column of that name.
    pub fn column(&self, name: &str) -> Vec<f64> {
        let position = self
            .columns
            .iter()
            .position(|column| column == name)
            .unwrap_or_else(|| panic!("{} has no column {name}", self.name));
        self.data.iter().map(|row| row[position]).collect()
    }
}

/// The result tables pandapower wrote for a reference case.
pub fn load_result_tables(name: &str) -> Vec<ReferenceTable> {
    let file: serde_json::Value = read_json(&reference_dir().join(name).join("results.json"));
    let tables = file["tables"]
        .as_object()
        .unwrap_or_else(|| panic!("{name}: results.json has no tables"));
    tables
        .iter()
        .map(|(table, content)| ReferenceTable {
            name: table.clone(),
            columns: content["columns"]
                .as_array()
                .expect("columns")
                .iter()
                .map(|c| c.as_str().expect("a column name").to_owned())
                .collect(),
            index: content["index"]
                .as_array()
                .expect("index")
                .iter()
                .map(|i| i.as_i64().expect("an integer row label"))
                .collect(),
            data: content["data"]
                .as_array()
                .expect("data")
                .iter()
                .map(|row| {
                    row.as_array()
                        .expect("a row")
                        .iter()
                        .map(|cell| cell.as_f64().unwrap_or(f64::NAN))
                        .collect()
                })
                .collect(),
        })
        .collect()
}

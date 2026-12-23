//! The result tables of unbalanced faults: phase quantities from the three
//! sequence networks.
//!
//! The currents at the fault take pandapower's names where pandapower has
//! the quantity (`ikss_ka`, `rk0_ohm`, ...). What flows in the branches does
//! not: for an unbalanced fault pandapower writes one current per end,
//! which is not that of any line once a transformer with a delta winding
//! lies between. Here every end has the currents of its three lines, three
//! times the zero-sequence current and the positive- and negative-sequence
//! currents, with the vector groups applied.
//!
//! Phases: a line-to-earth fault is in the first phase (`a`), a fault of
//! two lines in the second and the third (`b`, `c`) at the faulted bus.
//! Behind transformers the phases are those of the network there, turned by
//! the vector groups.

use std::collections::HashMap;

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{Complex64, FaultKind};

use crate::elements::Branch;
use crate::sequence::{SequenceNetworks, ZeroPath};
use crate::short_circuit::{Currents, FaultValues, Variant, thermal_m};
use crate::{ResultTable, earthing};

/// The values of an unbalanced fault that the result tables are written
/// from: what the solve layer found, copied by whoever calls both.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SequenceFaultValues {
    /// What the fault joins.
    pub kind: FaultKind,
    /// The positive- and the negative-sequence impedance at the fault, each
    /// with that of the fault itself, per unit.
    pub z: [Complex64; 2],
    /// The same of the zero sequence; `None` where zero-sequence current
    /// has no way back.
    pub z0: Option<Complex64>,
    /// The currents into the fault in the zero, the positive and the
    /// negative sequence, per unit.
    pub i: [Complex64; 3],
    /// `R/X` by method C, that of the three-phase fault.
    pub r_over_x_equivalent_frequency: f64,
}

/// An unbalanced fault at one row, with what is needed for the currents in
/// the branches.
#[derive(Debug, Clone, Copy)]
pub struct SequenceBranchFault<'a> {
    /// The row of the fault.
    pub row: usize,
    /// The currents at the fault.
    pub values: SequenceFaultValues,
    /// For the zero, the positive and the negative sequence the column of
    /// the impedance matrix for the row, one entry per row of the problem.
    pub transfer: [&'a [Complex64]; 3],
}

/// The tables of what flows during one unbalanced fault.
#[derive(Debug, Clone, PartialEq)]
pub struct SequenceBranchResults {
    /// `res_line_sc`.
    pub lines: ResultTable,
    /// `res_trafo_sc`.
    pub trafos: ResultTable,
    /// `res_trafo3w_sc`.
    pub trafo3ws: ResultTable,
    /// `res_earthing_sc`: the current in every row of `net.earthing`.
    pub earthings: ResultTable,
    /// `res_bus_v_sc`: the voltages at every bus during the fault.
    pub voltages: ResultTable,
}

/// Phase quantities from the zero, positive and negative sequence
/// components of the first phase.
fn phases([zero, positive, negative]: [Complex64; 3]) -> [Complex64; 3] {
    let a = Complex64::from_polar(1.0, 2.0 * std::f64::consts::FRAC_PI_3);
    let a2 = a.conj();
    [
        zero + positive + negative,
        zero + a2 * positive + a * negative,
        zero + a * positive + a2 * negative,
    ]
}

/// The initial short-circuit current of a fault from the currents of its
/// three lines: that of the faulted line, of two faulted lines the larger.
fn initial(kind: FaultKind, [a, b, c]: [f64; 3]) -> f64 {
    match kind {
        FaultKind::LineToEarth => a,
        FaultKind::LineToLine | FaultKind::LineToLineToEarth => b.max(c),
    }
}

fn bus_columns(kind: FaultKind, currents: &Currents) -> Vec<&'static str> {
    let mut columns = vec!["ikss_ka"];
    match kind {
        FaultKind::LineToLine => columns.push("skss_mw"),
        FaultKind::LineToEarth | FaultKind::LineToLineToEarth => {
            columns.extend(["rk0_ohm", "xk0_ohm"]);
        }
    }
    if currents.peak {
        columns.push("ip_ka");
    }
    if currents.thermal_s.is_some() {
        columns.push("ith_ka");
    }
    columns.extend([
        "rk_ohm",
        "xk_ohm",
        "ikss_a_ka",
        "ikss_b_ka",
        "ikss_c_ka",
        "ikss_e_ka",
    ]);
    if kind != FaultKind::LineToLine {
        columns.push("zero_path");
    }
    columns
}

/// The columns of the two ends `sides` of a branch: magnitudes, then
/// angles, of the three lines, of `3 I0` and of the positive and the
/// negative sequence.
fn end_columns(sides: [&str; 2]) -> Vec<&'static str> {
    const FROM_TO: [&str; 24] = [
        "ikss_a_from_ka",
        "ikss_b_from_ka",
        "ikss_c_from_ka",
        "ikss_e_from_ka",
        "ikss_1_from_ka",
        "ikss_2_from_ka",
        "ikss_a_from_degree",
        "ikss_b_from_degree",
        "ikss_c_from_degree",
        "ikss_e_from_degree",
        "ikss_1_from_degree",
        "ikss_2_from_degree",
        "ikss_a_to_ka",
        "ikss_b_to_ka",
        "ikss_c_to_ka",
        "ikss_e_to_ka",
        "ikss_1_to_ka",
        "ikss_2_to_ka",
        "ikss_a_to_degree",
        "ikss_b_to_degree",
        "ikss_c_to_degree",
        "ikss_e_to_degree",
        "ikss_1_to_degree",
        "ikss_2_to_degree",
    ];
    const HV_LV: [&str; 24] = [
        "ikss_a_hv_ka",
        "ikss_b_hv_ka",
        "ikss_c_hv_ka",
        "ikss_e_hv_ka",
        "ikss_1_hv_ka",
        "ikss_2_hv_ka",
        "ikss_a_hv_degree",
        "ikss_b_hv_degree",
        "ikss_c_hv_degree",
        "ikss_e_hv_degree",
        "ikss_1_hv_degree",
        "ikss_2_hv_degree",
        "ikss_a_lv_ka",
        "ikss_b_lv_ka",
        "ikss_c_lv_ka",
        "ikss_e_lv_ka",
        "ikss_1_lv_ka",
        "ikss_2_lv_ka",
        "ikss_a_lv_degree",
        "ikss_b_lv_degree",
        "ikss_c_lv_degree",
        "ikss_e_lv_degree",
        "ikss_1_lv_degree",
        "ikss_2_lv_degree",
    ];
    let mut columns = vec!["ikss_ka"];
    columns.extend(if sides == ["hv", "lv"] {
        HV_LV
    } else {
        FROM_TO
    });
    columns
}

/// The columns of the three sides of a three-winding transformer, as
/// [`end_columns`] has them for two.
fn trafo3w_columns() -> Vec<&'static str> {
    const MV: [&str; 12] = [
        "ikss_a_mv_ka",
        "ikss_b_mv_ka",
        "ikss_c_mv_ka",
        "ikss_e_mv_ka",
        "ikss_1_mv_ka",
        "ikss_2_mv_ka",
        "ikss_a_mv_degree",
        "ikss_b_mv_degree",
        "ikss_c_mv_degree",
        "ikss_e_mv_degree",
        "ikss_1_mv_degree",
        "ikss_2_mv_degree",
    ];
    let two = end_columns(["hv", "lv"]);
    let mut columns = two[..13].to_vec();
    columns.extend(MV);
    columns.extend(&two[13..]);
    columns
}

fn line_columns(currents: &Currents) -> Vec<&'static str> {
    let mut columns = end_columns(["from", "to"]);
    if currents.peak {
        columns.push("ip_ka");
    }
    if currents.thermal_s.is_some() {
        columns.push("ith_ka");
    }
    columns
}

const EARTHING_COLUMNS: [&str; 3] = ["ikss_e_ka", "ikss_e_degree", "vm_n_kv"];

const VOLTAGE_COLUMNS: [&str; 12] = [
    "vm_a_pu",
    "va_a_degree",
    "vm_b_pu",
    "va_b_degree",
    "vm_c_pu",
    "va_c_degree",
    "vm_0_pu",
    "va_0_degree",
    "vm_1_pu",
    "va_1_degree",
    "vm_2_pu",
    "va_2_degree",
];

impl SequenceBranchResults {
    /// The tables of a fault at a bus that has no voltage: every row NaN.
    pub fn without_fault(net: &Network, currents: &Currents) -> Self {
        Self {
            lines: ResultTable::with_columns(
                "res_line_sc",
                &net.lines.index,
                &line_columns(currents),
            ),
            trafos: ResultTable::with_columns(
                "res_trafo_sc",
                &net.trafos.index,
                &end_columns(["hv", "lv"]),
            ),
            trafo3ws: ResultTable::with_columns(
                "res_trafo3w_sc",
                &net.trafo3ws.index,
                &trafo3w_columns(),
            ),
            earthings: ResultTable::with_columns(
                "res_earthing_sc",
                &net.earthings.index,
                &EARTHING_COLUMNS,
            ),
            voltages: ResultTable::with_columns("res_bus_v_sc", &net.buses.index, &VOLTAGE_COLUMNS),
        }
    }
}

impl SequenceNetworks {
    /// The rows to fault for results at `buses`, each once, ascending:
    /// those this network serves
    /// ([`ShortCircuit::rows_of`](crate::short_circuit::ShortCircuit::rows_of)).
    pub fn rows_of(&self, buses: &[i64]) -> Vec<usize> {
        self.positive.rows_of(buses)
    }

    /// The networks that faults at `buses` need, if the network has power
    /// station units
    /// ([`ShortCircuit::variants_of`](crate::short_circuit::ShortCircuit::variants_of)).
    pub fn variants_of(&self, buses: &[i64]) -> Vec<Variant> {
        self.positive.variants_of(buses)
    }

    /// The factor of the peak current and, if asked for, the factor `m` of
    /// the thermal equivalent current: those of the three-phase fault at
    /// the row, which IEC 60909-0:2016 allows for unbalanced faults. As
    /// for the three-phase fault, `m` is found without the 1.15 of method
    /// B: a decision of the project (M2S report, difference 15), not a
    /// reading of the standard.
    fn factors(
        &self,
        net: &Network,
        row: usize,
        fault: &SequenceFaultValues,
        currents: &Currents,
    ) -> (f64, Option<f64>) {
        let three_phase = FaultValues {
            impedance: fault.z[0],
            from_voltage_source: Complex64::ZERO,
            from_current_sources: Complex64::ZERO,
            r_over_x_equivalent_frequency: fault.r_over_x_equivalent_frequency,
        };
        let factor = self
            .positive
            .peak_factor_at(row, &three_phase, currents.method);
        let m = currents.thermal_s.map(|duration| {
            let decaying = self
                .positive
                .thermal_factor_at(row, &three_phase, currents.method);
            thermal_m(decaying, net.f_hz, duration)
        });
        (factor, m)
    }

    /// `res_bus_sc` of unbalanced faults of one kind at `buses`.
    ///
    /// With pandapower's names: `ikss_ka`, the current of the faulted line
    /// (of two faulted lines the larger); `rk_ohm`, `xk_ohm`, the
    /// positive-sequence impedance at the fault; `rk0_ohm`, `xk0_ohm`, the
    /// zero-sequence one (infinite where zero-sequence current has no way
    /// back), or for a line-to-line fault `skss_mw`; `ip_ka` and `ith_ka`
    /// if asked for, with the factors of the three-phase fault.
    ///
    /// perunit's own: `ikss_a_ka`, `ikss_b_ka`, `ikss_c_ka`, the currents
    /// of the three lines into the fault; `ikss_e_ka`, the current into
    /// earth, three times the zero-sequence current; `zero_path`: 0 if
    /// zero-sequence current has no way back from the bus, 1 if no neutral
    /// is earthed and it returns through the admittances to earth of lines
    /// and impedance elements only (with lines the current of a
    /// line-to-earth fault is then the capacitive earth-fault current), 2
    /// if through an earthed neutral; not written for a line-to-line
    /// fault, which the zero sequence has no part in.
    ///
    /// A bus whose row `at_row` does not know, or that has none, holds NaN,
    /// and so does a bus whose faults need another network than this one.
    pub fn bus_results(
        &self,
        net: &Network,
        buses: &[i64],
        kind: FaultKind,
        at_row: &dyn Fn(usize) -> Option<SequenceFaultValues>,
        currents: &Currents,
    ) -> ResultTable {
        let columns = bus_columns(kind, currents);
        let mut table = ResultTable::with_columns("res_bus_sc", buses, &columns);
        let sn = net.sn_mva;
        let sqrt3 = 3.0_f64.sqrt();
        for (k, &bus) in buses.iter().enumerate() {
            let Some(row) = self.positive.provenance.row_of_bus(bus) else {
                continue;
            };
            if !self.positive.serves(row) {
                continue;
            }
            let Some(fault) = at_row(row) else { continue };
            let vn = self.positive.vn_kv[row];
            let base_ka = sn / (sqrt3 * vn);
            let base_z = vn * vn / sn;
            let lines = phases(fault.i).map(|i| i.norm() * base_ka);
            let ikss = initial(kind, lines);
            let (factor, m) = self.factors(net, row, &fault, currents);
            let mut values = vec![ikss];
            match kind {
                FaultKind::LineToLine => values.push(ikss * vn / sqrt3),
                FaultKind::LineToEarth | FaultKind::LineToLineToEarth => match fault.z0 {
                    Some(z0) => values.extend([z0.re * base_z, z0.im * base_z]),
                    None => values.extend([f64::INFINITY; 2]),
                },
            }
            if currents.peak {
                values.push(2.0_f64.sqrt() * factor * ikss);
            }
            if let Some(m) = m {
                values.push(ikss * (m + 1.0).sqrt());
            }
            let z = fault.z[0];
            values.extend([z.re * base_z, z.im * base_z]);
            values.extend(lines);
            values.push(3.0 * fault.i[0].norm() * base_ka);
            if kind != FaultKind::LineToLine {
                values.push(match self.zero_path[row] {
                    ZeroPath::Open => 0.0,
                    ZeroPath::Capacitive => 1.0,
                    ZeroPath::Earthed => 2.0,
                });
            }
            table.set(k, &values);
        }
        table
    }

    /// What flows in the lines, the transformers and the rows of
    /// `net.earthing` during one unbalanced fault.
    ///
    /// `res_line_sc`, `res_trafo_sc` and `res_trafo3w_sc` hold for each end
    /// (`from`, `to`; `hv`, `lv`; `hv`, `mv`, `lv`) the currents of the
    /// three lines `ikss_a_..`, `ikss_b_..`, `ikss_c_..`, three times the
    /// zero-sequence current `ikss_e_..` (what a residual connection of
    /// current transformers measures; at an earthed star winding the
    /// current in the neutral), and the positive- and negative-sequence
    /// currents `ikss_1_..`, `ikss_2_..`, all in kA; `ikss_ka` is the
    /// largest current of a line at any end, and for lines `ip_ka`,
    /// `ith_ka` are its peak and thermal equivalent. A side of a
    /// three-winding transformer at a bus out of service holds NaN. What
    /// circulates in a delta winding is not at its terminals and in no
    /// table.
    ///
    /// Every current has its angle beside it, `.._degree`. A current is
    /// counted into the branch at its end. The angles are against the
    /// equivalent voltage source at the fault: the voltage to earth of
    /// phase `a` there before the fault, as the network at the faulted bus
    /// has its phases; elsewhere the vector groups turn them.
    ///
    /// `res_earthing_sc` holds the current through each row of
    /// `net.earthing` into earth, `ikss_e_ka` and `ikss_e_degree`, and the
    /// voltage it raises across the impedance between neutral and earth,
    /// `vm_n_kv`. For the neutral of a winding of a three-winding
    /// transformer that is three times the zero-sequence current into that
    /// winding at its bus. A row that is not in effect holds NaN.
    ///
    /// `res_bus_v_sc` holds for every bus the voltages to earth of the
    /// three lines `vm_a_pu`, .. and their angles `va_a_degree`, .., the
    /// zero-sequence voltage `vm_0_pu` (the displacement of the neutral;
    /// an open delta of voltage transformers measures three times it) and
    /// the positive- and negative-sequence voltages, per unit of the
    /// nominal voltage to earth. Before the fault every bus has the voltage
    /// factor of the faulted bus, as the method has it, so the voltages
    /// are those of the method, not of an operating point. Where
    /// zero-sequence current has no way back the neutral floats, and the
    /// zero-sequence and line voltages are NaN. As for three-phase faults,
    /// voltages are written only if every transformer has its nominal
    /// ratio: its rated voltages are to each other as the nominal voltages
    /// of its buses.
    ///
    /// The currents are those the fault draws: loads and the charging
    /// currents before the fault are not in them. A branch that is not part
    /// of the network that was solved holds NaN.
    ///
    /// # Panics
    ///
    /// Panics if a column of `transfer` does not have one entry per row.
    pub fn branch_results(
        &self,
        net: &Network,
        fault: &SequenceBranchFault<'_>,
        currents: &Currents,
    ) -> SequenceBranchResults {
        let n = self.positive.problem.n_bus();
        for column in fault.transfer {
            assert_eq!(column.len(), n, "one entry per row");
        }
        if !self.positive.serves(fault.row) {
            return SequenceBranchResults::without_fault(net, currents);
        }
        let sn = net.sn_mva;
        let sqrt3 = 3.0_f64.sqrt();
        let small = |v: Complex64| if v.norm() < 1e-10 { Complex64::ZERO } else { v };
        // what the fault changes of the voltages: zero, positive, negative
        let v: [Vec<Complex64>; 3] = std::array::from_fn(|s| {
            fault.transfer[s]
                .iter()
                .map(|&z| small(-z * fault.values.i[s]))
                .collect()
        });
        let ka = |row: usize| sn / (sqrt3 * self.positive.vn_kv[row]);
        let through = |branch: &Branch, v: &[Complex64]| {
            let (f, t) = (branch.from, branch.to);
            [
                small(branch.y[0] * v[f] + branch.y[1] * v[t]),
                small(branch.y[2] * v[f] + branch.y[3] * v[t]),
            ]
        };
        let position = |branches: &[Branch]| -> HashMap<ElementRef, usize> {
            branches
                .iter()
                .enumerate()
                .map(|(k, branch)| (branch.element, k))
                .collect()
        };
        let positive = position(&self.positive.branches);
        // The twelve values of one end from its sequence currents in the
        // frame of the matrices: kA, then degrees, of the three lines, of
        // 3 I0 and of the two other sequences; and the largest of its lines.
        let degrees = |z: Complex64| z.arg().to_degrees();
        let turn_at =
            |row: usize| Complex64::from_polar(1.0, self.shift[row] - self.shift[fault.row]);
        let end = |row: usize, i0: Complex64, i1: Complex64, i2: Complex64| {
            let turn = turn_at(row);
            let (i1, i2) = (small(i1 * turn), small(i2 * turn.conj()));
            let base = ka(row);
            let [a, b, c] = phases([i0, i1, i2]).map(small);
            let all = [a, b, c, i0 * 3.0, i1, i2];
            let mut values = [0.0; 12];
            for (k, current) in all.into_iter().enumerate() {
                values[k] = current.norm() * base;
                values[6 + k] = degrees(current);
            }
            let largest = values[..3].iter().copied().fold(0.0, f64::max);
            (values, largest)
        };
        // Both ends of the branch at position `k` of the positive
        // sequence: the zero-sequence currents are those of its
        // zero-sequence two-port, or of what it joins to earth.
        let two_ends = |k: usize| {
            let branch = &self.positive.branches[k];
            let i1 = through(branch, &v[1]);
            let i2 = through(branch, &v[2]);
            let i0 = match self.zero_branch_of[k] {
                Some(z) => through(&self.zero_branches[z], &v[0]),
                None => {
                    let mut i0 = [Complex64::ZERO; 2];
                    for shunt in &self.earth {
                        if shunt.element == branch.element && branch.from != branch.to {
                            let side = usize::from(shunt.row == branch.to);
                            i0[side] += small(shunt.y * v[0][shunt.row]);
                        }
                    }
                    i0
                }
            };
            let mut values = vec![0.0];
            for (side, row) in [branch.from, branch.to].into_iter().enumerate() {
                let (six, largest) = end(row, i0[side], i1[side], i2[side]);
                values[0] = f64::max(values[0], largest);
                values.extend(six);
            }
            values
        };
        let (factor, m) = self.factors(net, fault.row, &fault.values, currents);

        let mut lines =
            ResultTable::with_columns("res_line_sc", &net.lines.index, &line_columns(currents));
        for i in 0..net.lines.len() {
            let element = ElementRef::new(Kind::Line, net.lines.index[i]);
            let Some(&k) = positive.get(&element) else {
                continue;
            };
            let mut values = two_ends(k);
            let largest = values[0];
            if currents.peak {
                values.push(2.0_f64.sqrt() * factor * largest);
            }
            if let Some(m) = m {
                values.push(largest * (m + 1.0).sqrt());
            }
            lines.set(i, &values);
        }

        let mut trafos = ResultTable::with_columns(
            "res_trafo_sc",
            &net.trafos.index,
            &end_columns(["hv", "lv"]),
        );
        for i in 0..net.trafos.len() {
            let element = ElementRef::new(Kind::Trafo, net.trafos.index[i]);
            let Some(&k) = positive.get(&element) else {
                continue;
            };
            trafos.set(i, &two_ends(k));
        }

        // A three-winding transformer: the high-voltage side is the from
        // end of its part, the others the to end of theirs. The zero
        // sequence leaves at the terminals of an earthed star only.
        let mut trafo3ws =
            ResultTable::with_columns("res_trafo3w_sc", &net.trafo3ws.index, &trafo3w_columns());
        for i in 0..net.trafo3ws.len() {
            let Some(parts) = self.positive.trafo3w_parts[i] else {
                continue;
            };
            let mut values = vec![0.0];
            for (side, part) in parts.iter().enumerate() {
                let Some(k) = *part else {
                    values.extend([f64::NAN; 12]);
                    continue;
                };
                let branch = &self.positive.branches[k];
                let at = usize::from(side != 0);
                let i0 = match self.zero_branch_of[k] {
                    Some(z) => through(&self.zero_branches[z], &v[0])[at],
                    None => Complex64::ZERO,
                };
                let (i1, i2) = (through(branch, &v[1])[at], through(branch, &v[2])[at]);
                let (twelve, largest) = end([branch.from, branch.to][at], i0, i1, i2);
                values[0] = f64::max(values[0], largest);
                values.extend(twelve);
            }
            trafo3ws.set(i, &values);
        }

        let mut earthings =
            ResultTable::with_columns("res_earthing_sc", &net.earthings.index, &EARTHING_COLUMNS);
        let zn: HashMap<ElementRef, f64> = earthing::earth_paths(net)
            .map(|paths| {
                paths
                    .iter()
                    .map(|path| (path.element, path.zn_ohm.norm()))
                    .collect()
            })
            .unwrap_or_default();
        let row_of: HashMap<i64, usize> = net
            .earthings
            .index
            .iter()
            .enumerate()
            .map(|(i, &label)| (label, i))
            .collect();
        for shunt in &self.earth {
            if shunt.element.kind != Kind::Earthing {
                continue;
            }
            let Some(&i) = row_of.get(&shunt.element.index) else {
                continue;
            };
            let into_earth = small(shunt.y * v[0][shunt.row]) * 3.0;
            let current = into_earth.norm() * ka(shunt.row);
            let zn = zn.get(&shunt.element).copied().unwrap_or(f64::NAN);
            earthings.set(i, &[current, degrees(into_earth), current * zn]);
        }
        // The neutral of a winding of a three-winding transformer carries
        // three times the zero-sequence current into the winding at its bus.
        for neutral in &self.neutrals {
            let Some(&i) = row_of.get(&neutral.element.index) else {
                continue;
            };
            let Some(z) = neutral.branch else {
                earthings.set(i, &[0.0; 3]);
                continue;
            };
            let branch = &self.zero_branches[z];
            let at = usize::from(neutral.bus_at_to);
            let into_earth = through(branch, &v[0])[at] * 3.0;
            let current = into_earth.norm() * ka([branch.from, branch.to][at]);
            let across = current * neutral.zn_ohm.norm();
            earthings.set(i, &[current, degrees(into_earth), across]);
        }

        // The voltages: the source voltage of the fault's row before the
        // fault in the positive sequence, and what the fault changes.
        let mut voltages =
            ResultTable::with_columns("res_bus_v_sc", &net.buses.index, &VOLTAGE_COLUMNS);
        let c = self.positive.problem.voltage_factor[fault.row];
        let nominal = self.positive.nominal_ratios();
        for (k, &bus) in net.buses.index.iter().enumerate() {
            let Some(row) = self.positive.provenance.row_of_bus(bus) else {
                continue;
            };
            if !nominal {
                continue;
            }
            let turn = turn_at(row);
            let v1 = small((c + v[1][row]) * turn);
            let v2 = small(v[2][row] * turn.conj());
            let polar = |z: Complex64| [z.norm(), degrees(z)];
            let mut values = [f64::NAN; 12];
            // a line-to-line fault displaces no neutral, wherever it floats
            let without_zero = fault.values.kind == FaultKind::LineToLine;
            if without_zero || self.zero_path[row] != ZeroPath::Open {
                let v0 = v[0][row];
                let lines = phases([v0, v1, v2]).map(small);
                for (p, line) in lines.into_iter().enumerate() {
                    values[2 * p..2 * p + 2].copy_from_slice(&polar(line));
                }
                values[6..8].copy_from_slice(&polar(v0));
            }
            values[8..10].copy_from_slice(&polar(v1));
            values[10..12].copy_from_slice(&polar(v2));
            voltages.set(k, &values);
        }

        SequenceBranchResults {
            lines,
            trafos,
            trafo3ws,
            earthings,
            voltages,
        }
    }
}

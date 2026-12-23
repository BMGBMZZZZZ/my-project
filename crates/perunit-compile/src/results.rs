//! From voltages back to tables: pandapower's `res_*` tables.
//!
//! Column names, units and sign conventions are pandapower's: powers of
//! loads and at buses count as consumption, powers of generators and
//! external grids as feed-in, branch powers flow into the branch.

use std::collections::HashMap;

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{BusType, Complex64};

use crate::{Branch, Compiled};

/// The result tables perunit writes, in pandapower's order: the name of the
/// table, the element table whose rows it has, and its columns.
pub const RESULT_TABLES: [(&str, &str, &[&str]); 16] = [
    ("res_bus", "bus", &["vm_pu", "va_degree", "p_mw", "q_mvar"]),
    (
        "res_line",
        "line",
        &[
            "p_from_mw",
            "q_from_mvar",
            "p_to_mw",
            "q_to_mvar",
            "pl_mw",
            "ql_mvar",
            "i_from_ka",
            "i_to_ka",
            "i_ka",
            "vm_from_pu",
            "va_from_degree",
            "vm_to_pu",
            "va_to_degree",
            "loading_percent",
        ],
    ),
    (
        "res_trafo",
        "trafo",
        &[
            "p_hv_mw",
            "q_hv_mvar",
            "p_lv_mw",
            "q_lv_mvar",
            "pl_mw",
            "ql_mvar",
            "i_hv_ka",
            "i_lv_ka",
            "vm_hv_pu",
            "va_hv_degree",
            "vm_lv_pu",
            "va_lv_degree",
            "loading_percent",
        ],
    ),
    ("res_ext_grid", "ext_grid", &["p_mw", "q_mvar"]),
    ("res_load", "load", &["p_mw", "q_mvar"]),
    ("res_sgen", "sgen", &["p_mw", "q_mvar"]),
    ("res_shunt", "shunt", &["p_mw", "q_mvar", "vm_pu"]),
    ("res_gen", "gen", &["p_mw", "q_mvar", "va_degree", "vm_pu"]),
    (
        "res_switch",
        "switch",
        &[
            "i_ka",
            "loading_percent",
            "p_from_mw",
            "q_from_mvar",
            "p_to_mw",
            "q_to_mvar",
        ],
    ),
    (
        "res_trafo3w",
        "trafo3w",
        &[
            "p_hv_mw",
            "q_hv_mvar",
            "p_mv_mw",
            "q_mv_mvar",
            "p_lv_mw",
            "q_lv_mvar",
            "pl_mw",
            "ql_mvar",
            "i_hv_ka",
            "i_mv_ka",
            "i_lv_ka",
            "vm_hv_pu",
            "va_hv_degree",
            "vm_mv_pu",
            "va_mv_degree",
            "vm_lv_pu",
            "va_lv_degree",
            "va_internal_degree",
            "vm_internal_pu",
            "loading_percent",
        ],
    ),
    (
        "res_impedance",
        "impedance",
        &[
            "p_from_mw",
            "q_from_mvar",
            "p_to_mw",
            "q_to_mvar",
            "pl_mw",
            "ql_mvar",
            "i_from_ka",
            "i_to_ka",
        ],
    ),
    ("res_ward", "ward", &["p_mw", "q_mvar", "vm_pu"]),
    ("res_storage", "storage", &["p_mw", "q_mvar"]),
    ("res_motor", "motor", &["p_mw", "q_mvar"]),
    (
        "res_dcline",
        "dcline",
        &[
            "p_from_mw",
            "q_from_mvar",
            "p_to_mw",
            "q_to_mvar",
            "pl_mw",
            "vm_from_pu",
            "va_from_degree",
            "vm_to_pu",
            "va_to_degree",
        ],
    ),
    (
        "res_xward",
        "xward",
        &[
            "p_mw",
            "q_mvar",
            "vm_pu",
            "va_internal_degree",
            "vm_internal_pu",
        ],
    ),
];

/// A result table: row labels and named columns of numbers.
///
/// Rows of elements that are not part of the problem hold what pandapower
/// writes there: no power and no current, the voltage of a bus where the bus
/// has one, NaN where it has none. Buses out of service hold NaN.
#[derive(Debug, Clone, PartialEq)]
pub struct ResultTable {
    /// The name of the table, as in pandapower: `res_bus`, `res_line`, ...
    pub name: &'static str,
    /// Row labels: those of the element table.
    pub index: Vec<i64>,
    columns: Vec<(&'static str, Vec<f64>)>,
}

impl ResultTable {
    pub(crate) fn new(name: &'static str, index: &[i64]) -> Self {
        let columns = RESULT_TABLES
            .iter()
            .find(|(table, _, _)| *table == name)
            .expect("a result table perunit writes")
            .2;
        Self {
            name,
            index: index.to_vec(),
            columns: columns
                .iter()
                .map(|&column| (column, vec![f64::NAN; index.len()]))
                .collect(),
        }
    }

    /// A table that is not one of the power flow's, with its columns.
    pub(crate) fn with_columns(
        name: &'static str,
        index: &[i64],
        columns: &[&'static str],
    ) -> Self {
        Self {
            name,
            index: index.to_vec(),
            columns: columns
                .iter()
                .map(|&column| (column, vec![f64::NAN; index.len()]))
                .collect(),
        }
    }

    pub(crate) fn set(&mut self, row: usize, values: &[f64]) {
        debug_assert_eq!(values.len(), self.columns.len());
        for ((_, column), &value) in self.columns.iter_mut().zip(values) {
            column[row] = value;
        }
    }

    /// Takes from `other` every row that holds nothing here: all of its
    /// values are NaN. This puts the tables of the networks of one
    /// short-circuit calculation together
    /// ([`ShortCircuit::variants_of`](crate::short_circuit::ShortCircuit::variants_of)):
    /// each of them writes the rows of the faults it is for.
    ///
    /// # Panics
    ///
    /// Panics if the two tables do not have the same rows and columns.
    pub fn fill_from(&mut self, other: &ResultTable) {
        assert_eq!(self.index, other.index, "the same rows");
        assert!(
            self.column_names().eq(other.column_names()),
            "the same columns"
        );
        for row in 0..self.index.len() {
            if self.columns.iter().all(|(_, values)| values[row].is_nan()) {
                for ((_, values), (_, others)) in self.columns.iter_mut().zip(&other.columns) {
                    values[row] = others[row];
                }
            }
        }
    }

    /// The values of a column, or `None` if the table has none of that name.
    pub fn column(&self, name: &str) -> Option<&[f64]> {
        self.columns
            .iter()
            .find(|(column, _)| *column == name)
            .map(|(_, values)| values.as_slice())
    }

    /// The names of the columns, in pandapower's order.
    pub fn column_names(&self) -> impl Iterator<Item = &'static str> + '_ {
        self.columns.iter().map(|(name, _)| *name)
    }

    /// Number of rows.
    pub fn len(&self) -> usize {
        self.index.len()
    }

    /// Whether the table has no rows.
    pub fn is_empty(&self) -> bool {
        self.index.is_empty()
    }
}

/// The result tables of a power flow.
#[derive(Debug, Clone, PartialEq)]
pub struct Results {
    /// `res_bus`: voltage and the net power consumed at every bus.
    pub buses: ResultTable,
    /// `res_line`: powers, currents and loading of every line.
    pub lines: ResultTable,
    /// `res_trafo`: powers, currents and loading of every transformer.
    pub trafos: ResultTable,
    /// `res_ext_grid`: what every external grid feeds in.
    pub ext_grids: ResultTable,
    /// `res_gen`: what every generator feeds in, and the voltage it holds.
    pub gens: ResultTable,
    /// `res_load`: what every load consumes.
    pub loads: ResultTable,
    /// `res_sgen`: what every static generator feeds in.
    pub sgens: ResultTable,
    /// `res_shunt`: what every shunt consumes at the voltage of its bus.
    pub shunts: ResultTable,
    /// `res_switch`: the current through every switch at a line or a transformer.
    pub switches: ResultTable,
    /// `res_trafo3w`: powers, currents and loading of every three-winding transformer.
    pub trafo3ws: ResultTable,
    /// `res_impedance`: powers and currents of every impedance.
    pub impedances: ResultTable,
    /// `res_ward`: what every ward consumes at the voltage of its bus.
    pub wards: ResultTable,
    /// `res_xward`: what every extended ward takes from its bus, and its voltage source.
    pub xwards: ResultTable,
    /// `res_storage`: what every storage takes.
    pub storages: ResultTable,
    /// `res_motor`: what every motor takes.
    pub motors: ResultTable,
    /// `res_dcline`: what every DC line takes at one end and delivers at the other.
    pub dclines: ResultTable,
}

impl Results {
    /// All tables, in pandapower's order.
    pub fn tables(&self) -> [&ResultTable; 16] {
        [
            &self.buses,
            &self.lines,
            &self.trafos,
            &self.ext_grids,
            &self.loads,
            &self.sgens,
            &self.shunts,
            &self.gens,
            &self.switches,
            &self.trafo3ws,
            &self.impedances,
            &self.wards,
            &self.xwards,
            &self.storages,
            &self.motors,
            &self.dclines,
        ]
    }
}

/// Writes the result tables for the voltages `v` of the compiled problem.
///
/// # Panics
///
/// Panics if `v` does not have one entry per row of the problem, or if `net`
/// is not the network the problem was compiled from.
pub fn results(net: &Network, compiled: &Compiled, v: &[Complex64]) -> Results {
    let n = compiled.problem.n_bus();
    assert_eq!(v.len(), n, "one voltage per row of the problem");
    let sn = net.sn_mva;
    let row_of = |bus: i64| compiled.provenance.row_of_bus(bus);
    let vn_of: HashMap<i64, f64> = net
        .buses
        .index
        .iter()
        .copied()
        .zip(net.buses.vn_kv.iter().copied())
        .collect();

    // What the bus elements feed into the network at every row, in MVA.
    let mut current = vec![Complex64::ZERO; n];
    compiled.problem.ybus.mul_vec_into(v, &mut current);
    let injected: Vec<Complex64> = (0..n)
        .map(|row| v[row] * current[row].conj() * sn)
        .collect();

    // What the elements of every bus take from it, by bus label: pandapower's
    // `res_bus` adds up the results of the elements at a bus, so that buses
    // joined by a switch each show their own.
    let mut taken: HashMap<i64, Complex64> = HashMap::new();
    // Loads, static generators and shunts: given, or given at 1 p.u.
    let mut loads = ResultTable::new("res_load", &net.loads.index);
    for i in 0..net.loads.len() {
        let t = &net.loads;
        match row_of(t.bus[i]).filter(|_| t.in_service[i]) {
            Some(row) => {
                // constant power, constant current, constant impedance
                let (vm, vm2) = (v[row].norm(), v[row].norm_sqr());
                let part = |rated: f64, i_percent: f64, z_percent: f64| {
                    let (c, z) = (i_percent / 100.0, z_percent / 100.0);
                    let rated = rated * t.scaling[i];
                    (rated * (1.0 - c - z + c * vm), rated * z * vm2)
                };
                let p = part(t.p_mw[i], t.const_i_p_percent[i], t.const_z_p_percent[i]);
                let q = part(t.q_mvar[i], t.const_i_q_percent[i], t.const_z_q_percent[i]);
                // the constant-impedance share is in the admittance matrix
                let s = Complex64::new(p.0 + p.1, q.0 + q.1);
                *taken.entry(t.bus[i]).or_default() += s;
                loads.set(i, &[s.re, s.im]);
            }
            None => loads.set(i, &[0.0, 0.0]),
        }
    }
    let mut sgens = ResultTable::new("res_sgen", &net.sgens.index);
    for i in 0..net.sgens.len() {
        let element = ElementRef::new(Kind::Sgen, net.sgens.index[i]);
        let q =
            crate::elements::sgen_q(net, i, compiled.enforce_q_limits, element).unwrap_or(f64::NAN);
        let s = Complex64::new(net.sgens.p_mw[i], q) * net.sgens.scaling[i];
        match row_of(net.sgens.bus[i]).filter(|_| net.sgens.in_service[i]) {
            Some(_) => {
                *taken.entry(net.sgens.bus[i]).or_default() -= s;
                sgens.set(i, &[s.re, s.im]);
            }
            None => sgens.set(i, &[0.0, 0.0]),
        }
    }
    let mut shunts = ResultTable::new("res_shunt", &net.shunts.index);
    for i in 0..net.shunts.len() {
        let at = row_of(net.shunts.bus[i]);
        let Some(row) = at.filter(|_| net.shunts.in_service[i]) else {
            // pandapower: the voltage of the bus for a shunt out of service,
            // zero for a shunt at a bus out of service.
            shunts.set(i, &[0.0, 0.0, at.map_or(0.0, |row| v[row].norm())]);
            continue;
        };
        let vn_bus = vn_of[&net.shunts.bus[i]];
        let vn = if net.shunts.vn_kv[i].is_finite() {
            net.shunts.vn_kv[i]
        } else {
            vn_bus
        };
        let own = crate::elements::shunt_parameters(
            net,
            i,
            ElementRef::new(Kind::Shunt, net.shunts.index[i]),
        )
        .expect("a shunt that was compiled");
        let s = Complex64::new(own.p_mw, own.q_mvar)
            * (own.step * (vn_bus / vn).powi(2) * v[row].norm_sqr());
        *taken.entry(net.shunts.bus[i]).or_default() += s;
        shunts.set(i, &[s.re, s.im, v[row].norm()]);
    }

    // Storages and motors: loads by another name.
    let mut storages = ResultTable::new("res_storage", &net.storages.index);
    for i in 0..net.storages.len() {
        let t = &net.storages;
        let s = Complex64::new(t.p_mw[i], t.q_mvar[i]) * t.scaling[i];
        match row_of(t.bus[i]).filter(|_| t.in_service[i]) {
            Some(_) => {
                *taken.entry(t.bus[i]).or_default() += s;
                storages.set(i, &[s.re, s.im]);
            }
            None => storages.set(i, &[0.0, 0.0]),
        }
    }
    let mut motors = ResultTable::new("res_motor", &net.motors.index);
    for i in 0..net.motors.len() {
        let t = &net.motors;
        let element = ElementRef::new(Kind::Motor, t.index[i]);
        match row_of(t.bus[i]).filter(|_| t.in_service[i]) {
            Some(_) => {
                let s = crate::elements::motor_power(net, i, element)
                    .expect("a motor that was compiled");
                *taken.entry(t.bus[i]).or_default() += s;
                motors.set(i, &[s.re, s.im]);
            }
            None => motors.set(i, &[0.0, 0.0]),
        }
    }

    // Wards and extended wards: a constant power and a constant impedance.
    // The table of the extended wards is written further down, with the
    // flow to their voltage sources.
    let ward_power = |ps: f64, qs: f64, pz: f64, qz: f64, row: usize| {
        (
            Complex64::new(ps, qs),
            Complex64::new(pz, qz) * v[row].norm_sqr(),
        )
    };
    let mut wards = ResultTable::new("res_ward", &net.wards.index);
    for i in 0..net.wards.len() {
        let t = &net.wards;
        let at = row_of(t.bus[i]);
        let Some(row) = at.filter(|_| t.in_service[i]) else {
            wards.set(i, &[0.0, 0.0, at.map_or(0.0, |row| v[row].norm())]);
            continue;
        };
        let (constant, to_earth) =
            ward_power(t.ps_mw[i], t.qs_mvar[i], t.pz_mw[i], t.qz_mvar[i], row);
        let s = constant + to_earth;
        *taken.entry(t.bus[i]).or_default() += s;
        wards.set(i, &[s.re, s.im, v[row].norm()]);
    }

    // External grids and generators: what they feed in together at a row is
    // what the network takes there plus what loads consume there. How that
    // is shared between several of them follows pandapower.
    let mut machines: Vec<Vec<Machine>> = vec![Vec::new(); n];
    for i in 0..net.ext_grids.len() {
        if let Some(row) = row_of(net.ext_grids.bus[i]).filter(|_| net.ext_grids.in_service[i]) {
            machines[row].push(Machine {
                table: Kind::ExtGrid,
                position: i,
                reference: true,
                p_set: 0.0,
                slack_weight: net.ext_grids.slack_weight[i],
                // pandapower gives an external grid no reactive range.
                q_range: (0.0, 0.0),
                s: Complex64::ZERO,
            });
        }
    }
    for i in 0..net.gens.len() {
        if let Some(row) = row_of(net.gens.bus[i]).filter(|_| net.gens.in_service[i]) {
            let limit = |value: f64, default: f64, margin: f64| {
                if value.is_finite() {
                    value + margin
                } else {
                    default
                }
            };
            machines[row].push(Machine {
                table: Kind::Gen,
                position: i,
                reference: net.gens.slack[i],
                p_set: net.gens.p_mw[i] * net.gens.scaling[i],
                slack_weight: net.gens.slack_weight[i],
                q_range: (
                    limit(net.gens.min_q_mvar[i], -Q_LIMIT_DEFAULT, -Q_LIMIT_MARGIN),
                    limit(net.gens.max_q_mvar[i], Q_LIMIT_DEFAULT, Q_LIMIT_MARGIN),
                ),
                s: Complex64::ZERO,
            });
        }
    }
    // The two ends of a DC line count as generators.
    for i in 0..net.dclines.len() {
        let t = &net.dclines;
        let element = ElementRef::new(Kind::Dcline, t.index[i]);
        let ends = [
            (t.from_bus[i], t.min_q_from_mvar[i], t.max_q_from_mvar[i]),
            (t.to_bus[i], t.min_q_to_mvar[i], t.max_q_to_mvar[i]),
        ];
        for (side, (bus, low, high)) in ends.into_iter().enumerate() {
            if let Some(row) = row_of(bus).filter(|_| t.in_service[i]) {
                let powers = crate::elements::dcline_powers(net, i, element)
                    .expect("a DC line that was compiled");
                let limit = |value: f64, default: f64, margin: f64| {
                    if value.is_finite() {
                        value + margin
                    } else {
                        default
                    }
                };
                machines[row].push(Machine {
                    table: Kind::Dcline,
                    position: 2 * i + side,
                    reference: false,
                    p_set: powers[side],
                    slack_weight: 0.0,
                    q_range: (
                        limit(low, -Q_LIMIT_DEFAULT, -Q_LIMIT_MARGIN),
                        limit(high, Q_LIMIT_DEFAULT, Q_LIMIT_MARGIN),
                    ),
                    s: Complex64::ZERO,
                });
            }
        }
    }
    let in_all: usize = machines.iter().map(Vec::len).sum();
    for (row, at_row) in machines.iter_mut().enumerate() {
        if at_row.is_empty() {
            continue;
        }
        // What the network takes at the row, less what is scheduled there
        // by everything that is not a machine. The schedule of the problem
        // holds the machines' active power too, so that is taken out again.
        let mut scheduled = compiled.problem.s_sched[row];
        if let Some(&per_volt) = compiled.problem.i_sched.get(row) {
            scheduled += per_volt * v[row].norm();
        }
        let held: f64 = at_row.iter().map(|machine| machine.p_set).sum();
        let fed_in = match compiled.rated_demand[row] {
            // pandapower shares out the demand at rated voltage, not what
            // the loads take at the voltage that was found: its machines'
            // results do not follow the voltage with its loads.
            Some((rated, to_earth)) => {
                injected[row] + (rated - to_earth.conj() * v[row].norm_sqr()) * sn
            }
            None => injected[row] - scheduled * sn + held,
        };
        let is_reference = compiled.problem.bus_types[row] == BusType::Ref;
        share(at_row, fed_in, is_reference, in_all == 1);
        if is_reference && compiled.enforce_q_limits {
            within_limits(at_row);
        }
    }
    let mut gens = ResultTable::new("res_gen", &net.gens.index);
    // pandapower writes zeros for a generator that does not take part.
    for i in 0..net.gens.len() {
        gens.set(i, &[0.0; 4]);
    }
    let mut ext_grids = ResultTable::new("res_ext_grid", &net.ext_grids.index);
    // ... and for an external grid, unless none takes part: then it leaves NaN.
    if machines.iter().flatten().any(|m| m.table == Kind::ExtGrid) {
        for i in 0..net.ext_grids.len() {
            ext_grids.set(i, &[0.0; 2]);
        }
    }
    // What a DC line takes from its from-bus and from its to-bus, in MVA.
    let mut dc_ends = vec![[None::<(Complex64, Complex64)>; 2]; net.dclines.len()];
    for (row, at_row) in machines.iter().enumerate() {
        for machine in at_row {
            let bus = match machine.table {
                Kind::ExtGrid => net.ext_grids.bus[machine.position],
                Kind::Dcline if machine.position % 2 == 0 => {
                    net.dclines.from_bus[machine.position / 2]
                }
                Kind::Dcline => net.dclines.to_bus[machine.position / 2],
                _ => net.gens.bus[machine.position],
            };
            // pandapower's res_bus leaves the ends of DC lines out
            if machine.table != Kind::Dcline {
                *taken.entry(bus).or_default() -= machine.s;
            }
            if machine.table == Kind::Dcline {
                dc_ends[machine.position / 2][machine.position % 2] = Some((-machine.s, v[row]));
            } else if machine.table == Kind::ExtGrid {
                ext_grids.set(machine.position, &[machine.s.re, machine.s.im]);
            } else {
                gens.set(
                    machine.position,
                    &[
                        machine.s.re,
                        machine.s.im,
                        v[row].arg().to_degrees(),
                        v[row].norm(),
                    ],
                );
            }
        }
    }

    let mut dclines = ResultTable::new("res_dcline", &net.dclines.index);
    for (i, ends) in dc_ends.iter().enumerate() {
        let power = |end: Option<(Complex64, Complex64)>| end.map_or(Complex64::ZERO, |end| end.0);
        let (from, to) = (power(ends[0]), power(ends[1]));
        let mut row = vec![from.re, from.im, to.re, to.im, from.re + to.re];
        for end in ends {
            row.extend(match end {
                Some((_, voltage)) => [voltage.norm(), voltage.arg().to_degrees()],
                // an end that takes no part: zeros, as pandapower writes them
                None => [0.0; 2],
            });
        }
        dclines.set(i, &row);
    }

    // Branches. One that is not part of the problem carries nothing; what
    // pandapower writes for its currents and voltages depends on whether the
    // bus at that end has a voltage.
    let voltage_at = |row: Option<usize>| row.map(|row| v[row]);
    let idle = |voltage: Option<Complex64>| if voltage.is_some() { 0.0 } else { f64::NAN };
    let polar = |voltage: Option<Complex64>| match voltage {
        Some(voltage) => [voltage.norm(), voltage.arg().to_degrees()],
        None => [f64::NAN; 2],
    };
    let branch_of: HashMap<ElementRef, &Branch> = compiled
        .branches
        .iter()
        .map(|branch| (branch.element, branch))
        .collect();
    let flow = |branch: &Branch| {
        let (vf, vt) = (v[branch.from], v[branch.to]);
        let (i_from, i_to) = (
            branch.y[0] * vf + branch.y[1] * vt,
            branch.y[2] * vf + branch.y[3] * vt,
        );
        (
            vf,
            vt,
            i_from,
            i_to,
            vf * i_from.conj() * sn,
            vt * i_to.conj() * sn,
        )
    };
    let sqrt3 = 3.0_f64.sqrt();
    let mut lines = ResultTable::new("res_line", &net.lines.index);
    for (i, &index) in net.lines.index.iter().enumerate() {
        let Some(branch) = branch_of.get(&ElementRef::new(Kind::Line, index)) else {
            let ends = compiled.line_ends[i].rows;
            let (from, to) = (voltage_at(ends[0]), voltage_at(ends[1]));
            let i_ka = idle(from) + idle(to);
            let rating = net.lines.max_i_ka[i] * net.lines.df[i] * net.lines.parallel[i] as f64;
            let mut row = vec![0.0; 6];
            row.extend([idle(from), idle(to), i_ka]);
            row.extend(polar(from));
            row.extend(polar(to));
            row.push(i_ka / rating * 100.0);
            lines.set(i, &row);
            continue;
        };
        let (vf, vt, i_from, i_to, s_from, s_to) = flow(branch);
        let i_from_ka = i_from.norm() * sn / (sqrt3 * vn_of[&net.lines.from_bus[i]]);
        let i_to_ka = i_to.norm() * sn / (sqrt3 * vn_of[&net.lines.to_bus[i]]);
        let i_ka = i_from_ka.max(i_to_ka);
        let rating = net.lines.max_i_ka[i] * net.lines.df[i] * net.lines.parallel[i] as f64;
        lines.set(
            i,
            &[
                s_from.re,
                s_from.im,
                s_to.re,
                s_to.im,
                s_from.re + s_to.re,
                s_from.im + s_to.im,
                i_from_ka,
                i_to_ka,
                i_ka,
                vf.norm(),
                vf.arg().to_degrees(),
                vt.norm(),
                vt.arg().to_degrees(),
                i_ka / rating * 100.0,
            ],
        );
    }
    let mut trafos = ResultTable::new("res_trafo", &net.trafos.index);
    for (i, &index) in net.trafos.index.iter().enumerate() {
        let Some(branch) = branch_of.get(&ElementRef::new(Kind::Trafo, index)) else {
            let ends = compiled.trafo_ends[i].rows;
            let (hv, lv) = (voltage_at(ends[0]), voltage_at(ends[1]));
            let mut row = vec![0.0; 6];
            row.extend([idle(hv), idle(lv)]);
            row.extend(polar(hv));
            row.extend(polar(lv));
            row.push(idle(hv) + idle(lv));
            trafos.set(i, &row);
            continue;
        };
        let (vf, vt, i_from, i_to, s_from, s_to) = flow(branch);
        let i_hv_ka = i_from.norm() * sn / (sqrt3 * vn_of[&net.trafos.hv_bus[i]]);
        let i_lv_ka = i_to.norm() * sn / (sqrt3 * vn_of[&net.trafos.lv_bus[i]]);
        // Loading by current: against the rated current of either winding.
        let rating = net.trafos.sn_mva[i] * net.trafos.df[i] * net.trafos.parallel[i] as f64;
        let loading = (i_hv_ka * net.trafos.vn_hv_kv[i]).max(i_lv_ka * net.trafos.vn_lv_kv[i])
            * sqrt3
            / rating
            * 100.0;
        trafos.set(
            i,
            &[
                s_from.re,
                s_from.im,
                s_to.re,
                s_to.im,
                s_from.re + s_to.re,
                s_from.im + s_to.im,
                i_hv_ka,
                i_lv_ka,
                vf.norm(),
                vf.arg().to_degrees(),
                vt.norm(),
                vt.arg().to_degrees(),
                loading,
            ],
        );
    }
    // Impedances.
    let mut impedances = ResultTable::new("res_impedance", &net.impedances.index);
    for (i, &index) in net.impedances.index.iter().enumerate() {
        let Some(branch) = branch_of.get(&ElementRef::new(Kind::Impedance, index)) else {
            let ends = compiled.impedance_ends[i].rows;
            let (from, to) = (voltage_at(ends[0]), voltage_at(ends[1]));
            impedances.set(i, &[0.0, 0.0, 0.0, 0.0, 0.0, 0.0, idle(from), idle(to)]);
            continue;
        };
        let (_, _, i_from, i_to, s_from, s_to) = flow(branch);
        impedances.set(
            i,
            &[
                s_from.re,
                s_from.im,
                s_to.re,
                s_to.im,
                s_from.re + s_to.re,
                s_from.im + s_to.im,
                i_from.norm() * sn / (sqrt3 * vn_of[&net.impedances.from_bus[i]]),
                i_to.norm() * sn / (sqrt3 * vn_of[&net.impedances.to_bus[i]]),
            ],
        );
    }

    // Three-winding transformers: three branches that meet at a star point.
    let mut trafo3ws = ResultTable::new("res_trafo3w", &net.trafo3ws.index);
    for i in 0..net.trafo3ws.len() {
        let t = &net.trafo3ws;
        let Some((parts, star)) = compiled.trafo3w_parts[i] else {
            let sides = [t.hv_bus[i], t.mv_bus[i], t.lv_bus[i]].map(|bus| voltage_at(row_of(bus)));
            let mut row = vec![0.0; 8];
            row.extend(sides.map(idle));
            for side in sides {
                row.extend(polar(side));
            }
            row.extend([f64::NAN, f64::NAN]);
            row.push(sides.map(idle).iter().sum::<f64>());
            trafo3ws.set(i, &row);
            continue;
        };
        // At the terminals: the from-side of the first branch, the to-side
        // of the others. A side at a bus out of service carries nothing.
        let nothing = Complex64::new(f64::NAN, f64::NAN);
        let mut s = [Complex64::ZERO; 3];
        let (mut current, mut voltage) = ([nothing; 3], [nothing; 3]);
        for k in 0..3 {
            if let Some(part) = parts[k] {
                let (vf, vt, i_from, i_to, s_from, s_to) = flow(&compiled.branches[part]);
                (s[k], current[k], voltage[k]) = if k == 0 {
                    (s_from, i_from, vf)
                } else {
                    (s_to, i_to, vt)
                };
            }
        }
        let buses = [t.hv_bus[i], t.mv_bus[i], t.lv_bus[i]];
        let rated_kv = [t.vn_hv_kv[i], t.vn_mv_kv[i], t.vn_lv_kv[i]];
        let rated_mva = [t.sn_hv_mva[i], t.sn_mv_mva[i], t.sn_lv_mva[i]];
        let ka = [0, 1, 2].map(|k| current[k].norm() * sn / (sqrt3 * vn_of[&buses[k]]));
        let loading = [0, 1, 2]
            .map(|k| ka[k] * rated_kv[k] * sqrt3 / rated_mva[k] * 100.0)
            .into_iter()
            // NaN if a side has no current, as in pandapower
            .fold(0.0, |highest: f64, one| {
                if one.is_nan() || highest.is_nan() {
                    f64::NAN
                } else {
                    highest.max(one)
                }
            });
        let total = s[0] + s[1] + s[2];
        let mut row = vec![
            s[0].re, s[0].im, s[1].re, s[1].im, s[2].re, s[2].im, total.re, total.im,
        ];
        row.extend(ka);
        for side in voltage {
            row.extend([side.norm(), side.arg().to_degrees()]);
        }
        row.extend([v[star].arg().to_degrees(), v[star].norm(), loading]);
        trafo3ws.set(i, &row);
    }

    // Extended wards: the ward at the bus and the flow to the voltage source.
    let mut xwards = ResultTable::new("res_xward", &net.xwards.index);
    for i in 0..net.xwards.len() {
        let t = &net.xwards;
        let at = row_of(t.bus[i]);
        let (Some(row), Some(source)) = (at, compiled.xward_sources[i]) else {
            xwards.set(
                i,
                &[
                    0.0,
                    0.0,
                    at.map_or(0.0, |row| v[row].norm()),
                    f64::NAN,
                    f64::NAN,
                ],
            );
            continue;
        };
        let (constant, to_earth) =
            ward_power(t.ps_mw[i], t.qs_mvar[i], t.pz_mw[i], t.qz_mvar[i], row);
        let branch = branch_of[&ElementRef::new(Kind::Xward, t.index[i])];
        let s = constant + to_earth + flow(branch).4;
        *taken.entry(t.bus[i]).or_default() += s;
        xwards.set(
            i,
            &[
                s.re,
                s.im,
                v[row].norm(),
                v[source].arg().to_degrees(),
                v[source].norm(),
            ],
        );
    }

    let mut buses = ResultTable::new("res_bus", &net.buses.index);
    for (i, &bus) in net.buses.index.iter().enumerate() {
        if !net.buses.in_service[i] {
            continue; // NaN
        }
        let demand = taken.get(&bus).copied().unwrap_or_default();
        // A bus that is not supplied has no voltage, and its elements no power.
        let voltage = row_of(bus).map(|row| v[row]);
        buses.set(
            i,
            &[
                voltage.map_or(f64::NAN, Complex64::norm),
                voltage.map_or(f64::NAN, |voltage| voltage.arg().to_degrees()),
                demand.re,
                demand.im,
            ],
        );
    }

    // Switches: the current of the line, or of the transformer's winding,
    // behind a closed switch, against the switch's rating; 0 for an open one.
    // The power columns are for switches with an impedance.
    let mut switches = ResultTable::new("res_switch", &net.switches.index);
    let position_in = |index: &[i64], label: i64| index.iter().position(|&other| other == label);
    for i in 0..net.switches.len() {
        let sw = &net.switches;
        let current = match sw.et[i].as_deref() {
            Some("l") => position_in(&net.lines.index, sw.element[i])
                .map(|k| lines.column("i_ka").expect("a column of res_line")[k]),
            Some("t") => position_in(&net.trafos.index, sw.element[i]).map(|k| {
                let side = if net.trafos.hv_bus[k] == sw.bus[i] {
                    "i_hv_ka"
                } else {
                    "i_lv_ka"
                };
                trafos.column(side).expect("a column of res_trafo")[k]
            }),
            _ => None,
        };
        // A closed switch with an impedance is a branch with flows of its own.
        if let Some(branch) = branch_of.get(&ElementRef::new(Kind::Switch, sw.index[i])) {
            let (_, _, i_from, i_to, s_from, s_to) = flow(branch);
            let ka = |current: Complex64, bus: i64| current.norm() * sn / (sqrt3 * vn_of[&bus]);
            let current = ka(i_from, sw.bus[i]).max(ka(i_to, sw.element[i]));
            switches.set(
                i,
                &[
                    current,
                    current / sw.in_ka[i] * 100.0,
                    s_from.re,
                    s_from.im,
                    s_to.re,
                    s_to.im,
                ],
            );
            continue;
        }
        // Nothing flows through an open switch, whatever is behind it; a
        // closed switch that joins two buses has no current of its own.
        let current = if sw.closed[i] { current } else { Some(0.0) };
        if let Some(current) = current {
            switches.set(
                i,
                &[
                    current,
                    current / sw.in_ka[i] * 100.0,
                    f64::NAN,
                    f64::NAN,
                    f64::NAN,
                    f64::NAN,
                ],
            );
        } else if without_voltage(compiled, sw, i) {
            // pandapower: no current, and powers of zero
            switches.set(i, &[f64::NAN, f64::NAN, 0.0, 0.0, 0.0, 0.0]);
        }
    }
    Results {
        storages,
        motors,
        dclines,
        trafo3ws,
        impedances,
        wards,
        xwards,
        switches,
        buses,
        lines,
        trafos,
        ext_grids,
        gens,
        loads,
        sgens,
        shunts,
    }
}

/// At a reference bus with reactive limits enforced: generators that do not
/// balance the network are held within their limits, and the external grids
/// and slack generators there take what they cannot.
fn within_limits(machines: &mut [Machine]) {
    let mut rest = 0.0;
    for machine in machines.iter_mut().filter(|m| !m.reference) {
        let (low, high) = machine.q_range;
        let held = machine.s.im.clamp(low, high);
        rest += machine.s.im - held;
        machine.s.im = held;
    }
    let balancing = machines.iter().filter(|m| m.reference).count() as f64;
    for machine in machines.iter_mut().filter(|m| m.reference) {
        machine.s.im += rest / balancing;
    }
}

/// The reactive limits pandapower gives a generator without limits, in Mvar.
const Q_LIMIT_DEFAULT: f64 = 1e9;
/// What pandapower widens given reactive limits by, in Mvar.
const Q_LIMIT_MARGIN: f64 = 1e-10;

/// An external grid or a generator that takes part, and what it feeds in.
#[derive(Debug, Clone)]
struct Machine {
    table: Kind,
    /// Position in its table.
    position: usize,
    /// Whether it balances the active power: an external grid or a slack generator.
    reference: bool,
    /// Scheduled active power in MW; 0 for an external grid.
    p_set: f64,
    slack_weight: f64,
    /// Lower and upper reactive limit in Mvar.
    q_range: (f64, f64),
    /// The result, in MVA.
    s: Complex64,
}

/// Shares what the machines of one row feed in together between them, the way
/// pandapower does.
///
/// Active power: a generator holds its schedule; at a reference bus the
/// external grids and slack generators take the rest, by their slack weights
/// if these add up to something, equally otherwise. Reactive power: in
/// proportion to the reactive ranges, equally where all ranges are the same.
/// A generator without limits has a range of 2e9 Mvar, so one with limits
/// next to one without takes next to nothing: that is pandapower's result too.
fn share(machines: &mut [Machine], fed_in: Complex64, is_reference: bool, alone_in_network: bool) {
    let count = machines.len() as f64;

    for machine in machines.iter_mut() {
        machine.s.re = machine.p_set;
    }
    if is_reference {
        if machines.len() == 1 {
            machines[0].s.re = fed_in.re;
        } else {
            let scheduled: f64 = machines
                .iter()
                .filter(|m| !m.reference)
                .map(|m| m.p_set)
                .sum();
            let rest = fed_in.re - scheduled;
            let balancing = machines.iter().filter(|m| m.reference);
            let (weights, held, n_balancing) = balancing.fold((0.0, 0.0, 0.0), |sum, m| {
                (sum.0 + m.slack_weight, sum.1 + m.p_set, sum.2 + 1.0)
            });
            for machine in machines.iter_mut().filter(|m| m.reference) {
                machine.s.re = if weights > 0.0 {
                    machine.p_set + (rest - held) * machine.slack_weight / weights
                } else {
                    rest / n_balancing
                };
            }
        }
    }

    let (lowest, highest) = machines.iter().fold((0.0, 0.0), |sum, m| {
        (sum.0 + m.q_range.0, sum.1 + m.q_range.1)
    });
    let same_range = machines.iter().all(|m| m.q_range == machines[0].q_range);
    for machine in machines.iter_mut() {
        machine.s.im = if alone_in_network {
            fed_in.im
        } else if same_range || lowest == highest {
            fed_in.im / count
        } else {
            // low + (fed_in - lowest) * part, ordered so that limits of 1e9
            // cancel before the result is added to them.
            let (low, high) = machine.q_range;
            let part = (high - low) / (highest - lowest);
            (low - lowest * part) + fed_in.im * part
        };
    }
}

/// Whether a switch is a closed one with an impedance between two buses
/// that are in service and have no voltage: a branch that was left out
/// because nothing supplies it.
pub(crate) fn without_voltage(
    compiled: &Compiled,
    switches: &perunit_model::Switch,
    i: usize,
) -> bool {
    switches.et[i].as_deref() == Some("b")
        && switches.closed[i]
        && switches.z_ohm[i] > 0.0
        && compiled.unsupplied.contains(&switches.bus[i])
        && compiled.unsupplied.contains(&switches.element[i])
}

#[cfg(test)]
mod tests {
    use super::ResultTable;

    #[test]
    fn fill_from_takes_the_rows_that_hold_nothing_here() {
        let columns = ["ikss_ka", "skss_mw"];
        let mut here = ResultTable::with_columns("res_bus_sc", &[4, 7, 9, 12], &columns);
        let mut other = here.clone();
        here.set(0, &[1.0, 2.0]);
        here.set(1, &[f64::NAN, 3.0]);
        other.set(0, &[10.0, 20.0]);
        other.set(1, &[30.0, 40.0]);
        other.set(2, &[50.0, 60.0]);
        here.fill_from(&other);
        let (ikss, skss) = (
            here.column("ikss_ka").unwrap(),
            here.column("skss_mw").unwrap(),
        );
        // a row that holds values in both tables stays as it is here
        assert_eq!((ikss[0], skss[0]), (1.0, 2.0));
        // so does a row that holds one value here: it is not empty
        assert!(ikss[1].is_nan() && skss[1] == 3.0);
        // a row that holds nothing here is taken
        assert_eq!((ikss[2], skss[2]), (50.0, 60.0));
        // and a row that holds nothing in either stays empty
        assert!(ikss[3].is_nan() && skss[3].is_nan());
    }

    #[test]
    #[should_panic(expected = "the same rows")]
    fn fill_from_wants_the_same_rows() {
        let mut here = ResultTable::with_columns("res_bus_sc", &[4, 7], &["ikss_ka"]);
        let other = ResultTable::with_columns("res_bus_sc", &[4, 8], &["ikss_ka"]);
        here.fill_from(&other);
    }
}

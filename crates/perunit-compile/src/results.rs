//! From voltages back to tables: pandapower's `res_*` tables.
//!
//! Column names, units and sign conventions are pandapower's: powers of
//! loads and at buses count as consumption, powers of generators and
//! external grids as feed-in, branch powers flow into the branch.

use std::collections::HashMap;

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{BusType, Complex64};

use crate::{Branch, Compiled};

/// A result table: row labels and named columns of numbers. Rows of elements
/// that are not part of the problem hold NaN.
#[derive(Debug, Clone, PartialEq)]
pub struct ResultTable {
    /// The name of the table, as in pandapower: `res_bus`, `res_line`, ...
    pub name: &'static str,
    /// Row labels: those of the element table.
    pub index: Vec<i64>,
    columns: Vec<(&'static str, Vec<f64>)>,
}

impl ResultTable {
    fn new(name: &'static str, index: &[i64], columns: &[&'static str]) -> Self {
        Self {
            name,
            index: index.to_vec(),
            columns: columns
                .iter()
                .map(|&column| (column, vec![f64::NAN; index.len()]))
                .collect(),
        }
    }

    fn set(&mut self, row: usize, values: &[f64]) {
        debug_assert_eq!(values.len(), self.columns.len());
        for ((_, column), &value) in self.columns.iter_mut().zip(values) {
            column[row] = value;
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
}

impl Results {
    /// All tables, in pandapower's order.
    pub fn tables(&self) -> [&ResultTable; 8] {
        [
            &self.buses,
            &self.lines,
            &self.trafos,
            &self.ext_grids,
            &self.loads,
            &self.sgens,
            &self.shunts,
            &self.gens,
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

    // Loads, static generators and shunts: given, or given at 1 p.u.
    let mut consumed = vec![Complex64::ZERO; n]; // loads less static generators
    let mut to_earth = vec![Complex64::ZERO; n]; // shunts at the voltage of the bus
    let mut loads = ResultTable::new("res_load", &net.loads.index, &["p_mw", "q_mvar"]);
    for i in 0..net.loads.len() {
        let s = Complex64::new(net.loads.p_mw[i], net.loads.q_mvar[i]) * net.loads.scaling[i];
        match row_of(net.loads.bus[i]).filter(|_| net.loads.in_service[i]) {
            Some(row) => {
                consumed[row] += s;
                loads.set(i, &[s.re, s.im]);
            }
            None => loads.set(i, &[0.0, 0.0]),
        }
    }
    let mut sgens = ResultTable::new("res_sgen", &net.sgens.index, &["p_mw", "q_mvar"]);
    for i in 0..net.sgens.len() {
        let s = Complex64::new(net.sgens.p_mw[i], net.sgens.q_mvar[i]) * net.sgens.scaling[i];
        match row_of(net.sgens.bus[i]).filter(|_| net.sgens.in_service[i]) {
            Some(row) => {
                consumed[row] -= s;
                sgens.set(i, &[s.re, s.im]);
            }
            None => sgens.set(i, &[0.0, 0.0]),
        }
    }
    let mut shunts = ResultTable::new("res_shunt", &net.shunts.index, &["p_mw", "q_mvar", "vm_pu"]);
    for i in 0..net.shunts.len() {
        let Some(row) = row_of(net.shunts.bus[i]).filter(|_| net.shunts.in_service[i]) else {
            continue;
        };
        let vn_bus = vn_of[&net.shunts.bus[i]];
        let vn = if net.shunts.vn_kv[i].is_finite() {
            net.shunts.vn_kv[i]
        } else {
            vn_bus
        };
        let s = Complex64::new(net.shunts.p_mw[i], net.shunts.q_mvar[i])
            * (net.shunts.step[i] as f64 * (vn_bus / vn).powi(2) * v[row].norm_sqr());
        to_earth[row] += s;
        shunts.set(i, &[s.re, s.im, v[row].norm()]);
    }

    // Generators hold their active power; external grids and the reactive
    // power of generators are what is left over at their bus. Several of a
    // kind at one bus share equally.
    let mut gen_p = vec![0.0; n];
    let (mut gens_at, mut grids_at) = (vec![0usize; n], vec![0usize; n]);
    for i in 0..net.gens.len() {
        if let Some(row) = row_of(net.gens.bus[i]).filter(|_| net.gens.in_service[i]) {
            gen_p[row] += net.gens.p_mw[i] * net.gens.scaling[i];
            gens_at[row] += 1;
        }
    }
    for i in 0..net.ext_grids.len() {
        if let Some(row) = row_of(net.ext_grids.bus[i]).filter(|_| net.ext_grids.in_service[i]) {
            grids_at[row] += 1;
        }
    }
    let mut gens = ResultTable::new(
        "res_gen",
        &net.gens.index,
        &["p_mw", "q_mvar", "va_degree", "vm_pu"],
    );
    for i in 0..net.gens.len() {
        let Some(row) = row_of(net.gens.bus[i]).filter(|_| net.gens.in_service[i]) else {
            continue;
        };
        let left_over = injected[row] + consumed[row];
        // At a reference bus the external grid takes what is left over.
        let q = if compiled.problem.bus_types[row] == BusType::Ref && grids_at[row] > 0 {
            0.0
        } else {
            left_over.im / gens_at[row] as f64
        };
        gens.set(
            i,
            &[
                net.gens.p_mw[i] * net.gens.scaling[i],
                q,
                v[row].arg().to_degrees(),
                v[row].norm(),
            ],
        );
    }
    let mut ext_grids = ResultTable::new("res_ext_grid", &net.ext_grids.index, &["p_mw", "q_mvar"]);
    for i in 0..net.ext_grids.len() {
        let Some(row) = row_of(net.ext_grids.bus[i]).filter(|_| net.ext_grids.in_service[i]) else {
            continue;
        };
        let left_over = (injected[row] + consumed[row] - gen_p[row]) / grids_at[row] as f64;
        ext_grids.set(i, &[left_over.re, left_over.im]);
    }

    let mut buses = ResultTable::new(
        "res_bus",
        &net.buses.index,
        &["vm_pu", "va_degree", "p_mw", "q_mvar"],
    );
    for (i, &bus) in net.buses.index.iter().enumerate() {
        let Some(row) = row_of(bus) else { continue };
        let demand = to_earth[row] - injected[row];
        buses.set(
            i,
            &[
                v[row].norm(),
                v[row].arg().to_degrees(),
                demand.re,
                demand.im,
            ],
        );
    }

    // Branches.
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
    let mut lines = ResultTable::new(
        "res_line",
        &net.lines.index,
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
    );
    for (i, &index) in net.lines.index.iter().enumerate() {
        let Some(branch) = branch_of.get(&ElementRef::new(Kind::Line, index)) else {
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
    let mut trafos = ResultTable::new(
        "res_trafo",
        &net.trafos.index,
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
    );
    for (i, &index) in net.trafos.index.iter().enumerate() {
        let Some(branch) = branch_of.get(&ElementRef::new(Kind::Trafo, index)) else {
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
    Results {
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

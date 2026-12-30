//! The result tables of a DC power flow, in pandapower's layout.
//!
//! A DC power flow knows angles and active power only. Voltage magnitudes
//! are the setpoints where there are any and 1 p.u. elsewhere; reactive
//! power is NaN for what sits at a bus and zero for branches; branches have
//! no losses. Loads, shunts and wards count with what they take at rated
//! voltage.

use std::collections::HashMap;

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{BusType, LARGEST_ROUNDING};

use crate::results::{ResultTable, Results, nominal_voltages};
use crate::short_circuit::larger;
use crate::{Branch, CompileError, Compiled};

impl Compiled {
    /// Checks that the `angles` that solve [`dc_problem`](Self::dc_problem)
    /// tell what flows.
    ///
    /// What flows over a branch is the difference of two angles over its
    /// reactance, and each angle is known to 1e-16 of itself. Over 1e-14 ohm
    /// at 110 kV megawatts are made of that, and what the other branches at
    /// its buses carry makes up for them.
    ///
    /// # Errors
    ///
    /// A reactance for which that can be more than a thousandth of what goes
    /// through one of its buses, if it is worth a word: 100 W, as in an AC
    /// power flow, and at 110 kV a kilowatt, at 380 kV 14 of them.
    ///
    /// # Panics
    ///
    /// Panics if `angles` does not have one entry per row of the problem, or
    /// if `net` is not the network the problem was compiled from.
    pub fn check_dc(&self, net: &Network, angles: &[f64]) -> Result<(), CompileError> {
        /// In MW, and in MW for the square of a kV.
        const LEAST: [f64; 2] = [1e-4, 1e-7];
        let n = self.problem.n_bus();
        assert_eq!(angles.len(), n, "one angle per row of the problem");
        let vn_of = nominal_voltages(net);
        let least = |row: usize| {
            let vn_kv = vn_of[&self.provenance.bus_of_row[row]];
            f64::max(LEAST[0], LEAST[1] * vn_kv * vn_kv)
        };
        let per_radian =
            |branch: &Branch| (self.problem.base_mva / (branch.x * branch.ratio)).abs();
        let (mut rounding, mut through) = (vec![0.0; n], vec![0.0; n]);
        // the angle of one row less itself is nothing without any rounding
        for branch in (self.branches.iter()).filter(|branch| branch.from != branch.to) {
            let [from, to] = [angles[branch.from], angles[branch.to]];
            let all = from.abs() + to.abs() + branch.shift.abs();
            for row in [branch.from, branch.to] {
                rounding[row] += 2.0 * f64::EPSILON * per_radian(branch) * all;
                through[row] += 0.5 * per_radian(branch) * (from - to - branch.shift).abs();
            }
        }
        // "all below", which a NaN is not
        let sound =
            |row: usize| rounding[row] <= f64::max(least(row), LARGEST_ROUNDING * through[row]);
        let smallest = (self.branches.iter())
            .filter(|branch| !sound(branch.from) || !sound(branch.to))
            .max_by(|a, b| per_radian(a).total_cmp(&per_radian(b)));
        match smallest {
            Some(branch) => Err(CompileError::NextToNoReactance {
                element: branch.element,
            }),
            None => Ok(()),
        }
    }

    /// If the matrix of [`dc_problem`](Self::dc_problem) is singular: the
    /// branch with a reactance beside which nothing counts, if there is one.
    /// Less than two digits are left of the others at one of its buses in the
    /// sum with it, in double precision.
    pub fn next_to_no_reactance(&self) -> Option<ElementRef> {
        let between_two = self.branches.iter().filter(|b| b.from != b.to);
        let at_ends = between_two.flat_map(|branch| {
            let b = (branch.x * branch.ratio).abs().recip();
            [branch.from, branch.to].map(|row| (row, b, branch.element))
        });
        let mut largest: Vec<Option<(f64, ElementRef)>> = vec![None; self.problem.n_bus()];
        for (row, b, element) in at_ends.clone() {
            if largest[row].is_none_or(|(most, _)| b > most) {
                largest[row] = Some((b, element));
            }
        }
        // another one of its size would hide them as well
        let mut others = vec![0.0; largest.len()];
        for (row, b, _) in at_ends {
            if largest[row].is_some_and(|(most, _)| b < 1e-3 * most) {
                others[row] += b;
            }
        }
        let hides = |others: f64, most: f64| others > 0.0 && others < 100.0 * f64::EPSILON * most;
        (others.into_iter().zip(largest))
            .filter_map(|(others, largest)| largest.filter(|&(most, _)| hides(others, most)))
            .max_by(|a, b| a.0.total_cmp(&b.0))
            .map(|(_, element)| element)
    }
}

/// Writes the result tables for the angles (radians, one per row) that
/// solve [`Compiled::dc_problem`].
///
/// # Panics
///
/// Panics if `angles` does not have one entry per row of the problem, or if
/// `net` is not the network the problem was compiled from.
pub fn dc_results(net: &Network, compiled: &Compiled, angles: &[f64]) -> Results {
    let n = compiled.problem.n_bus();
    assert_eq!(angles.len(), n, "one angle per row of the problem");
    let sn = net.sn_mva;
    let nan = f64::NAN;
    let sqrt3 = 3.0_f64.sqrt();
    let row_of = |bus: i64| compiled.provenance.row_of_bus(bus);
    let vm: Vec<f64> = compiled.problem.v_start.iter().map(|v| v.norm()).collect();
    let vn_of = nominal_voltages(net);

    // Active power into every branch at its from-side, in MW; none leaves on the way.
    let flow = |branch: &Branch| {
        (angles[branch.from] - angles[branch.to] - branch.shift) / (branch.x * branch.ratio) * sn
    };
    let mut leaving = vec![0.0; n]; // what the branches take from every row
    for branch in &compiled.branches {
        let p = flow(branch);
        leaving[branch.from] += p;
        leaving[branch.to] -= p;
    }
    let ka = |p_mw: f64, bus: i64, row: usize| p_mw.abs() / (sqrt3 * vn_of[&bus] * vm[row]);

    // What sits at a bus and takes active power, by bus label and by row.
    let mut taken: HashMap<i64, f64> = HashMap::new();
    let mut demand = vec![0.0; n];
    let mut at_bus = |name: &'static str,
                      index: &[i64],
                      bus: &[i64],
                      in_service: &[bool],
                      power: &dyn Fn(usize) -> f64,
                      columns: usize| {
        let mut table = ResultTable::new(name, index);
        for i in 0..index.len() {
            match row_of(bus[i]).filter(|_| in_service[i]) {
                Some(row) => {
                    let p = power(i);
                    demand[row] += p;
                    *taken.entry(bus[i]).or_default() += p;
                    let mut values = vec![p, nan];
                    values.resize(columns, nan);
                    table.set(i, &values);
                }
                None => {
                    let mut values = vec![0.0, nan];
                    values.resize(columns, nan);
                    table.set(i, &values);
                }
            }
        }
        table
    };
    let loads = at_bus(
        "res_load",
        &net.loads.index,
        &net.loads.bus,
        &net.loads.in_service,
        &|i| net.loads.p_mw[i] * net.loads.scaling[i],
        2,
    );
    let sgens = at_bus(
        "res_sgen",
        &net.sgens.index,
        &net.sgens.bus,
        &net.sgens.in_service,
        &|i| -net.sgens.p_mw[i] * net.sgens.scaling[i],
        2,
    );
    let storages = at_bus(
        "res_storage",
        &net.storages.index,
        &net.storages.bus,
        &net.storages.in_service,
        &|i| net.storages.p_mw[i] * net.storages.scaling[i],
        2,
    );
    let motors = at_bus(
        "res_motor",
        &net.motors.index,
        &net.motors.bus,
        &net.motors.in_service,
        &|i| {
            crate::elements::motor_power(net, i, ElementRef::new(Kind::Motor, net.motors.index[i]))
                .map_or(nan, |s| s.re)
        },
        2,
    );
    let shunt_steps = crate::elements::shunt_steps(net);
    let shunts = at_bus(
        "res_shunt",
        &net.shunts.index,
        &net.shunts.bus,
        &net.shunts.in_service,
        &|i| {
            let element = ElementRef::new(Kind::Shunt, net.shunts.index[i]);
            let own = crate::elements::shunt_parameters(net, &shunt_steps, i, element)
                .expect("a shunt that was compiled");
            let vn_bus = vn_of[&net.shunts.bus[i]];
            let vn = if net.shunts.vn_kv[i].is_finite() {
                net.shunts.vn_kv[i]
            } else {
                vn_bus
            };
            own.p_mw * own.step * (vn_bus / vn).powi(2)
        },
        3,
    );
    let wards = at_bus(
        "res_ward",
        &net.wards.index,
        &net.wards.bus,
        &net.wards.in_service,
        &|i| net.wards.ps_mw[i] + net.wards.pz_mw[i],
        3,
    );
    let mut xwards = at_bus(
        "res_xward",
        &net.xwards.index,
        &net.xwards.bus,
        &net.xwards.in_service,
        &|i| net.xwards.ps_mw[i] + net.xwards.pz_mw[i],
        5,
    );
    // pandapower shows what goes to earth at the square of the voltage
    // magnitude (the setpoint, where a bus has one), while the solve and
    // the balance of the reference count it at rated voltage.
    let mut shunts = shunts;
    let mut wards = wards;
    let mut to_earth =
        |table: &mut ResultTable, i: usize, bus: i64, rated: f64, rest: f64, columns: usize| {
            if let Some(row) = row_of(bus) {
                let shown = rated * vm[row] * vm[row];
                *taken.entry(bus).or_default() += shown - rated;
                let mut values = vec![rest + shown, nan];
                values.resize(columns, nan);
                table.set(i, &values);
            }
        };
    for i in 0..net.shunts.len() {
        if net.shunts.in_service[i] {
            let rated = shunts.column("p_mw").expect("a column of res_shunt")[i];
            to_earth(&mut shunts, i, net.shunts.bus[i], rated, 0.0, 3);
        }
    }
    for i in 0..net.wards.len() {
        if net.wards.in_service[i] {
            to_earth(
                &mut wards,
                i,
                net.wards.bus[i],
                net.wards.pz_mw[i],
                net.wards.ps_mw[i],
                3,
            );
        }
    }
    // pandapower writes the reactive power of motors in a DC run too
    let mut motors = motors;
    for i in 0..net.motors.len() {
        let t = &net.motors;
        let q = match row_of(t.bus[i]).filter(|_| t.in_service[i]) {
            Some(_) => {
                crate::elements::motor_power(net, i, ElementRef::new(Kind::Motor, t.index[i]))
                    .map_or(nan, |s| s.im)
            }
            None => 0.0,
        };
        let p = motors.column("p_mw").expect("a column of res_motor")[i];
        motors.set(i, &[p, q]);
    }
    // static generators feed in: their table shows that as positive
    let mut sgens = sgens;
    for i in 0..net.sgens.len() {
        let p = sgens.column("p_mw").expect("a column of res_sgen")[i];
        sgens.set(i, &[-p, nan]);
    }

    // External grids, generators and the ends of DC lines.
    let mut gens = ResultTable::new("res_gen", &net.gens.index);
    let mut ext_grids = ResultTable::new("res_ext_grid", &net.ext_grids.index);
    let mut dclines = ResultTable::new("res_dcline", &net.dclines.index);
    let mut scheduled = vec![0.0; n]; // what generators and DC lines hold, per row
    let mut balancing: Vec<Vec<(Kind, usize, f64)>> = vec![Vec::new(); n]; // (table, position, weight)
    for i in 0..net.gens.len() {
        gens.set(i, &[0.0, nan, 0.0, 0.0]);
        let t = &net.gens;
        if let Some(row) = row_of(t.bus[i]).filter(|_| t.in_service[i]) {
            let p = t.p_mw[i] * t.scaling[i];
            if t.slack[i] {
                balancing[row].push((Kind::Gen, i, t.slack_weight[i]));
            } else {
                scheduled[row] += p;
            }
            gens.set(i, &[p, nan, angles[row].to_degrees(), vm[row]]);
        }
    }
    let any_grid = (0..net.ext_grids.len())
        .any(|i| net.ext_grids.in_service[i] && row_of(net.ext_grids.bus[i]).is_some());
    for i in 0..net.ext_grids.len() {
        let t = &net.ext_grids;
        if any_grid {
            ext_grids.set(i, &[0.0, nan]);
        }
        if let Some(row) = row_of(t.bus[i]).filter(|_| t.in_service[i]) {
            balancing[row].push((Kind::ExtGrid, i, t.slack_weight[i]));
        }
    }
    for i in 0..net.dclines.len() {
        let t = &net.dclines;
        let element = ElementRef::new(Kind::Dcline, t.index[i]);
        let powers = crate::elements::dcline_powers(net, i, element).unwrap_or([nan; 2]);
        let mut values = [0.0; 9];
        for (side, bus) in [t.from_bus[i], t.to_bus[i]].into_iter().enumerate() {
            if let Some(row) = row_of(bus).filter(|_| t.in_service[i]) {
                scheduled[row] += powers[side];
                values[2 * side] = -powers[side];
                values[5 + 2 * side] = vm[row];
                values[6 + 2 * side] = angles[row].to_degrees();
            }
        }
        values[1] = nan;
        values[3] = nan;
        values[4] = values[0] + values[2];
        dclines.set(i, &values);
    }
    // At a reference row the external grids and slack generators take what
    // is left, on top of what the generators among them have scheduled.
    for row in 0..n {
        if compiled.problem.bus_types[row] != BusType::Ref || balancing[row].is_empty() {
            continue;
        }
        let rest = leaving[row] + demand[row] - scheduled[row];
        let held: f64 = balancing[row]
            .iter()
            .filter(|(kind, _, _)| *kind == Kind::Gen)
            .map(|&(_, i, _)| net.gens.p_mw[i] * net.gens.scaling[i])
            .sum();
        let count = balancing[row].len() as f64;
        for &(kind, i, _) in &balancing[row] {
            let own = if kind == Kind::Gen {
                net.gens.p_mw[i] * net.gens.scaling[i]
            } else {
                0.0
            };
            // pandapower's DC power flow shares the rest equally, whatever
            // the slack weights
            let p = own + (rest - held) / count;
            if kind == Kind::Gen {
                gens.set(i, &[p, nan, angles[row].to_degrees(), vm[row]]);
                *taken.entry(net.gens.bus[i]).or_default() -= p;
            } else {
                ext_grids.set(i, &[p, nan]);
                *taken.entry(net.ext_grids.bus[i]).or_default() -= p;
            }
        }
    }
    for i in 0..net.gens.len() {
        let t = &net.gens;
        if !t.slack[i] && row_of(t.bus[i]).filter(|_| t.in_service[i]).is_some() {
            *taken.entry(t.bus[i]).or_default() -= t.p_mw[i] * t.scaling[i];
        }
    }

    // Branches.
    let branch_of: HashMap<ElementRef, &Branch> = compiled
        .branches
        .iter()
        .map(|branch| (branch.element, branch))
        .collect();
    let polar = |row: Option<usize>| match row {
        Some(row) => [vm[row], angles[row].to_degrees()],
        None => [nan; 2],
    };
    let idle = |row: Option<usize>| if row.is_some() { 0.0 } else { nan };
    let mut lines = ResultTable::new("res_line", &net.lines.index);
    for (i, &index) in net.lines.index.iter().enumerate() {
        let rating = net.lines.max_i_ka[i] * net.lines.df[i] * net.lines.parallel[i] as f64;
        let (p, currents, ends) = match branch_of.get(&ElementRef::new(Kind::Line, index)) {
            Some(branch) => {
                let p = flow(branch);
                (
                    p,
                    [
                        ka(p, net.lines.from_bus[i], branch.from),
                        ka(p, net.lines.to_bus[i], branch.to),
                    ],
                    [Some(branch.from), Some(branch.to)],
                )
            }
            None => {
                let ends = compiled.line_ends[i].rows;
                (0.0, [idle(ends[0]), idle(ends[1])], ends)
            }
        };
        let i_ka = if currents[0].is_nan() || currents[1].is_nan() {
            nan
        } else {
            currents[0].max(currents[1])
        };
        let mut row = vec![p, 0.0, -p, 0.0, 0.0, 0.0, currents[0], currents[1], i_ka];
        row.extend(polar(ends[0]));
        row.extend(polar(ends[1]));
        row.push(i_ka / rating * 100.0);
        lines.set(i, &row);
    }
    let mut trafos = ResultTable::new("res_trafo", &net.trafos.index);
    for (i, &index) in net.trafos.index.iter().enumerate() {
        let t = &net.trafos;
        let (p, currents, ends) = match branch_of.get(&ElementRef::new(Kind::Trafo, index)) {
            Some(branch) => {
                let p = flow(branch);
                (
                    p,
                    [
                        ka(p, t.hv_bus[i], branch.from),
                        ka(p, t.lv_bus[i], branch.to),
                    ],
                    [Some(branch.from), Some(branch.to)],
                )
            }
            None => {
                let ends = compiled.trafo_ends[i].rows;
                (0.0, [idle(ends[0]), idle(ends[1])], ends)
            }
        };
        let rating = t.sn_mva[i] * t.df[i] * t.parallel[i] as f64;
        let loading = if currents[0].is_nan() || currents[1].is_nan() {
            nan
        } else {
            (currents[0] * t.vn_hv_kv[i]).max(currents[1] * t.vn_lv_kv[i]) * sqrt3 / rating * 100.0
        };
        let mut row = vec![p, 0.0, -p, 0.0, 0.0, 0.0, currents[0], currents[1]];
        row.extend(polar(ends[0]));
        row.extend(polar(ends[1]));
        row.push(loading);
        trafos.set(i, &row);
    }
    let mut impedances = ResultTable::new("res_impedance", &net.impedances.index);
    for (i, &index) in net.impedances.index.iter().enumerate() {
        let t = &net.impedances;
        match branch_of.get(&ElementRef::new(Kind::Impedance, index)) {
            Some(branch) => {
                let p = flow(branch);
                impedances.set(
                    i,
                    &[
                        p,
                        0.0,
                        -p,
                        0.0,
                        0.0,
                        0.0,
                        ka(p, t.from_bus[i], branch.from),
                        ka(p, t.to_bus[i], branch.to),
                    ],
                );
            }
            None => {
                let ends = compiled.impedance_ends[i].rows;
                impedances.set(
                    i,
                    &[0.0, 0.0, 0.0, 0.0, 0.0, 0.0, idle(ends[0]), idle(ends[1])],
                );
            }
        }
    }
    let mut trafo3ws = ResultTable::new("res_trafo3w", &net.trafo3ws.index);
    for i in 0..net.trafo3ws.len() {
        let t = &net.trafo3ws;
        let buses = [t.hv_bus[i], t.mv_bus[i], t.lv_bus[i]];
        let Some((parts, star)) = compiled.trafo3w_parts[i] else {
            let rows = compiled.beside_trafo3ws[i];
            let mut row = vec![0.0; 8];
            row.extend(rows.map(idle));
            for side in rows {
                row.extend(polar(side));
            }
            row.extend([nan, nan]);
            row.push(rows.map(idle).iter().sum::<f64>());
            trafo3ws.set(i, &row);
            continue;
        };
        let rated_kv = [t.vn_hv_kv[i], t.vn_mv_kv[i], t.vn_lv_kv[i]];
        let rated_mva = [t.sn_hv_mva[i], t.sn_mv_mva[i], t.sn_lv_mva[i]];
        let (mut p, mut current, mut rows) = ([0.0; 3], [nan; 3], [None; 3]);
        for k in 0..3 {
            if let Some(part) = parts[k] {
                let branch = &compiled.branches[part];
                let into = flow(branch);
                let (power, row) = if k == 0 {
                    (into, branch.from)
                } else {
                    (-into, branch.to)
                };
                p[k] = power;
                current[k] = ka(power, buses[k], row);
                rows[k] = Some(row);
            }
        }
        let loading = (0..3)
            .filter(|&k| parts[k].is_some())
            .map(|k| current[k] * rated_kv[k] * sqrt3 / rated_mva[k] * 100.0)
            .fold(0.0, larger);
        let mut row = vec![p[0], 0.0, p[1], 0.0, p[2], 0.0, 0.0, 0.0];
        row.extend(current);
        for side in rows {
            row.extend(polar(side));
        }
        row.extend([angles[star].to_degrees(), vm[star], loading]);
        trafo3ws.set(i, &row);
    }
    // Extended wards: what flows to the voltage source is taken at the bus too.
    for i in 0..net.xwards.len() {
        let t = &net.xwards;
        let (Some(row), Some(source)) = (row_of(t.bus[i]), compiled.xward_sources[i]) else {
            continue;
        };
        let branch = branch_of[&ElementRef::new(Kind::Xward, t.index[i])];
        // the constant impedance at the square of the voltage magnitude, as for shunts
        let to_earth = t.pz_mw[i] * vm[row] * vm[row];
        let p = t.ps_mw[i] + to_earth + flow(branch);
        *taken.entry(t.bus[i]).or_default() += flow(branch) + to_earth - t.pz_mw[i];
        xwards.set(i, &[p, nan, nan, angles[source].to_degrees(), vm[source]]);
    }

    let mut buses = ResultTable::new("res_bus", &net.buses.index);
    for (i, &bus) in net.buses.index.iter().enumerate() {
        if !net.buses.in_service[i] {
            continue;
        }
        let row = row_of(bus);
        buses.set(
            i,
            &[
                row.map_or(nan, |row| vm[row]),
                row.map_or(nan, |row| angles[row].to_degrees()),
                taken.get(&bus).copied().unwrap_or(0.0),
                nan,
            ],
        );
    }

    let mut switches = ResultTable::new("res_switch", &net.switches.index);
    let [line_at, trafo_at] = crate::results::switched(net);
    for i in 0..net.switches.len() {
        let sw = &net.switches;
        if let Some(branch) = branch_of.get(&ElementRef::new(Kind::Switch, sw.index[i])) {
            let p = flow(branch);
            let current = ka(p, sw.bus[i], branch.from).max(ka(p, sw.element[i], branch.to));
            switches.set(
                i,
                &[current, current / sw.in_ka[i] * 100.0, p, 0.0, -p, 0.0],
            );
            continue;
        }
        let current = match sw.et[i].as_deref() {
            Some("l") => (line_at.get(&sw.element[i]))
                .map(|&k| lines.column("i_ka").expect("a column of res_line")[k]),
            Some("t") => trafo_at.get(&sw.element[i]).map(|&k| {
                let side = if net.trafos.hv_bus[k] == sw.bus[i] {
                    "i_hv_ka"
                } else {
                    "i_lv_ka"
                };
                trafos.column(side).expect("a column of res_trafo")[k]
            }),
            _ => None,
        };
        let current = if sw.closed[i] { current } else { Some(0.0) };
        if let Some(current) = current {
            switches.set(
                i,
                &[current, current / sw.in_ka[i] * 100.0, nan, nan, nan, nan],
            );
        } else if crate::results::without_voltage(compiled, sw, i) {
            switches.set(i, &[nan, nan, 0.0, 0.0, 0.0, 0.0]);
        }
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
        switches,
        trafo3ws,
        impedances,
        wards,
        xwards,
        storages,
        motors,
        dclines,
    }
}

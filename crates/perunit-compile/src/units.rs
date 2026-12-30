//! Power station units: a generator and the transformer that joins it to the
//! network, which the highest currents correct together (IEC 60909-0:2016,
//! 6.7, 7.2.2 and 7.2.3).
//!
//! On its own a generator is corrected with `K_G`, for the nominal voltage of
//! the network it is in, and a transformer with `K_T`, for the voltage that
//! network may have before the fault. In a unit neither is free: the
//! generator runs at its rated voltage within the range of its regulation,
//! and the transformer carries what the generator delivers. The factors go by
//! where the fault is:
//!
//! * **Elsewhere in the network**: one factor for the impedances of both, with
//!   an on-load tap changer
//!   `K_S = (UnQ / UrG)^2 (UrTLV / UrTHV)^2 c_max / (1 + |x"d - xT| sin phi)`,
//!   without one
//!   `K_SO = UnQ / (UrG (1 + pG)) UrTLV / UrTHV (1 - pT) c_max / (1 + x"d sin phi)`.
//! * **At the voltage of the generator**, between it and the transformer: the
//!   generator with `K_G,S = c_max / (1 + x"d sin phi)`, or without an on-load
//!   tap changer `K_G,SO = K_G,S / (1 + pG)`, the transformer as it is, and
//!   `c UrG / sqrt(3)` as the equivalent voltage source.
//!
//! No one network holds for both, so that the faults at the voltage of a
//! generator have one of their own
//! ([`ShortCircuit::inside_units`](crate::short_circuit::ShortCircuit::inside_units)).
//! For the lowest currents every factor is 1, and one network holds for all.
//!
//! `UnQ` is the nominal voltage of the network at the high-voltage side, and
//! `c_max` belongs to where the factor is meant for: that side for `K_S` and
//! `K_SO`, the generator for `K_G,S` and `K_G,SO`. It cancels against the `c`
//! of the equivalent voltage source there. `x"d` and `xT` are each per unit
//! of the machine's own rating, and `pT` is the range of an off-load tap
//! changer one of whose taps is in permanent use.
//!
//! The text of the standard was not at hand. `docs/reports/M2S.md` ("Power
//! station units") says where the factors come from and what they were checked
//! against.

use std::collections::{BTreeMap, HashMap};

use perunit_model::{ElementRef, Kind, Network, Table};

use crate::elements::{RESISTANCE_ABOVE_IMPEDANCE, impedance_is_a_transformer};
use crate::short_circuit::{Fault, not_negative, positive, regulation, sin_phi, synchronous};
use crate::topology::{Ends, Topology, UnionFind};
use crate::{CompileError, Dropped};

/// A power station unit that is in operation: its generator is in service and
/// connected to its transformer, which may be open at the high-voltage side
/// or end there at a bus that is out of service. Generators with the same
/// factor that share a transformer are one unit.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Unit {
    /// The position of the transformer in its table.
    pub(crate) trafo: usize,
    /// The positions of the generators in their table, each with the factor
    /// for faults at its voltage: `K_G,S` or `K_G,SO`, 1 for the lowest
    /// currents.
    pub(crate) generators: Vec<(usize, f64)>,
    /// The factor of generators and transformer for faults elsewhere: `K_S`
    /// or `K_SO`, 1 for the lowest currents.
    pub(crate) whole: f64,
    /// The rows at the voltage of the generators: those that no transformer
    /// parts from them.
    pub(crate) rows: Vec<usize>,
    /// The rated voltage of the generators in kV.
    pub(crate) rated_kv: f64,
}

/// A transformer that is taken for that of a power station unit although no
/// generator that names it is in operation, and is in operation itself.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct AtRest {
    /// Its position in its table.
    pub(crate) trafo: usize,
    /// The position of the first generator that names it.
    pub(crate) generator: usize,
    /// The rows at the voltage of its low-voltage side.
    pub(crate) rows: Vec<usize>,
}

/// The buses of a network by label.
struct Buses<'a> {
    net: &'a Network,
    position: HashMap<i64, usize>,
}

impl<'a> Buses<'a> {
    fn of(net: &'a Network) -> Self {
        let position = net.buses.index.iter().copied().zip(0..).collect();
        Self { net, position }
    }

    fn vn_kv(&self, bus: i64) -> f64 {
        self.net.buses.vn_kv[self.position[&bus]]
    }

    /// Whether the impedance element at position `i` is a reactor, and stands
    /// for no transformer.
    fn is_reactor(&self, i: usize) -> bool {
        let t = &self.net.impedances;
        let nominal_kv = [t.from_bus[i], t.to_bus[i]].map(|bus| self.vn_kv(bus));
        !impedance_is_a_transformer(self.net, i, nominal_kv)
    }

    /// Which buses, by position, are one voltage level when every switch is
    /// closed and everything is in service: what is open or out at the moment
    /// is no mistake in the data.
    fn levels(&self) -> UnionFind {
        let mut level = UnionFind::new(self.position.len());
        let mut join = |a: i64, b: i64| level.union(self.position[&a], self.position[&b]);
        let t = &self.net.switches;
        for i in (0..t.len()).filter(|&i| t.et[i].as_deref() == Some("b")) {
            join(t.bus[i], t.element[i]);
        }
        let t = &self.net.lines;
        for i in 0..t.len() {
            join(t.from_bus[i], t.to_bus[i]);
        }
        let t = &self.net.impedances;
        for i in (0..t.len()).filter(|&i| self.is_reactor(i)) {
            join(t.from_bus[i], t.to_bus[i]);
        }
        level
    }
}

/// Which rows are one voltage level as the network is operated: lines,
/// reactors and closed switches join them, transformers do not, and an open
/// end is a level of its own.
fn levels_in_operation(buses: &Buses<'_>, topology: &Topology) -> UnionFind {
    let mut level = UnionFind::new(topology.bus_of_row.len());
    let kept = |ends: &Ends| match (ends.rows, ends.kept) {
        ([Some(a), Some(b)], true) => Some((a, b)),
        _ => None,
    };
    let lines = topology.lines.iter().filter_map(kept);
    let reactors = (0..buses.net.impedances.len())
        .filter(|&i| buses.is_reactor(i))
        .filter_map(|i| kept(&topology.impedances[i]));
    let switches = topology.switches.iter().copied().flatten();
    for (a, b) in lines.chain(reactors).chain(switches) {
        level.union(a, b);
    }
    level
}

/// The position of the transformer that the generator at position `i` names,
/// if it names one.
fn named(
    net: &Network,
    i: usize,
    trafos: &HashMap<i64, usize>,
) -> Result<Option<usize>, CompileError> {
    let label = net.gens.power_station_trafo[i];
    if label.is_nan() {
        return Ok(None);
    }
    // a label that is no whole number is that of no row
    let position = (label.fract() == 0.0)
        .then_some(label as i64)
        .and_then(|label| trafos.get(&label));
    match position {
        Some(&position) => Ok(Some(position)),
        None => Err(CompileError::BadValue {
            element: ElementRef::new(Kind::Gen, net.gens.index[i]),
            column: "power_station_trafo",
            problem: "is not the index of a transformer",
        }),
    }
}

/// For every transformer whether it is that of a power station unit: marked
/// as one, or named by a generator, in service or not. Such a transformer is
/// not one of the network and has no `K_T`.
pub(crate) fn unit_transformers(net: &Network) -> Vec<bool> {
    let mut of_a_unit = net.trafos.power_station_unit.clone();
    for &k in named_by_any(net).keys() {
        of_a_unit[k] = true;
    }
    of_a_unit
}

/// The transformers that generators name, by their positions, each with the
/// first of these generators, in service or not.
///
/// A generator that is out of service, or at a bus that is, may name a
/// transformer that cannot be its own, since no line, switch or reactor could
/// join the two. That is refused as soon as it is in operation
/// ([`units`]) and does not count before.
fn named_by_any(net: &Network) -> BTreeMap<usize, usize> {
    let mut out = BTreeMap::new();
    if net
        .gens
        .power_station_trafo
        .iter()
        .all(|name| name.is_nan())
    {
        return out;
    }
    let trafos: HashMap<i64, usize> = net.trafos.index.iter().copied().zip(0..).collect();
    let buses = Buses::of(net);
    let mut levels = buses.levels();
    for i in 0..net.gens.len() {
        let Ok(Some(k)) = named(net, i, &trafos) else {
            continue;
        };
        let [own, low] = [net.gens.bus[i], net.trafos.lv_bus[k]].map(|bus| buses.position[&bus]);
        if levels.find(own) == levels.find(low) {
            out.entry(k).or_insert(i);
        }
    }
    out
}

/// The positions of the transformers that are those of power station units
/// and have a generator in service at their low-voltage side that does not
/// name them. One without a generator there is that of another kind of unit,
/// with wind turbines or photovoltaics, or its generator stands still.
pub(crate) fn not_named(net: &Network, topology: &Topology) -> Vec<usize> {
    let of_a_unit = unit_transformers(net);
    if !of_a_unit.contains(&true) {
        return Vec::new();
    }
    let mut level = levels_in_operation(&Buses::of(net), topology);
    let t = &net.gens;
    // the levels with generators in service, and what these name
    let mut generators: HashMap<usize, Vec<f64>> = HashMap::new();
    for i in (0..t.len()).filter(|&i| t.in_service[i]) {
        if let Some(&row) = topology.row_of_bus.get(&t.bus[i]) {
            let here = generators.entry(level.find(row)).or_default();
            here.push(t.power_station_trafo[i]);
        }
    }
    let mut out: Vec<usize> = (0..of_a_unit.len()).filter(|&k| of_a_unit[k]).collect();
    out.retain(|&k| {
        let names = topology.trafos[k].rows[1].and_then(|low| generators.get(&level.find(low)));
        // a generator that names none has NaN there
        names.is_some_and(|names| names.iter().any(|&name| name != net.trafos.index[k] as f64))
    });
    out
}

/// The transformers in operation that generators name none of which is in
/// operation with them: those of no one of the `units`.
pub(crate) fn at_rest(net: &Network, topology: &Topology, units: &[Unit]) -> Vec<AtRest> {
    let mut named = named_by_any(net);
    named.retain(|&k, _| topology.trafos[k].kept && units.iter().all(|unit| unit.trafo != k));
    if named.is_empty() {
        return Vec::new();
    }
    let mut level = levels_in_operation(&Buses::of(net), topology);
    let rest = named.into_iter().filter_map(|(trafo, generator)| {
        let here = level.find(topology.trafos[trafo].rows[1]?);
        Some(AtRest {
            trafo,
            generator,
            rows: (0..topology.bus_of_row.len())
                .filter(|&row| level.find(row) == here)
                .collect(),
        })
    });
    rest.collect()
}

/// The factor for faults elsewhere and that for faults at the voltage of the
/// generator, of the unit that the generator at position `i` forms with the
/// transformer at position `k`.
///
/// It goes by the data of the transformer also where that carries nothing,
/// since its high-voltage side ends at a bus out of service, and is not
/// compiled.
fn factors(
    buses: &Buses<'_>,
    i: usize,
    k: usize,
    fault: &Fault,
) -> Result<(f64, f64), CompileError> {
    if !fault.maximum {
        return Ok((1.0, 1.0));
    }
    let net = buses.net;
    let machine = synchronous(net, i)?;
    let sin_phi = sin_phi(net, i)?;
    let own = 1.0 + machine.xdss_pu * sin_phi;
    let t = &net.trafos;
    let transformer = ElementRef::new(Kind::Trafo, t.index[k]);
    let (vn_hv, vn_lv) = (buses.vn_kv(t.hv_bus[k]), buses.vn_kv(net.gens.bus[i]));
    let ratio = vn_hv / machine.rated_kv * positive(t.vn_lv_kv[k], transformer, "vn_lv_kv")?
        / positive(t.vn_hv_kv[k], transformer, "vn_hv_kv")?;
    let (c_hv, c_lv) = (fault.c_max(vn_hv), fault.c_max(vn_lv));
    if t.oltc[k] {
        let vk = positive(t.vk_percent[k], transformer, "vk_percent")?;
        let vkr = not_negative(t.vkr_percent[k], transformer, "vkr_percent")?;
        if vkr > vk {
            return Err(CompileError::BadValue {
                element: transformer,
                column: "vkr_percent",
                problem: RESISTANCE_ABOVE_IMPEDANCE,
            });
        }
        let x_t = (vk * vk - vkr * vkr).sqrt() / 100.0;
        let whole = ratio * ratio * c_hv / (1.0 + (machine.xdss_pu - x_t).abs() * sin_phi);
        return Ok((whole, c_lv / own));
    }
    let taps = if t.pt_percent[k].is_nan() {
        0.0
    } else {
        t.pt_percent[k] / 100.0
    };
    if taps.abs() >= 1.0 {
        return Err(CompileError::BadValue {
            element: transformer,
            column: "pt_percent",
            problem: "has to be the range of an off-load tap changer, between -100 and 100",
        });
    }
    let regulated = 1.0 + regulation(net, i)?;
    let whole = ratio / regulated * (1.0 - taps) * c_hv / own;
    Ok((whole, c_lv / regulated / own))
}

/// The power station units in operation, by the transformers that generators
/// name (`gen.power_station_trafo`).
///
/// A generator whose transformer is out of service, open at the low-voltage
/// side or parted from it by an open switch is one on its own. One whose
/// transformer is open at the high-voltage side, or has a bus there that is
/// out of service, still runs at its rated voltage, and nothing else changes
/// for it by the breaker there.
///
/// # Errors
///
/// A name that is no transformer or one that is not at the voltage of the
/// generator; another generator in service at that voltage that does not
/// belong to the unit, or one that does with a factor or a rated voltage of
/// its own; values of generator and transformer that are missing or make no
/// factor.
pub(crate) fn units(
    net: &Network,
    topology: &Topology,
    fault: &Fault,
) -> Result<Vec<Unit>, CompileError> {
    let t = &net.gens;
    let naming = (0..t.len()).any(|i| t.in_service[i] && !t.power_station_trafo[i].is_nan());
    if !naming {
        return Ok(Vec::new());
    }
    let wrong = |i: usize, problem: &'static str| CompileError::BadValue {
        element: ElementRef::new(Kind::Gen, t.index[i]),
        column: "power_station_trafo",
        problem,
    };
    let trafos: HashMap<i64, usize> = net.trafos.index.iter().copied().zip(0..).collect();
    let buses = Buses::of(net);

    let mut level = levels_in_operation(&buses, topology);
    let mut levels = buses.levels();
    let mut found: Vec<Unit> = Vec::new();
    // generators in service, each with its row
    let mut generators: Vec<(usize, usize)> = Vec::new();
    for i in (0..t.len()).filter(|&i| t.in_service[i]) {
        let Some(&row) = topology.row_of_bus.get(&t.bus[i]) else {
            continue;
        };
        generators.push((i, row));
        let Some(k) = named(net, i, &trafos)? else {
            continue;
        };
        let [own, low] = [t.bus[i], net.trafos.lv_bus[k]].map(|bus| buses.position[&bus]);
        if levels.find(own) != levels.find(low) {
            return Err(wrong(
                i,
                "names a transformer whose low-voltage side is not at the voltage of the generator: no line, switch or reactor joins the two",
            ));
        }
        // open at the low-voltage side it ends in a row of its own, or in none
        let ends = &topology.trafos[k];
        let in_operation = ends.kept || ends.dropped == Some(Dropped::BusOutOfService);
        let low = ends.rows[1].filter(|_| in_operation);
        if low.is_none_or(|low| level.find(low) != level.find(row)) {
            continue;
        }
        let (whole, inside) = factors(&buses, i, k, fault)?;
        let rated_kv = synchronous(net, i)?.rated_kv;
        match found.iter_mut().find(|unit| unit.trafo == k) {
            Some(unit) => {
                let same = |a: f64, b: f64| (a - b).abs() <= 1e-9 * a.abs();
                if !(same(unit.whole, whole) && same(unit.rated_kv, rated_kv)) {
                    return Err(wrong(
                        i,
                        "names a transformer that a generator with other ratings names too, and the two have no factor in common: enter them as one generator with the sum of the ratings, or leave the column empty for both",
                    ));
                }
                unit.generators.push((i, inside));
            }
            None => {
                let here = level.find(row);
                found.push(Unit {
                    trafo: k,
                    generators: vec![(i, inside)],
                    whole,
                    rows: (0..topology.bus_of_row.len())
                        .filter(|&other| level.find(other) == here)
                        .collect(),
                    rated_kv,
                });
            }
        }
    }
    for unit in &found {
        let another = generators.iter().find(|(i, row)| {
            unit.rows.contains(row) && unit.generators.iter().all(|(other, _)| other != i)
        });
        if let Some(&(i, _)) = another {
            return Err(wrong(
                i,
                "does not name the transformer that another generator on the same busbar names. Equal generators on one transformer are one unit if all of them name it; a busbar with several transformers is one of the network, and the column is empty for its generators",
            ));
        }
    }
    Ok(found)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::topology::topology;
    use perunit_model::{Bus, ExtGrid, Fill, Gen, Impedance, Line, Switch, Trafo};

    /// The table with the columns that are left open, a one in those that
    /// have to be given and that no unit goes by.
    fn filled<T: Table>(mut table: T) -> T {
        let rows = table.len();
        for spec in T::COLUMNS {
            if table
                .column(spec.name)
                .is_some_and(|column| column.len() != rows)
            {
                let one = || Fill::Float(1.0).column(rows);
                let column = spec.fill.column(rows).or_else(one).unwrap();
                table.set_column(spec.name, column).unwrap();
            }
        }
        table
    }

    /// A 110 kV feeder at bus 0, a 121/10.5 kV transformer of 100 MVA with
    /// index 7 to bus 1, and behind a cable, a closed switch and a reactor,
    /// at bus 4, a generator of 100 MVA, 10.5 kV and x"d = 0.16 that names it.
    fn station() -> Network {
        Network {
            sn_mva: 100.0,
            f_hz: 50.0,
            buses: filled(Bus {
                index: vec![0, 1, 2, 3, 4],
                vn_kv: vec![110.0, 10.0, 10.0, 10.0, 10.0],
                ..Bus::default()
            }),
            ext_grids: filled(ExtGrid {
                index: vec![0],
                bus: vec![0],
                ..ExtGrid::default()
            }),
            trafos: filled(Trafo {
                index: vec![7],
                hv_bus: vec![0],
                lv_bus: vec![1],
                sn_mva: vec![100.0],
                vn_hv_kv: vec![121.0],
                vn_lv_kv: vec![10.5],
                vk_percent: vec![13.0],
                vkr_percent: vec![5.0],
                ..Trafo::default()
            }),
            lines: filled(Line {
                index: vec![0],
                from_bus: vec![1],
                to_bus: vec![2],
                ..Line::default()
            }),
            switches: filled(Switch {
                index: vec![0],
                bus: vec![2],
                element: vec![3],
                et: vec![Some("b".into())],
                closed: vec![true],
                ..Switch::default()
            }),
            impedances: filled(Impedance {
                index: vec![0],
                from_bus: vec![3],
                to_bus: vec![4],
                ..Impedance::default()
            }),
            gens: filled(Gen {
                index: vec![3],
                bus: vec![4],
                vn_kv: vec![10.5],
                sn_mva: vec![100.0],
                xdss_pu: vec![0.16],
                rdss_ohm: vec![0.0],
                cos_phi: vec![0.8],
                power_station_trafo: vec![7.0],
                ..Gen::default()
            }),
            ..Network::default()
        }
    }

    fn found(net: &Network, maximum: bool) -> Result<Vec<Unit>, CompileError> {
        let fault = Fault {
            maximum,
            lv_tolerance_percent: 10,
            correct_transformers_at_minimum: false,
        };
        units(net, &topology(net, true).unwrap(), &fault)
    }

    fn close(a: f64, b: f64) -> bool {
        (a - b).abs() <= 1e-15 * b.abs()
    }

    #[test]
    fn the_factors_go_by_the_tap_changer_and_the_place_of_the_fault() {
        let mut net = station();
        // x_T = sqrt(0.13^2 - 0.05^2) = 0.12
        net.trafos.oltc = vec![true];
        let on_load = found(&net, true).unwrap();
        let ratio = 110.0 / 10.5 * 10.5 / 121.0;
        assert_eq!((on_load.len(), on_load[0].trafo), (1, 0));
        assert!((on_load[0].whole - ratio * ratio * 1.1 / (1.0 + 0.04 * 0.6)).abs() < 1e-15);
        assert!(close(on_load[0].generators[0].1, 1.1 / 1.096));
        // the range of the tap changer is that of one off load
        net.trafos.pt_percent = vec![5.0];
        assert_eq!(found(&net, true).unwrap(), on_load);

        net.trafos.oltc = vec![false];
        net.gens.pg_percent = vec![7.5];
        let off_load = found(&net, true).unwrap();
        let of_the_whole = ratio / 1.075 * 0.95 * 1.1 / 1.096;
        assert!(close(off_load[0].whole, of_the_whole));
        assert!(close(off_load[0].generators[0].1, 1.1 / 1.075 / 1.096));
        // what is not given is no range
        net.trafos.pt_percent = vec![f64::NAN];
        let plain = found(&net, true).unwrap();
        assert!(close(plain[0].whole, of_the_whole / 0.95));
        // the lowest currents have no factors
        let lowest = found(&net, false).unwrap();
        assert_eq!(
            (lowest[0].whole, &lowest[0].generators[..]),
            (1.0, &[(0, 1.0)][..])
        );
    }

    #[test]
    fn a_unit_reaches_as_far_as_its_voltage() {
        let mut net = station();
        let rows = |net: &Network| found(net, true).unwrap().pop().map(|unit| unit.rows);
        // buses 2 and 3 are one row
        assert_eq!(rows(&net), Some(vec![1, 2, 3]));
        net.switches.closed = vec![false];
        assert_eq!(rows(&net), None);
        net.switches.closed = vec![true];
        for out in [&mut net.lines.in_service, &mut net.impedances.in_service] {
            *out = vec![false];
        }
        assert_eq!(rows(&net), None);
        // with the transformer at its own bus it is one again; nothing
        // supplies the buses between, and they have no row
        net.trafos.lv_bus = vec![4];
        assert_eq!(rows(&net), Some(vec![1]));
        net.trafos.in_service = vec![false];
        assert_eq!(rows(&net), None);
        net.trafos.in_service = vec![true];
        net.buses.in_service[0] = false;
        assert_eq!(rows(&net).map(|rows| rows.len()), Some(1));
        // it is that of a unit in any case, and so is one that is marked
        net.gens.in_service = vec![false];
        assert_eq!(found(&net, true).unwrap(), []);
        assert_eq!(unit_transformers(&net), [true]);
        net.gens.power_station_trafo = vec![f64::NAN];
        assert_eq!(unit_transformers(&net), [false]);
        net.trafos.power_station_unit = vec![true];
        assert_eq!(unit_transformers(&net), [true]);
    }

    #[test]
    fn a_name_that_was_forgotten() {
        let forgotten = |net: &Network| not_named(net, &topology(net, true).unwrap()).len();
        let mut net = station();
        net.trafos.power_station_unit = vec![true];
        assert_eq!(forgotten(&net), 0);
        net.gens.power_station_trafo = vec![f64::NAN];
        assert_eq!(forgotten(&net), 1);
        // no generator is there, or it has nothing to do with the transformer
        net.gens.in_service = vec![false];
        assert_eq!(forgotten(&net), 0);
        net.gens.in_service = vec![true];
        net.switches.closed = vec![false];
        assert_eq!(forgotten(&net), 0);
        net.switches.closed = vec![true];
        net.gens.bus = vec![0];
        assert_eq!(forgotten(&net), 0);
    }

    #[test]
    fn what_makes_no_unit_is_refused() {
        let refused = |change: &dyn Fn(&mut Network)| {
            let mut net = station();
            change(&mut net);
            match found(&net, true) {
                Err(CompileError::BadValue {
                    element, problem, ..
                }) => format!("{element}: {problem}"),
                other => panic!("{other:?}"),
            }
        };
        for no_index in [0.0, 6.5, -1.0, f64::INFINITY] {
            let text = refused(&|net| net.gens.power_station_trafo = vec![no_index]);
            assert!(text.starts_with("gen[3]: is not the index of"), "{text}");
        }
        let text = refused(&|net| {
            net.trafos.hv_bus = vec![1];
            net.trafos.lv_bus = vec![0];
        });
        assert!(text.contains("low-voltage side is not at"), "{text}");
        // an impedance between two voltages is a transformer
        let text = refused(&|net| net.buses.vn_kv = vec![110.0, 10.0, 10.0, 10.0, 6.0]);
        assert!(text.contains("low-voltage side is not at"), "{text}");
        let text = refused(&|net| net.trafos.pt_percent = vec![100.0]);
        assert!(text.contains("between -100 and 100"), "{text}");

        let second = |net: &mut Network, power_station_trafo: f64, sn_mva: f64, xdss_pu: f64| {
            let t = &mut net.gens;
            *t = filled(Gen {
                index: vec![3, 5],
                bus: vec![4, 1],
                vn_kv: vec![10.5; 2],
                sn_mva: vec![100.0, sn_mva],
                xdss_pu: vec![0.16, xdss_pu],
                rdss_ohm: vec![0.0; 2],
                cos_phi: vec![0.8; 2],
                power_station_trafo: vec![7.0, power_station_trafo],
                ..Gen::default()
            });
        };
        let text = refused(&|net| second(net, f64::NAN, 50.0, 0.16));
        assert!(text.starts_with("gen[5]: does not name"), "{text}");
        let text = refused(&|net| second(net, 7.0, 50.0, 0.2));
        assert!(text.contains("no factor in common"), "{text}");
        // the factors go by values per unit of the rating: unequal ratings do not matter
        let mut net = station();
        second(&mut net, 7.0, 50.0, 0.16);
        let pair = found(&net, true).unwrap();
        assert_eq!((pair.len(), pair[0].generators.len()), (1, 2));
    }
}

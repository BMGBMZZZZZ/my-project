//! From buses, switches and what is in service to the rows of the problem.
//!
//! The rules are pandapower's:
//!
//! - Buses joined by closed bus-bus switches are one row.
//! - An open switch between a bus and a line or a transformer leaves that
//!   end open: the branch stays, energised from its other end, and the open
//!   end gets a row of its own. Open at both ends, it is out.
//! - A line between a bus in service and one out of service stays in the
//!   same way; a transformer in that position is out. A three-winding
//!   transformer loses the side at a bus out of service and keeps the
//!   others.
//! - What no branch joins to a reference bus is not supplied and takes no
//!   part: its buses have no voltage, its elements no power.

use std::collections::{HashMap, HashSet};

use perunit_model::{ElementRef, Kind, Network, Table};

use crate::{CompileError, Dropped};

/// The two ends of a line or a transformer.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub(crate) struct Ends {
    /// The row at the from-side (high-voltage side) and at the to-side, for
    /// an end that has one. A branch that is part of the problem has both.
    pub rows: [Option<usize>; 2],
    /// Whether the branch is part of the problem.
    pub kept: bool,
    /// Why not, if not.
    pub dropped: Option<Dropped>,
}

#[derive(Debug, Default)]
pub(crate) struct Topology {
    /// The row of every bus that takes part. Buses joined by closed
    /// switches share a row.
    pub row_of_bus: HashMap<i64, usize>,
    /// A bus behind every row: for a row of buses, the first of them in
    /// table order; for an open end, the bus that end is at.
    pub bus_of_row: Vec<i64>,
    /// Number of rows that are not buses: open ends of branches, star
    /// points of three-winding transformers, the voltage sources of
    /// extended wards. They are the last rows.
    pub internal_rows: usize,
    /// Buses in service that are not supplied, each with the number of its
    /// part of the network.
    pub unsupplied: HashMap<i64, usize>,
    /// The ends of every line and of every transformer, by table position.
    pub lines: Vec<Ends>,
    pub trafos: Vec<Ends>,
    pub impedances: Vec<Ends>,
    /// For every closed switch with an impedance that takes part: the rows
    /// of its two buses.
    pub switches: Vec<Option<(usize, usize)>>,
    /// For every three-winding transformer that takes part: the rows of its
    /// three sides, for those whose bus is in service (an open side has one
    /// of its own), and of its star point. Otherwise why it does not.
    pub trafo3ws: Vec<Result<Star, Dropped>>,
    /// For every three-winding transformer the rows of the buses at its
    /// sides, for those that no open switch parts from it.
    pub beside_trafo3ws: Vec<[Option<usize>; 3]>,
    /// For every extended ward that takes part: the rows of its bus and of
    /// its voltage source.
    pub xwards: Vec<Result<[usize; 2], Dropped>>,
}

/// A three-winding transformer that takes part: the rows of its three
/// sides, for those whose bus is in service, and the row of its star point.
pub(crate) type Star = ([Option<usize>; 3], usize);

/// An element with a node of its own, before rows are assigned: the nodes of
/// its buses that are in service, and its own.
type WithNode = (Vec<Option<usize>>, usize);

/// A branch before rows are assigned: the node at either end, and why the
/// branch takes no part, if it does not.
type Placed = ([Option<usize>; 2], Option<Dropped>);

/// A node before rows are assigned: a group of buses or an open end.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum End {
    Group(usize),
    /// Open: by a switch, or (lines only) because the bus is out of service.
    Open,
    /// The bus is out of service and the branch does not stay.
    Gone,
}

/// Which of `0..n` belong together.
pub(crate) struct UnionFind(Vec<usize>);

impl UnionFind {
    pub(crate) fn new(n: usize) -> Self {
        Self((0..n).collect())
    }

    /// The smallest member of the group of `x`.
    pub(crate) fn find(&mut self, mut x: usize) -> usize {
        while self.0[x] != x {
            self.0[x] = self.0[self.0[x]];
            x = self.0[x];
        }
        x
    }

    pub(crate) fn union(&mut self, a: usize, b: usize) {
        let (a, b) = (self.find(a), self.find(b));
        // the smaller position stays the root, so that a group is named
        // after its first bus in table order
        self.0[a.max(b)] = a.min(b);
    }
}

/// For every row the most sources that one part of the network holds without
/// that row: what the branches still join when it is taken out. The sources
/// at the row itself, of which `sources` has the number, are in no part.
///
/// One pass: a depth-first search finds the parts that a row alone joins to
/// the rest (Hopcroft and Tarjan, Communications of the ACM 16, 1973,
/// 372-378).
pub(crate) fn sources_behind(
    sources: &[usize],
    branches: impl Iterator<Item = (usize, usize)>,
) -> Vec<usize> {
    const NOT_YET: usize = usize::MAX;
    let n = sources.len();
    let mut neighbours = vec![Vec::new(); n];
    for (a, b) in branches {
        neighbours[a].push(b);
        neighbours[b].push(a);
    }
    // when the search came to a row, and the earliest row that it or one
    // reached from it has a branch to
    let (mut came, mut earliest) = (vec![NOT_YET; n], vec![0; n]);
    // the sources at a row and at those reached from it, and of these the
    // ones in parts that the row alone joins to the rest
    let (mut below, mut parted) = (sources.to_vec(), vec![0; n]);
    let mut most = vec![0; n];
    let mut clock = 0;
    for start in 0..n {
        if came[start] != NOT_YET {
            continue;
        }
        // the rows of this part of the network, and the way to the present
        // one, each with the next of its neighbours to look at
        let (mut part, mut way) = (Vec::new(), Vec::new());
        let mut arrive = |row: usize, came: &mut [usize], earliest: &mut [usize]| {
            (came[row], earliest[row]) = (clock, clock);
            clock += 1;
            part.push(row);
        };
        arrive(start, &mut came, &mut earliest);
        way.push((start, 0));
        while let Some((row, next)) = way.last_mut() {
            let row = *row;
            if let Some(&other) = neighbours[row].get(*next) {
                *next += 1;
                if came[other] == NOT_YET {
                    arrive(other, &mut came, &mut earliest);
                    way.push((other, 0));
                } else {
                    earliest[row] = earliest[row].min(came[other]);
                }
                continue;
            }
            way.pop();
            if let Some(&(above, _)) = way.last() {
                earliest[above] = earliest[above].min(earliest[row]);
                below[above] += below[row];
                if earliest[row] >= came[above] {
                    parted[above] += below[row];
                    most[above] = most[above].max(below[row]);
                }
            }
        }
        for row in part {
            let rest = below[start] - sources[row] - parted[row];
            most[row] = most[row].max(rest);
        }
    }
    most
}

pub(crate) fn topology(
    net: &Network,
    every_generator_supplies: bool,
) -> Result<Topology, CompileError> {
    let buses = &net.buses;
    let position_of: HashMap<i64, usize> = buses
        .index
        .iter()
        .enumerate()
        .map(|(position, &bus)| (bus, position))
        .collect();
    let position = |element: ElementRef, column: &'static str, bus: i64| {
        position_of
            .get(&bus)
            .copied()
            .ok_or(CompileError::MissingBus {
                element,
                column,
                bus,
            })
    };

    // Closed bus-bus switches join buses; open switches at branch ends are noted.
    let mut groups = UnionFind::new(buses.len());
    let mut open_at: HashSet<(&'static str, i64, i64)> = HashSet::new(); // (kind, element, bus)
    // for a three-winding transformer and a bus: how many switches there are
    // and which of them are open
    let mut at_trafo3ws: HashMap<(i64, i64), (usize, Vec<ElementRef>)> = HashMap::new();
    let mut with_impedance: Vec<(usize, usize, usize)> = Vec::new(); // (switch, position of either bus)
    let ends_of = |index: &[i64], from: &[i64], to: &[i64]| -> HashMap<i64, [i64; 2]> {
        (0..index.len())
            .map(|i| (index[i], [from[i], to[i]]))
            .collect()
    };
    let ends_of_lines = ends_of(&net.lines.index, &net.lines.from_bus, &net.lines.to_bus);
    let ends_of_trafos = ends_of(&net.trafos.index, &net.trafos.hv_bus, &net.trafos.lv_bus);
    let ends_of_trafo3ws: HashMap<i64, [i64; 3]> = {
        let t = &net.trafo3ws;
        (0..t.len())
            .map(|i| (t.index[i], [t.hv_bus[i], t.mv_bus[i], t.lv_bus[i]]))
            .collect()
    };
    let switches = &net.switches;
    for i in 0..switches.len() {
        let element = ElementRef::new(Kind::Switch, switches.index[i]);
        let at = position(element, "bus", switches.bus[i])?;
        let closed = switches.closed[i];
        match switches.et[i].as_deref() {
            Some("b") => {
                let other = position(element, "element", switches.element[i])?;
                // With an impedance the switch is a branch between its
                // buses; without one it joins them. One that is not given
                // says neither: pandapower joins or parts them, depending
                // on whether numba is installed.
                if closed && !switches.z_ohm[i].is_finite() {
                    return Err(CompileError::MissingValue {
                        element,
                        column: "z_ohm",
                    });
                }
                if closed && switches.z_ohm[i] > 0.0 {
                    with_impedance.push((i, at, other));
                } else if closed && buses.in_service[at] && buses.in_service[other] {
                    if buses.vn_kv[at] != buses.vn_kv[other] {
                        return Err(CompileError::BadValue {
                            element,
                            column: "element",
                            problem: "joins two buses of different nominal voltage",
                        });
                    }
                    groups.union(at, other);
                }
            }
            Some(kind @ ("l" | "t" | "t3")) => {
                // A switch that refers to no branch, or sits at a bus that
                // is not an end of its branch, would otherwise do nothing.
                let index = &switches.element[i];
                let (kind, ends, problem) = match kind {
                    "l" => (
                        "l",
                        ends_of_lines.get(index).map(|ends| ends.as_slice()),
                        "is not the index of a line",
                    ),
                    "t" => (
                        "t",
                        ends_of_trafos.get(index).map(|ends| ends.as_slice()),
                        "is not the index of a transformer",
                    ),
                    _ => (
                        "t3",
                        ends_of_trafo3ws.get(index).map(|ends| ends.as_slice()),
                        "is not the index of a three-winding transformer",
                    ),
                };
                let Some(ends) = ends else {
                    return Err(CompileError::BadValue {
                        element,
                        column: "element",
                        problem,
                    });
                };
                if !ends.contains(&switches.bus[i]) {
                    return Err(CompileError::BadValue {
                        element,
                        column: "bus",
                        problem: "is not a bus of the line or transformer the switch belongs to",
                    });
                }
                if !closed {
                    open_at.insert((kind, switches.element[i], switches.bus[i]));
                }
                if kind == "t3" {
                    let at = (switches.element[i], switches.bus[i]);
                    let (count, open) = at_trafo3ws.entry(at).or_default();
                    *count += 1;
                    open.extend((!closed).then_some(element));
                }
            }
            _ => {
                return Err(CompileError::BadValue {
                    element,
                    column: "et",
                    problem: "has to be \"b\", \"l\", \"t\" or \"t3\"",
                });
            }
        }
    }

    // A switch names its transformer and a bus. Where two windings are at that
    // bus it does not say which of them it parts, unless all of them are.
    let t = &net.trafo3ws;
    for i in (0..t.len()).filter(|&i| t.in_service[i]) {
        let ends = [t.hv_bus[i], t.mv_bus[i], t.lv_bus[i]];
        for bus in [ends[0], ends[1]] {
            let windings = ends.iter().filter(|&&end| end == bus).count();
            // at a bus out of service all of them are without a voltage
            let live = position_of.get(&bus).is_some_and(|&p| buses.in_service[p]);
            let at = at_trafo3ws.get(&(t.index[i], bus)).filter(|_| live);
            let Some((count, open)) = at else {
                continue;
            };
            let all = open.len() == *count && open.len() >= windings;
            if windings > 1 && !open.is_empty() && !all {
                return Err(CompileError::BadValue {
                    element: open[0],
                    column: "bus",
                    problem: "is one that two windings of the transformer share, and no column says which of them the switch parts: give each winding a bus of its own and join the two with a switch between buses",
                });
            }
        }
    }

    // Nodes: one per group of buses in service, then one per open end.
    let mut node_of_position: Vec<Option<usize>> = vec![None; buses.len()];
    let mut first_bus_of_node: Vec<i64> = Vec::new();
    for p in 0..buses.len() {
        if !buses.in_service[p] {
            continue;
        }
        let root = groups.find(p);
        let node = match node_of_position[root] {
            Some(node) => node,
            None => {
                first_bus_of_node.push(buses.index[root]);
                first_bus_of_node.len() - 1
            }
        };
        node_of_position[root] = Some(node);
        node_of_position[p] = Some(node);
    }
    let n_groups = first_bus_of_node.len();

    let mut edges: Vec<(usize, usize)> = Vec::new();
    let mut branches = |kind: Kind,
                        letter: &'static str,
                        index: &[i64],
                        from: &[i64],
                        to: &[i64],
                        in_service: &[bool],
                        columns: [&'static str; 2],
                        stays_at_a_bus_out_of_service: bool|
     -> Result<Vec<Placed>, CompileError> {
        let mut out = Vec::with_capacity(index.len());
        for i in 0..index.len() {
            let element = ElementRef::new(kind, index[i]);
            let mut ends = [End::Gone; 2];
            for (side, bus) in [from[i], to[i]].into_iter().enumerate() {
                let p = position(element, columns[side], bus)?;
                ends[side] = if open_at.contains(&(letter, index[i], bus)) {
                    End::Open
                } else {
                    match node_of_position[p] {
                        Some(node) => End::Group(node),
                        None if stays_at_a_bus_out_of_service => End::Open,
                        None => End::Gone,
                    }
                };
            }
            let dropped = if !in_service[i] {
                Some(Dropped::OutOfService)
            } else if ends.contains(&End::Gone) {
                Some(Dropped::BusOutOfService)
            } else if ends == [End::Open; 2] {
                // open at both ends, by switches or by buses out of service
                let by_switch = open_at.contains(&(letter, index[i], from[i]))
                    || open_at.contains(&(letter, index[i], to[i]));
                Some(if by_switch {
                    Dropped::Open
                } else {
                    Dropped::BusOutOfService
                })
            } else {
                None
            };
            // An end that is a bus keeps its node; an open end gets one only
            // if the branch stays.
            let mut nodes = [None; 2];
            for side in 0..2 {
                nodes[side] = match ends[side] {
                    End::Group(node) => Some(node),
                    End::Open if dropped.is_none() => {
                        first_bus_of_node.push([from[i], to[i]][side]);
                        Some(first_bus_of_node.len() - 1)
                    }
                    _ => None,
                };
            }
            if dropped.is_none() {
                edges.push((nodes[0].expect("an end"), nodes[1].expect("an end")));
            }
            out.push((nodes, dropped));
        }
        Ok(out)
    };
    let lines = branches(
        Kind::Line,
        "l",
        &net.lines.index,
        &net.lines.from_bus,
        &net.lines.to_bus,
        &net.lines.in_service,
        ["from_bus", "to_bus"],
        true,
    )?;
    let trafos = branches(
        Kind::Trafo,
        "t",
        &net.trafos.index,
        &net.trafos.hv_bus,
        &net.trafos.lv_bus,
        &net.trafos.in_service,
        ["hv_bus", "lv_bus"],
        false,
    )?;
    let impedances = branches(
        Kind::Impedance,
        "i",
        &net.impedances.index,
        &net.impedances.from_bus,
        &net.impedances.to_bus,
        &net.impedances.in_service,
        ["from_bus", "to_bus"],
        false,
    )?;

    // Elements with a node of their own: the star point of a three-winding
    // transformer, the voltage source of an extended ward.
    let mut with_node = |element: ElementRef,
                         letter: &'static str,
                         buses: &[(&'static str, i64)],
                         in_service: bool|
     -> Result<Result<WithNode, Dropped>, CompileError> {
        let mut ends = Vec::with_capacity(buses.len());
        for &(column, bus) in buses {
            let p = position(element, column, bus)?;
            ends.push(if open_at.contains(&(letter, element.index, bus)) {
                End::Open
            } else {
                node_of_position[p].map_or(End::Gone, End::Group)
            });
        }
        if !in_service {
            return Ok(Err(Dropped::OutOfService));
        }
        // A side at a bus out of service is left out, an open one ends in a
        // row of its own; the others stay, if there are any.
        if !ends.iter().any(|end| matches!(end, End::Group(_))) {
            return Ok(Err(if ends.contains(&End::Open) {
                Dropped::Open
            } else {
                Dropped::BusOutOfService
            }));
        }
        let mut nodes = Vec::with_capacity(buses.len());
        for (end, &(_, bus)) in ends.iter().zip(buses) {
            nodes.push(match *end {
                End::Group(node) => Some(node),
                End::Open => {
                    first_bus_of_node.push(bus);
                    Some(first_bus_of_node.len() - 1)
                }
                End::Gone => None,
            });
        }
        first_bus_of_node.push(buses[0].1);
        let own = first_bus_of_node.len() - 1;
        for &node in nodes.iter().flatten() {
            edges.push((node, own));
        }
        Ok(Ok((nodes, own)))
    };
    let mut trafo3ws = Vec::with_capacity(net.trafo3ws.len());
    for i in 0..net.trafo3ws.len() {
        let t = &net.trafo3ws;
        trafo3ws.push(with_node(
            ElementRef::new(Kind::Trafo3w, t.index[i]),
            "t3",
            &[
                ("hv_bus", t.hv_bus[i]),
                ("mv_bus", t.mv_bus[i]),
                ("lv_bus", t.lv_bus[i]),
            ],
            t.in_service[i],
        )?);
    }
    let mut xwards = Vec::with_capacity(net.xwards.len());
    for i in 0..net.xwards.len() {
        xwards.push(with_node(
            ElementRef::new(Kind::Xward, net.xwards.index[i]),
            "x",
            &[("bus", net.xwards.bus[i])],
            net.xwards.in_service[i],
        )?);
    }
    // Closed switches with an impedance, between buses in service.
    let mut switch_nodes = vec![None; net.switches.len()];
    for (i, at, other) in with_impedance {
        if let (Some(a), Some(b)) = (node_of_position[at], node_of_position[other]) {
            edges.push((a, b));
            switch_nodes[i] = Some((a, b));
        }
    }
    let n_nodes = first_bus_of_node.len();

    // What is joined to a reference: an external grid or a slack generator in service.
    let mut reached = vec![false; n_nodes];
    let mut reference = |element: ElementRef, bus: i64| -> Result<(), CompileError> {
        if let Some(node) = node_of_position[position(element, "bus", bus)?] {
            reached[node] = true;
        }
        Ok(())
    };
    for i in 0..net.ext_grids.len() {
        if net.ext_grids.in_service[i] {
            reference(
                ElementRef::new(Kind::ExtGrid, net.ext_grids.index[i]),
                net.ext_grids.bus[i],
            )?;
        }
    }
    for i in 0..net.gens.len() {
        // For a fault every generator is a source, not only a slack one.
        if net.gens.in_service[i] && (net.gens.slack[i] || every_generator_supplies) {
            reference(
                ElementRef::new(Kind::Gen, net.gens.index[i]),
                net.gens.bus[i],
            )?;
        }
    }
    let mut neighbours = vec![Vec::new(); n_nodes];
    for &(a, b) in &edges {
        neighbours[a].push(b);
        neighbours[b].push(a);
    }
    let mut queue: Vec<usize> = (0..n_nodes).filter(|&node| reached[node]).collect();
    while let Some(node) = queue.pop() {
        for &next in &neighbours[node] {
            if !reached[next] {
                reached[next] = true;
                queue.push(next);
            }
        }
    }

    // The parts that nothing supplies, numbered.
    let mut part_of_node: Vec<Option<usize>> = vec![None; n_nodes];
    let mut n_parts = 0;
    for start in 0..n_nodes {
        if reached[start] || part_of_node[start].is_some() {
            continue;
        }
        part_of_node[start] = Some(n_parts);
        queue.push(start);
        while let Some(node) = queue.pop() {
            for &next in &neighbours[node] {
                if part_of_node[next].is_none() {
                    part_of_node[next] = Some(n_parts);
                    queue.push(next);
                }
            }
        }
        n_parts += 1;
    }

    // Rows: the nodes that are supplied, groups first.
    let mut row_of_node = vec![None; n_nodes];
    let mut out = Topology::default();
    for node in 0..n_nodes {
        if reached[node] {
            row_of_node[node] = Some(out.bus_of_row.len());
            out.bus_of_row.push(first_bus_of_node[node]);
            if node >= n_groups {
                out.internal_rows += 1;
            }
        }
    }
    for p in 0..buses.len() {
        if let Some(node) = node_of_position[p] {
            match row_of_node[node] {
                Some(row) => {
                    out.row_of_bus.insert(buses.index[p], row);
                }
                None => {
                    let part = part_of_node[node].expect("a node that is not supplied has a part");
                    out.unsupplied.insert(buses.index[p], part);
                }
            }
        }
    }
    let finish = |branches: Vec<Placed>| -> Vec<Ends> {
        branches
            .into_iter()
            .map(|(nodes, dropped)| {
                let rows = nodes.map(|node| node.and_then(|node| row_of_node[node]));
                let kept = dropped.is_none() && rows[0].is_some() && rows[1].is_some();
                Ends {
                    rows: if dropped.is_none() && !kept {
                        [None; 2]
                    } else {
                        rows
                    },
                    kept,
                    dropped: dropped.or((!kept).then_some(Dropped::Unsupplied)),
                }
            })
            .collect()
    };
    out.switches = switch_nodes
        .into_iter()
        .map(|nodes| nodes.and_then(|(a, b)| Some((row_of_node[a]?, row_of_node[b]?))))
        .collect();
    out.lines = finish(lines);
    out.trafos = finish(trafos);
    out.impedances = finish(impedances);
    // An element with a node of its own is supplied as a whole or not at all.
    let rows_of = |placed: Result<WithNode, Dropped>| {
        let (nodes, own) = placed?;
        let own = row_of_node[own].ok_or(Dropped::Unsupplied)?;
        let rows: Vec<Option<usize>> = nodes
            .into_iter()
            .map(|node| node.and_then(|node| row_of_node[node]))
            .collect();
        Ok::<_, Dropped>((rows, own))
    };
    out.trafo3ws = trafo3ws
        .into_iter()
        .map(|placed| rows_of(placed).map(|(rows, star)| ([rows[0], rows[1], rows[2]], star)))
        .collect();
    let t = &net.trafo3ws;
    out.beside_trafo3ws = (0..t.len())
        .map(|i| {
            [t.hv_bus[i], t.mv_bus[i], t.lv_bus[i]].map(|bus| {
                let row = out.row_of_bus.get(&bus).copied();
                row.filter(|_| !open_at.contains(&("t3", t.index[i], bus)))
            })
        })
        .collect();
    out.xwards = xwards
        .into_iter()
        .map(|placed| {
            let (rows, source) = rows_of(placed)?;
            Ok([rows[0].ok_or(Dropped::BusOutOfService)?, source])
        })
        .collect();
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The same by its definition: the network without the row, piece by piece.
    fn row_by_row(sources: &[usize], branches: &[(usize, usize)]) -> Vec<usize> {
        let n = sources.len();
        let without = |out: usize| {
            let mut parts = UnionFind::new(n);
            for &(a, b) in branches {
                if a != out && b != out {
                    parts.union(a, b);
                }
            }
            let mut held = vec![0; n];
            for row in (0..n).filter(|&row| row != out) {
                held[parts.find(row)] += sources[row];
            }
            held.into_iter().max().unwrap_or(0)
        };
        // only the part of the network that the row is in counts
        let mut whole = UnionFind::new(n);
        for &(a, b) in branches {
            whole.union(a, b);
        }
        let part: Vec<usize> = (0..n).map(|row| whole.find(row)).collect();
        (0..n)
            .map(|out| {
                let of_others: Vec<usize> = (0..n)
                    .map(|row| {
                        if part[row] == part[out] {
                            sources[row]
                        } else {
                            0
                        }
                    })
                    .collect();
                if of_others == sources {
                    without(out)
                } else {
                    row_by_row(&of_others, branches)[out]
                }
            })
            .collect()
    }

    #[test]
    fn what_a_network_holds_without_one_of_its_rows() {
        // a chain 0-1-2 with a loop 2-3-4 behind it, and a part of its own
        let branches = [(0, 1), (1, 2), (2, 3), (3, 4), (4, 2), (5, 6)];
        let sources = [1, 2, 0, 1, 1, 4, 1];
        // without row 1 the part {2, 3, 4} holds two; without row 2 the parts
        // are {0, 1} with three and {3, 4} with two
        assert_eq!(
            sources_behind(&sources, branches.into_iter()),
            [4, 2, 3, 4, 4, 1, 4]
        );
        assert_eq!(sources_behind(&[3], std::iter::empty()), [0]);
        // a branch between a row and itself, and two in parallel, part nothing
        assert_eq!(
            sources_behind(&[1, 1, 1], [(0, 0), (0, 1), (1, 0), (1, 2)].into_iter()),
            [2, 1, 2]
        );
    }

    #[test]
    fn one_pass_finds_what_taking_out_every_row_finds() {
        let mut state = 11u64;
        let mut below = |n: usize| {
            state = state
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            ((state >> 33) as usize) % n
        };
        let mut parts = 0;
        for _ in 0..300 {
            let n = 1 + below(14);
            let sources: Vec<usize> = (0..n).map(|_| below(3)).collect();
            let branches: Vec<(usize, usize)> =
                (0..below(2 * n)).map(|_| (below(n), below(n))).collect();
            let found = sources_behind(&sources, branches.iter().copied());
            assert_eq!(found, row_by_row(&sources, &branches), "{branches:?}");
            parts += usize::from(found.iter().min() != found.iter().max());
        }
        assert!(parts > 100, "{parts}");
    }
}

//! The compile layer of perunit: from components to numbers.
//!
//! [`compile`] turns the tables of a [`Network`] into a
//! [`PfProblem`]: per-unit element models aligned
//! with pandapower's conventions, the bus admittance matrix, the scheduled
//! injections and the setpoints. Alongside it returns what leads back from
//! every row and branch of the numeric problem to the elements that produced
//! it ([`Provenance`], [`Branch`]).
//!
//! What is covered today: buses, switches, lines, two- and three-winding
//! transformers with tap changers that change the ratio, the angle or both,
//! by steps or from a characteristic table, impedances, loads with shares
//! of constant power, current and impedance, static generators, storages,
//! motors, generators, external grids, DC lines, shunts, wards and extended
//! wards. Buses joined by closed switches are one row; an open switch
//! leaves an end of a branch open; what no branch joins to a reference bus
//! takes no part, as in pandapower. Reactive limits are enforced by the
//! controller layer. A closed switch with an impedance is a branch. Not
//! yet: a tap changer at a star point, capability curves, FACTS devices.
//! What is not covered and would change the result is an error that names
//! the element, never a silent omission.
//!
//! For short circuits by IEC 60909-0, [`short_circuit`] turns the same
//! tables into the network a fault sees, with the voltage and correction
//! factors of the standard, [`sequence`] adds the negative- and the
//! zero-sequence network, and [`sequence_results`] writes what flows in the
//! three lines. [`superposition`] takes the network at the operating point
//! that a power flow found, with converters whose current is limited.
//!
//! Contract: depends on `perunit-model` and `perunit-numeric`. It knows
//! nothing about solvers, and solvers know nothing about components. The
//! start vector it writes is a flat one (setpoint magnitudes, and the angles
//! the references and the phase shifts give without any flow);
//! [`Compiled::start_problem`] hands the solve layer what it needs to compute
//! the start pandapower calls `init="dc"`.

pub mod breaking;
mod caveat;
mod dc_results;
mod decay;
pub mod earthing;
mod elements;
mod error;
mod lookup;
mod loops;
pub mod models;
mod one_loop;
mod operated;
mod results;
pub mod scalar;
pub mod sequence;
pub mod sequence_results;
mod shares;
pub mod short_circuit;
pub mod superposition;
mod topology;
mod units;
mod without_load;

pub use caveat::{Beyond, Caveat, Instead, LimitsKept, Places, StatesOfFault, WithoutValue};
pub use dc_results::dc_results;
pub use elements::Branch;
pub use error::CompileError;
pub use operated::{BranchesAtRows, Operated};
pub use results::{RESULT_TABLES, ResultTable, Results, results};

use std::collections::{HashMap, HashSet, VecDeque};
use std::f64::consts::TAU;

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{BusType, Complex64, CscMatrix, DcProblem, DecoupledMatrices, PfProblem};

/// Why an element of the network is not part of the numeric problem.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Dropped {
    /// The element is out of service.
    OutOfService,
    /// A bus the element is connected to is out of service.
    BusOutOfService,
    /// Switches at both ends of the line or transformer are open.
    Open,
    /// No line or transformer in service joins the element to a reference
    /// bus: an external grid or a slack generator.
    Unsupplied,
}

/// The way back from the numeric problem to the network.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Provenance {
    /// A bus behind every row of the problem. The first rows are the buses
    /// that take part, in table order; buses joined by closed switches share
    /// a row, named after the first of them. The last
    /// [`internal_rows`](Self::internal_rows) rows are not buses: the open
    /// end of a branch, the star point of a three-winding transformer, the
    /// voltage source of an extended ward. They carry the label of the bus
    /// they belong to, and [`row_of_bus`](Self::row_of_bus) does not lead to
    /// them.
    pub bus_of_row: Vec<i64>,
    /// Number of rows that are not buses.
    pub internal_rows: usize,
    row_of_bus: HashMap<i64, usize>,
    /// The elements that inject, consume or control at every row: loads,
    /// generators, external grids, shunts.
    pub at_row: Vec<Vec<ElementRef>>,
    /// The elements that were left out, and why.
    pub dropped: Vec<(ElementRef, Dropped)>,
}

impl Provenance {
    /// The row of the problem that stands for the bus with this label, or
    /// `None` if the bus is not part of the problem.
    pub fn row_of_bus(&self, bus: i64) -> Option<usize> {
        self.row_of_bus.get(&bus).copied()
    }

    /// The rows of these buses, each once, in ascending order. Buses that
    /// take no part (out of service, not supplied) have none.
    pub fn rows_of(&self, buses: &[i64]) -> Vec<usize> {
        let mut rows: Vec<usize> = buses
            .iter()
            .filter_map(|&bus| self.row_of_bus(bus))
            .collect();
        rows.sort_unstable();
        rows.dedup();
        rows
    }

    /// What a row is called in a message: `bus 7`, or for a row that is not
    /// a bus what it is of the element it belongs to.
    pub(crate) fn name_of_row(&self, row: usize, branches: &[Branch]) -> String {
        let bus = self.bus_of_row[row];
        if row < self.bus_of_row.len() - self.internal_rows {
            return format!("bus {bus}");
        }
        let at_row = |branch: &&Branch| branch.from == row || branch.to == row;
        let mut at_row = branches.iter().filter(at_row).map(|branch| branch.element);
        match (at_row.next(), at_row.next()) {
            (Some(element), _) if element.kind == Kind::Xward => {
                format!("the voltage source of {element}")
            }
            (Some(element), Some(_)) => format!("the star point of {element}"),
            (Some(element), None) => format!("the open end of {element}"),
            (None, _) => format!("a point at bus {bus}"),
        }
    }
}

/// A network, compiled.
#[derive(Debug, Clone, PartialEq)]
pub struct Compiled {
    /// The numeric problem, with a flat start vector: magnitudes at the
    /// setpoints, 1 where there is none, and every angle that of the nearest
    /// reference, turned by the phase shifts of the transformers on the way.
    pub problem: PfProblem,
    /// Every line and transformer of the problem as a two-port between two rows.
    pub branches: Vec<Branch>,
    /// Which elements are behind which row.
    pub provenance: Provenance,
    /// Conductance to earth of the shunt elements at every row, per-unit.
    shunt_conductance: Vec<f64>,
    /// The ends of every line and transformer, by table position.
    pub(crate) line_ends: Vec<topology::Ends>,
    pub(crate) trafo_ends: Vec<topology::Ends>,
    pub(crate) impedance_ends: Vec<topology::Ends>,
    /// For every three-winding transformer that takes part: the positions in
    /// `branches` of its branches to the sides that are in service, and the
    /// row of its star point.
    pub(crate) trafo3w_parts: Vec<Option<([Option<usize>; 3], usize)>>,
    /// The rows of the buses at its sides, for those that no open switch
    /// parts from it, whether it takes part or not.
    pub(crate) beside_trafo3ws: Vec<[Option<usize>; 3]>,
    /// For every extended ward that takes part: the row of its voltage source.
    pub(crate) xward_sources: Vec<Option<usize>>,
    /// Buses in service that are not supplied.
    pub(crate) unsupplied: HashMap<i64, usize>,
    /// With [`LoadShares::PerBus`], for every row whose loads follow the
    /// voltage: everything of constant power there at rated voltage, and the
    /// admittance its constant-impedance share became, per unit.
    pub(crate) rated_demand: Vec<Option<(Complex64, Complex64)>>,
    /// Whether the problem was compiled with reactive limits enforced.
    pub(crate) enforce_q_limits: bool,
    /// Phase shifts that do not add up around a loop.
    pub(crate) unequal_shifts: Option<UnequalShifts>,
    /// What is worth a word about single elements.
    pub(crate) notes: Vec<(ElementRef, elements::Note)>,
    /// The two-winding transformers with one bus out of service.
    pub(crate) hanging: Vec<elements::Hanging>,
}

impl Compiled {
    /// The DC power flow: angles from branch reactances, off-nominal ratios,
    /// phase shifts and active powers. A branch without reactance is an
    /// error, because the result divides by it.
    pub fn dc_problem(&self) -> Result<DcProblem, CompileError> {
        for branch in &self.branches {
            if branch.x == 0.0 {
                return Err(CompileError::ZeroReactance {
                    element: branch.element,
                    method: "a DC power flow",
                });
            }
        }
        Ok(self.angle_problem(1.0, &|branch| 1.0 / (branch.x * branch.ratio)))
    }

    /// The DC power flow whose solution is the start vector pandapower calls
    /// `init="dc"` ([`set_start_angles`](Self::set_start_angles)), with all
    /// scheduled injections at `level`: 1 for the problem as it is, 0 for the
    /// network without injections, the start of a continuation in the load
    /// level.
    ///
    /// It is [`dc_problem`](Self::dc_problem) except where that is an error:
    /// for a branch without reactance the magnitude of its impedance stands
    /// in. A cable whose data sheet gives a resistance only is one, and a
    /// start needs angles that are about right. One with 1e-18 ohm, as a
    /// conversion of units may leave them, has none either.
    pub fn start_problem(&self, level: f64) -> DcProblem {
        self.angle_problem(level, &|branch| {
            let (reactance, y) = (branch.x * branch.ratio, branch.y[1].norm());
            if reactance.abs() * y < 1e-9 {
                y
            } else {
                1.0 / reactance
            }
        })
    }

    /// The angles of a network whose branches have these `susceptances`.
    fn angle_problem(&self, level: f64, susceptance: &dyn Fn(&Branch) -> f64) -> DcProblem {
        let n = self.problem.n_bus();
        let mut triplets = Vec::with_capacity(4 * self.branches.len());
        let mut p: Vec<f64> = (0..n)
            .map(|row| {
                // loads at rated voltage: their constant-current share too
                let per_volt = self.problem.i_sched.get(row).map_or(0.0, |s| s.re);
                level * (self.problem.s_sched[row].re + per_volt) - self.shunt_conductance[row]
            })
            .collect();
        for branch in &self.branches {
            let b = susceptance(branch);
            let (f, t) = (branch.from, branch.to);
            triplets.extend([(f, f, b), (t, t, b), (f, t, -b), (t, f, -b)]);
            // A phase shifter acts like an injection of b * shift at its ends.
            p[f] += b * branch.shift;
            p[t] -= b * branch.shift;
        }
        let reference = (0..n)
            .map(|row| {
                (self.problem.bus_types[row] == BusType::Ref)
                    .then(|| self.problem.v_start[row].arg())
            })
            .collect();
        DcProblem {
            b: CscMatrix::from_triplets(n, n, &triplets),
            p,
            reference,
        }
    }

    /// The branch with the largest admittance of those that lead from a row to
    /// another one. `None` where more goes to earth than through the branches.
    pub fn stiffest_branch_at(&self, row: usize) -> Option<ElementRef> {
        let ybus = &self.problem.ybus;
        let own = ybus.col_range(row).find(|&p| ybus.row_idx()[p] == row);
        let own = own.map_or(0.0, |p| ybus.values()[p].norm());
        let here = (self.branches.iter())
            .filter(|branch| branch.from != branch.to && [branch.from, branch.to].contains(&row))
            .map(|branch| (branch.y[1].norm(), branch.element));
        let through: f64 = here.clone().map(|(y, _)| y).sum();
        let stiffest = here.max_by(|a, b| a.0.total_cmp(&b.0));
        stiffest
            .filter(|_| 2.0 * through > own)
            .map(|(_, element)| element)
    }

    /// The linear problem whose solution is the magnitudes of a start vector
    /// ([`set_start_magnitudes`](Self::set_start_magnitudes)): those the
    /// network has between its voltage setpoints as long as nothing is taken
    /// from it, behind the ratios of its transformers. The setpoints take the
    /// place of the reference angles of a [`DcProblem`].
    ///
    /// The equations of a power flow have more than one solution, and the
    /// start decides which of them Newton's method finds. A generator that
    /// holds 1.05 p.u. ten metres of cable away from a busbar that starts at
    /// 1 p.u. is such a case: the first step has to close that gap over next
    /// to no impedance, and can end with the network behind the transformer
    /// turned by half a turn and 17 times its rated current.
    pub fn magnitude_problem(&self) -> DcProblem {
        let n = self.problem.n_bus();
        let mut triplets = Vec::with_capacity(4 * self.branches.len());
        // a branch from a row to itself holds no voltage between two rows
        for branch in self.branches.iter().filter(|b| b.from != b.to) {
            let (f, t) = (branch.from, branch.to);
            let at_ratio = branch.y[1].norm();
            triplets.extend([
                (f, f, at_ratio / branch.ratio),
                (t, t, at_ratio * branch.ratio),
                (f, t, -at_ratio),
                (t, f, -at_ratio),
            ]);
        }
        let holds = |row: usize| self.problem.bus_types[row] != BusType::Pq;
        DcProblem {
            b: CscMatrix::from_triplets(n, n, &triplets),
            p: vec![0.0; n],
            reference: (0..n)
                .map(|row| holds(row).then(|| self.problem.v_start[row].norm()))
                .collect(),
        }
    }

    /// For every row, the lowest and the highest reactive power, per unit,
    /// that its generators and the ends of DC lines there can feed in
    /// together (`min_q_mvar`, `max_q_mvar`), or `None` for a row without
    /// such machines or without a limit on either side. A machine without a
    /// limit on one side leaves that side of its row open. `net` has to be
    /// the network this was compiled from.
    pub fn reactive_limits(&self, net: &Network) -> Vec<Option<(f64, f64)>> {
        let n = self.problem.n_bus();
        let mut limits: Vec<Option<(f64, f64)>> = vec![None; n];
        let mut add = |bus: i64, in_service: bool, low: f64, high: f64| {
            let Some(row) = self.provenance.row_of_bus(bus).filter(|_| in_service) else {
                return;
            };
            let open = |value: f64, side: f64| {
                if value.is_finite() {
                    value / net.sn_mva
                } else {
                    side
                }
            };
            let (lowest, highest) = limits[row].get_or_insert((0.0, 0.0));
            *lowest += open(low, f64::NEG_INFINITY);
            *highest += open(high, f64::INFINITY);
        };
        for i in 0..net.gens.len() {
            let t = &net.gens;
            add(t.bus[i], t.in_service[i], t.min_q_mvar[i], t.max_q_mvar[i]);
        }
        for i in 0..net.dclines.len() {
            let t = &net.dclines;
            add(
                t.from_bus[i],
                t.in_service[i],
                t.min_q_from_mvar[i],
                t.max_q_from_mvar[i],
            );
            add(
                t.to_bus[i],
                t.in_service[i],
                t.min_q_to_mvar[i],
                t.max_q_to_mvar[i],
            );
        }
        for limit in &mut limits {
            if limit.is_some_and(|(low, high)| low.is_infinite() && high.is_infinite()) {
                *limit = None;
            }
        }
        limits
    }

    /// Whether a static generator at one of these rows, which are in ascending
    /// order, feeds in another reactive power than its `q_mvar`, because
    /// limits are enforced ([`CompileOptions::enforce_q_limits`]). `net` has
    /// to be the network this was compiled from.
    pub fn limits_static_generators(&self, net: &Network, rows: &[usize]) -> bool {
        let t = &net.sgens;
        let is_there = |bus: i64| {
            let row = self.provenance.row_of_bus(bus);
            row.is_some_and(|row| rows.binary_search(&row).is_ok())
        };
        (0..t.len()).any(|i| {
            let element = ElementRef::new(Kind::Sgen, t.index[i]);
            let fed_in = elements::sgen_q(net, i, self.enforce_q_limits, element);
            t.in_service[i] && is_there(t.bus[i]) && fed_in.is_ok_and(|q| q != t.q_mvar[i])
        })
    }

    /// For every row where pandapower's reading of voltage-dependent loads
    /// ([`LoadShares::PerBus`]) applies, the reactive demand that reading
    /// counts against the machines there, per unit: a part that does not
    /// follow the voltage and a part per square of its magnitude. `None`
    /// elsewhere: there the schedule of the problem is what counts. Reactive
    /// limits are tested on this, as the result tables are written with it.
    pub fn counted_reactive_demand(&self) -> Vec<Option<(f64, f64)>> {
        self.rated_demand
            .iter()
            .map(|at_row| at_row.map(|(rated, to_earth)| (rated.im, to_earth.im)))
            .collect()
    }

    /// Tells at which rows the machines are held at a reactive limit, for
    /// [`results`]: the reactive power written for them is what they feed in,
    /// which is the limit. In pandapower's reading of voltage-dependent loads
    /// that is not what the demand at rated voltage would have them feed in,
    /// which is what is written for a machine that holds its voltage.
    pub fn set_held_at_limits(&mut self, rows: &[usize]) {
        for &row in rows {
            self.rated_demand[row] = None;
        }
    }

    /// What a row of the problem is called in a message: `bus 7`, or, for
    /// one that is not a bus, `the open end of line[3]`, `the star point of
    /// trafo3w[0]`, `the voltage source of xward[1]`.
    pub fn name_of_row(&self, row: usize) -> String {
        self.provenance.name_of_row(row, &self.branches)
    }

    /// The bus to look at for a row of the problem: its own, or for a row that
    /// is not a bus one that its element joins it to. That is one whose voltage
    /// the network makes, if there is any, or else that of an external grid;
    /// never one beyond an open switch, which is in another part of the network.
    pub fn bus_beside(&self, row: usize) -> i64 {
        let label_of = |row: usize| self.provenance.bus_of_row[row];
        let buses = self.problem.n_bus() - self.provenance.internal_rows;
        if row < buses {
            return label_of(row);
        }
        let ends = self.branches.iter().map(|branch| (branch.from, branch.to));
        let others = ends.filter_map(|(from, to)| match row {
            _ if row == from => Some(to),
            _ if row == to => Some(from),
            _ => None,
        });
        // the first of those that come first in this order
        let is_given = |other: &usize| self.problem.bus_types[*other] == BusType::Ref;
        let beside = others.filter(|&other| other < buses).min_by_key(is_given);
        label_of(beside.unwrap_or(row))
    }

    /// The two matrices of a fast-decoupled power flow.
    ///
    /// Every branch is taken apart again into its series impedance, the
    /// admittances to earth at its ends, its ratio and its phase shift, and
    /// put together twice with parts left out, as the variant says.
    ///
    /// A branch without reactance is an error: the method finds the active
    /// power of a branch from angles and the reactive power from magnitudes,
    /// and in a mere resistance it is the other way round.
    pub fn decoupled_matrices(
        &self,
        variant: Decoupling,
    ) -> Result<DecoupledMatrices, CompileError> {
        let n = self.problem.n_bus();
        let ybus = &self.problem.ybus;
        // What is at every bus besides the branches: shunts, the constant
        // impedance of loads and wards.
        let mut at_bus: Vec<Complex64> = (0..n)
            .map(|row| {
                ybus.position(row, row)
                    .map_or(Complex64::ZERO, |p| ybus.values()[p])
            })
            .collect();
        for branch in &self.branches {
            at_bus[branch.from] -= branch.y[0];
            at_bus[branch.to] -= branch.y[3];
            if branch.from == branch.to {
                // both ends at one row, beside a closed switch: all of it is there
                at_bus[branch.from] -= branch.y[1] + branch.y[2];
            }
        }
        let mut b_p: Vec<(usize, usize, f64)> = Vec::with_capacity(4 * self.branches.len() + n);
        let mut b_q: Vec<(usize, usize, f64)> = Vec::with_capacity(4 * self.branches.len() + n);
        // a diagonal entry for every bus, so that a bus without branches does not vanish
        for row in 0..n {
            b_p.push((row, row, 0.0));
            b_q.push((row, row, -at_bus[row].im));
        }
        for branch in &self.branches {
            let (f, t) = (branch.from, branch.to);
            // The series admittance as seen in each direction: the two
            // differ for an impedance element with `zft != ztf`.
            let (series, [earth_from, earth_to]) = branch.series_and_earth();
            let reactances = if series[0] == series[1] {
                [branch.x; 2]
            } else {
                series.map(|y| (Complex64::ONE / y).im)
            };
            if reactances.contains(&0.0) {
                return Err(CompileError::ZeroReactance {
                    element: branch.element,
                    method: "the fast-decoupled method",
                });
            }
            let without_resistance = |k: usize| {
                if reactances[k].is_finite() {
                    Complex64::new(0.0, -1.0 / reactances[k])
                } else {
                    series[k]
                }
            };
            let reactance_only = [without_resistance(0), without_resistance(1)];
            // For the angles: no admittances to earth, no ratios; the
            // resistance is left out in the XB variant.
            let for_angles = match variant {
                Decoupling::Xb => reactance_only,
                Decoupling::Bx => series,
            };
            let b = [-for_angles[0].im, -for_angles[1].im];
            b_p.extend([(f, f, b[0]), (t, t, b[1]), (f, t, -b[0]), (t, f, -b[1])]);
            // For the magnitudes: no phase shifts; the resistance is left
            // out in the BX variant.
            let for_magnitudes = match variant {
                Decoupling::Xb => series,
                Decoupling::Bx => reactance_only,
            };
            let ratio = branch.ratio;
            b_q.extend([
                (
                    f,
                    f,
                    -((for_magnitudes[0] + earth_from) / (ratio * ratio)).im,
                ),
                (t, t, -(for_magnitudes[1] + earth_to).im),
                (f, t, (for_magnitudes[0] / ratio).im),
                (t, f, (for_magnitudes[1] / ratio).im),
            ]);
        }
        Ok(DecoupledMatrices {
            b_p: CscMatrix::from_triplets(n, n, &b_p),
            b_q: CscMatrix::from_triplets(n, n, &b_q),
        })
    }

    /// Replaces the angles of the start vector, keeping its magnitudes. A
    /// voltage stays what it is where the angle overflowed, which it does with
    /// loads beyond all measure: there is something to begin with, and to be
    /// told of, all the same.
    ///
    /// # Panics
    ///
    /// Panics if `angles` does not have one entry per bus.
    pub fn set_start_angles(&mut self, angles: &[f64]) {
        assert_eq!(angles.len(), self.problem.n_bus(), "one angle per bus");
        let with_angles = self.problem.v_start.iter_mut().zip(angles);
        for (v, &angle) in with_angles.filter(|(_, angle)| angle.is_finite()) {
            *v = Complex64::from_polar(v.norm(), angle);
        }
    }

    /// Replaces the magnitudes of the start vector at every row that does not
    /// hold its voltage, keeping the angles
    /// ([`magnitude_problem`](Self::magnitude_problem)).
    ///
    /// # Panics
    ///
    /// Panics if `magnitudes` does not have one entry per bus.
    pub fn set_start_magnitudes(&mut self, magnitudes: &[f64]) {
        assert_eq!(magnitudes.len(), self.problem.n_bus(), "one per bus");
        let types = &self.problem.bus_types;
        for (row, v) in self.problem.v_start.iter_mut().enumerate() {
            if types[row] == BusType::Pq {
                *v = Complex64::from_polar(magnitudes[row], v.arg());
            }
        }
    }
}

/// Transformers in one loop, or on one path between two references, whose
/// phase shifts do not add up.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct UnequalShifts {
    /// The transformers on the way.
    pub(crate) elements: Vec<ElementRef>,
    /// The angle that is left, in degrees, between 0 and 180.
    pub(crate) degrees: f64,
}

/// By how much the phase shifts around a loop have to miss each other to be
/// worth a word, in degrees. The angles of vector groups are multiples of
/// 30; the tap changers of phase shifters stay below that, as a rule. Vector
/// groups that miss each other by that much are worth one also where a tap
/// changer, or the angle of a reference, takes something off: as long as
/// less would be left without them.
const UNEQUAL_SHIFTS_DEGREES: f64 = 29.5;

/// The angle of every row as long as no power flows: that of the nearest
/// reference row, turned by the phase shifts of the branches on the way.
/// `v_start` holds the angles of the references; a row that no branch joins
/// to one keeps its own.
///
/// If the shifts around a loop do not add up there is no such state, and the
/// loop with the fewest transformers is the second result.
fn angles_without_flow(
    branches: &[Branch],
    bus_types: &[BusType],
    v_start: &[Complex64],
) -> (Vec<f64>, Option<UnequalShifts>) {
    let n = bus_types.len();
    let mut neighbours: Vec<Vec<(usize, usize, f64)>> = vec![Vec::new(); n];
    for (k, branch) in branches.iter().enumerate() {
        neighbours[branch.from].push((k, branch.to, -1.0));
        neighbours[branch.to].push((k, branch.from, 1.0));
    }
    let of_vector_group = |branch: &Branch| branch.shift - branch.tap_shift;
    let mut angles: Vec<f64> = v_start.iter().map(|v| v.arg()).collect();
    // what the vector groups alone have of it
    let mut of_groups = vec![0.0; n];
    let mut queue: VecDeque<usize> = (0..n).filter(|&r| bus_types[r] == BusType::Ref).collect();
    let mut reached = vec![false; n];
    queue.iter().for_each(|&row| reached[row] = true);
    // the branch and the row that every row was reached by
    let mut before: Vec<Option<(usize, usize)>> = vec![None; n];
    while let Some(row) = queue.pop_front() {
        for &(k, next, sign) in &neighbours[row] {
            if !reached[next] {
                reached[next] = true;
                angles[next] = angles[row] + sign * branches[k].shift;
                of_groups[next] = of_groups[row] + sign * of_vector_group(&branches[k]);
                before[next] = Some((k, row));
                queue.push_back(next);
            }
        }
    }

    // between 0 and 180 degrees
    let size = |angle: f64| {
        let degrees = angle.to_degrees().rem_euclid(360.0);
        degrees.min(360.0 - degrees)
    };
    let worth_a_word = |branch: &Branch| {
        let left = angles[branch.from] - branch.shift - angles[branch.to];
        let of_groups = of_groups[branch.from] - of_vector_group(branch) - of_groups[branch.to];
        let without_them = size(left - of_groups);
        (size(left) > UNEQUAL_SHIFTS_DEGREES
            || size(of_groups) > UNEQUAL_SHIFTS_DEGREES && size(left) > without_them)
            .then(|| size(left))
    };
    let unequal = branches
        .iter()
        .enumerate()
        .filter(|(_, branch)| reached[branch.from] && reached[branch.to])
        .filter_map(|(k, branch)| worth_a_word(branch).map(|degrees| (k, degrees)))
        // one wrong angle shows in every loop it is in
        .take(100)
        .map(|(k, degrees)| {
            // the ways of both ends back to a reference, less what they share
            let mut around = HashSet::from([k]);
            for end in [branches[k].from, branches[k].to] {
                let mut row = end;
                while let Some((branch, previous)) = before[row] {
                    if !around.remove(&branch) {
                        around.insert(branch);
                    }
                    row = previous;
                }
            }
            let mut around: Vec<&Branch> = around.into_iter().map(|b| &branches[b]).collect();
            // angles of references that nothing between them turns were meant
            if around.iter().all(|branch| branch.shift == 0.0) {
                around.clear();
            }
            around.retain(|branch| {
                matches!(branch.element.kind, Kind::Trafo | Kind::Trafo3w)
                    || branch.element.kind == Kind::Impedance && branch.shift != 0.0
            });
            around.sort_unstable_by_key(|branch| (branch.from, branch.to, branch.element.index));
            // a three-winding transformer is two branches of a loop
            let mut elements: Vec<ElementRef> = Vec::with_capacity(around.len());
            for branch in around {
                if !elements.contains(&branch.element) {
                    elements.push(branch.element);
                }
            }
            UnequalShifts { elements, degrees }
        })
        .filter(|unequal| !unequal.elements.is_empty())
        .min_by_key(|unequal| unequal.elements.len());
    (angles, unequal)
}

/// The variants of the fast-decoupled power flow: which of its two matrices
/// leaves the branch resistances out.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decoupling {
    /// Resistances are left out of the matrix for the angles (pandapower's
    /// `"fdxb"`): the usual choice for transmission networks.
    Xb,
    /// Resistances are left out of the matrix for the magnitudes
    /// (`"fdbx"`): better where resistance is large against reactance.
    Bx,
}

/// How the sign of a transformer's `i0_percent` is read.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum NoLoadCurrent {
    /// As pandapower does: the sign is not applied, the magnetising branch is
    /// inductive whatever the sign. For comparing results with pandapower's.
    Magnitude,
    /// A negative value is a capacitance. Networks converted from MATPOWER by
    /// older versions of pandapower carry the line charging of a branch
    /// between two voltage levels this way. The default, decided by the
    /// project lead on 2026-12-01: perunit follows the physics and offers
    /// pandapower's reading as the option.
    #[default]
    Signed,
}

/// To what the shares of a load that follow the voltage (`const_i_*_percent`,
/// `const_z_*_percent`) apply.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum LoadShares {
    /// As pandapower does: per bus. The shares of the loads at a bus are
    /// averaged, each load counting the same whatever its size, and the
    /// average applies to everything of constant power at that bus: loads,
    /// static generators, storages, motors and the constant power of wards.
    /// The same as [`LoadShares::PerLoad`] where a load is alone at its bus.
    /// For comparing results with pandapower's.
    PerBus,
    /// Each load follows the voltage by its own shares, and nothing else
    /// does. The default, decided by the project lead on 2026-11-30: here
    /// perunit follows the physics and offers pandapower's reading as the
    /// option.
    #[default]
    PerLoad,
}

/// Choices in how a network is read.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct CompileOptions {
    /// How the sign of `i0_percent` is read.
    pub no_load_current: NoLoadCurrent,
    /// To what the voltage-dependent shares of loads apply.
    pub load_shares: LoadShares,
    /// Whether reactive limits are enforced. For the compile layer that
    /// means: the reactive power of a static generator is held within its
    /// `min_q_mvar` and `max_q_mvar`, and where generators share a reference
    /// bus with external grids, they are written within their limits.
    /// Holding voltage-controlled buses within limits is the controller
    /// layer's part (`perunit_control::solve_with_reactive_limits`).
    pub enforce_q_limits: bool,
}

impl CompileOptions {
    /// The readings in which results equal pandapower's, where perunit's
    /// defaults follow the physics instead: the sign of a negative
    /// `i0_percent` is not applied, and the voltage-dependent shares of
    /// loads apply per bus.
    pub fn pandapower() -> Self {
        Self {
            no_load_current: NoLoadCurrent::Magnitude,
            load_shares: LoadShares::PerBus,
            ..Self::default()
        }
    }
}

/// Compiles a network into a power-flow problem with the default readings.
/// [`CompileOptions::pandapower`] gives those in which results equal
/// pandapower's.
pub fn compile(net: &Network) -> Result<Compiled, CompileError> {
    compile_with(net, &CompileOptions::default())
}

/// The branches of a network between the rows of its topology.
pub(crate) struct Assembled {
    pub branches: Vec<Branch>,
    pub trafo3w_parts: Vec<Option<([Option<usize>; 3], usize)>>,
    /// Rows that hold a voltage source behind a branch, and its magnitude.
    pub sources: Vec<(usize, f64)>,
    pub xward_sources: Vec<Option<usize>>,
}

/// Lines, transformers, impedances, switches with an impedance and the
/// branches of extended wards, as `rows` says they are to be modelled.
pub(crate) fn assemble(
    net: &Network,
    topology: &topology::Topology,
    rows: &mut elements::Rows<'_>,
) -> Result<Assembled, CompileError> {
    // Branches.
    let mut branches = Vec::with_capacity(net.lines.len() + net.trafos.len());
    for i in 0..net.lines.len() {
        if let Some(branch) = elements::line(rows, i, &topology.lines[i])? {
            branches.push(branch);
        }
    }
    for i in 0..net.trafos.len() {
        if let Some(branch) = elements::trafo(rows, i, &topology.trafos[i])? {
            branches.push(branch);
        }
    }
    for i in 0..net.impedances.len() {
        if let Some(branch) = elements::impedance(rows, i, &topology.impedances[i])? {
            branches.push(branch);
        }
    }
    for i in 0..net.switches.len() {
        if let Some(rows_of_switch) = topology.switches[i] {
            branches.push(elements::switch(rows, i, rows_of_switch)?);
        }
    }
    let mut trafo3w_parts = Vec::with_capacity(net.trafo3ws.len());
    for i in 0..net.trafo3ws.len() {
        trafo3w_parts.push(elements::trafo3w(rows, i, &topology.trafo3ws[i])?.map(
            |(parts, star)| {
                let positions = parts.map(|part| {
                    part.map(|branch| {
                        branches.push(branch);
                        branches.len() - 1
                    })
                });
                (positions, star)
            },
        ));
    }
    // Extended wards: a branch to a voltage source that holds its magnitude.
    let mut sources: Vec<(usize, f64)> = Vec::new();
    let mut xward_sources = Vec::with_capacity(net.xwards.len());
    for i in 0..net.xwards.len() {
        xward_sources.push(elements::xward_branch(rows, i, &topology.xwards[i])?.map(
            |(branch, vm)| {
                sources.push((branch.to, vm));
                let source = branch.to;
                branches.push(branch);
                source
            },
        ));
    }
    let finite = |branch: &&Branch| {
        let [ratio, shift] = [branch.ratio, branch.shift].map(f64::is_finite);
        ratio && shift && branch.y.iter().all(|y| y.is_finite())
    };
    if let Some(branch) = branches.iter().find(|branch| !finite(branch)) {
        return Err(CompileError::NotFinite {
            element: branch.element,
        });
    }
    Ok(Assembled {
        branches,
        trafo3w_parts,
        sources,
        xward_sources,
    })
}

/// Compiles a network into a power-flow problem.
pub fn compile_with(net: &Network, options: &CompileOptions) -> Result<Compiled, CompileError> {
    net.validate().map_err(CompileError::Invalid)?;
    if !(net.sn_mva.is_finite() && net.sn_mva > 0.0 && net.f_hz.is_finite() && net.f_hz > 0.0) {
        return Err(CompileError::BadBase {
            sn_mva: net.sn_mva,
            f_hz: net.f_hz,
        });
    }

    // Rows: buses in service that are supplied, joined where closed
    // switches join them; then the open ends of branches.
    let topology = topology::topology(net, false)?;
    let mut provenance = Provenance {
        bus_of_row: topology.bus_of_row.clone(),
        row_of_bus: topology.row_of_bus.clone(),
        internal_rows: topology.internal_rows,
        ..Provenance::default()
    };
    let mut position_of_bus = HashMap::with_capacity(net.buses.len());
    for (position, &bus) in net.buses.index.iter().enumerate() {
        position_of_bus.insert(bus, position);
        let element = ElementRef::new(Kind::Bus, bus);
        if !net.buses.in_service[position] {
            provenance.dropped.push((element, Dropped::OutOfService));
        } else if topology.unsupplied.contains_key(&bus) {
            provenance.dropped.push((element, Dropped::Unsupplied));
        }
    }
    let n = provenance.bus_of_row.len();
    if n == 0 {
        return Err(CompileError::NoReference);
    }
    provenance.at_row = vec![Vec::new(); n];
    let mut rows = elements::Rows {
        net,
        trafo_steps: elements::trafo_steps(net),
        shunt_steps: elements::shunt_steps(net),
        position_of_bus: &position_of_bus,
        provenance: &mut provenance,
        unsupplied: &topology.unsupplied,
        shares_at_row: vec![None; n],
        no_load_current: options.no_load_current,
        load_shares: options.load_shares,
        enforce_q_limits: options.enforce_q_limits,
        fault: None,
        trafo_factors: Vec::new(),
        notes: Vec::new(),
        hanging: Vec::new(),
    };

    let Assembled {
        mut branches,
        trafo3w_parts,
        sources,
        xward_sources,
    } = assemble(net, &topology, &mut rows)?;
    let mut triplets = Vec::with_capacity(4 * branches.len() + n);
    for branch in &branches {
        let (f, t) = (branch.from, branch.to);
        triplets.extend([
            (f, f, branch.y[0]),
            (f, t, branch.y[1]),
            (t, f, branch.y[2]),
            (t, t, branch.y[3]),
        ]);
    }

    // Shunts, injections, setpoints.
    let mut shunt_conductance = vec![0.0; n];
    for i in 0..net.shunts.len() {
        if let Some((row, y)) = elements::shunt(&mut rows, i)? {
            triplets.push((row, row, y));
            shunt_conductance[row] += y.re;
        }
    }
    let mut s_sched = vec![Complex64::ZERO; n];
    let mut i_sched = vec![Complex64::ZERO; n];
    let mut load_admittances = Vec::new();
    elements::injections(&mut rows, &mut s_sched, &mut i_sched, &mut load_admittances)?;
    for (row, y) in load_admittances {
        triplets.push((row, row, y));
        shunt_conductance[row] += y.re;
    }
    for (row, y, s) in elements::wards(&mut rows)? {
        triplets.push((row, row, y));
        shunt_conductance[row] += y.re;
        s_sched[row] -= s;
    }
    // pandapower's rule: the average shares of the loads at a row apply to
    // everything of constant power there, which is what `s_sched` holds
    // before the generators are added.
    let mut rated_demand = vec![None; n];
    for (row, shares) in rows.shares_at_row.iter().enumerate() {
        let Some((sum, count)) = shares else { continue };
        let [c_p, c_q, z_p, z_q] = sum.map(|share| share / *count as f64);
        if [c_p, c_q, z_p, z_q] == [0.0; 4] {
            continue;
        }
        let demand = -s_sched[row];
        rated_demand[row] = Some((demand, Complex64::new(demand.re * z_p, -demand.im * z_q)));
        s_sched[row] =
            -Complex64::new(demand.re * (1.0 - c_p - z_p), demand.im * (1.0 - c_q - z_q));
        i_sched[row] -= Complex64::new(demand.re * c_p, demand.im * c_q);
        triplets.push((row, row, Complex64::new(demand.re * z_p, -demand.im * z_q)));
        shunt_conductance[row] += demand.re * z_p;
    }
    let (mut bus_types, mut v_start) = elements::setpoints(&mut rows, &mut s_sched)?;
    let notes = std::mem::take(&mut rows.notes);
    let hanging = std::mem::take(&mut rows.hanging);
    for (row, vm) in sources {
        bus_types[row] = BusType::Pv;
        v_start[row] = Complex64::new(vm, 0.0);
    }

    if !bus_types.contains(&BusType::Ref) {
        return Err(CompileError::NoReference);
    }
    let (angles, unequal_shifts) = angles_without_flow(&branches, &bus_types, &v_start);
    // 330 and -30 degrees are one vector group. Where branches close a loop a
    // DC power flow would send power around it for the difference of a full
    // turn; of the angles that mean the same, the one nearest to the others
    // is taken.
    for branch in &mut branches {
        let left = angles[branch.from] - branch.shift - angles[branch.to];
        branch.shift += TAU * (left / TAU).round();
    }
    for (row, angle) in angles.into_iter().enumerate() {
        if bus_types[row] != BusType::Ref {
            v_start[row] = Complex64::from_polar(v_start[row].norm(), angle);
        }
    }
    let problem = PfProblem {
        base_mva: net.sn_mva,
        ybus: CscMatrix::from_triplets(n, n, &triplets),
        bus_types,
        s_sched,
        v_start,
        // empty where no load follows the voltage
        i_sched: if i_sched.iter().all(|&s| s == Complex64::ZERO) {
            Vec::new()
        } else {
            i_sched
        },
    };
    problem.validate().map_err(CompileError::Problem)?;
    Ok(Compiled {
        problem,
        branches,
        provenance,
        shunt_conductance,
        line_ends: topology.lines,
        trafo_ends: topology.trafos,
        impedance_ends: topology.impedances,
        trafo3w_parts,
        beside_trafo3ws: topology.beside_trafo3ws,
        xward_sources,
        unsupplied: topology.unsupplied,
        rated_demand,
        enforce_q_limits: options.enforce_q_limits,
        unequal_shifts,
        notes,
        hanging,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use perunit_model::{Bus, ExtGrid, Gen, Line, Load, Sgen, Shunt, Trafo, Trafo3w};

    /// Fills every column of a table that is still empty with its default.
    fn filled<T: Table>(mut table: T) -> T {
        let rows = table.len();
        for spec in T::COLUMNS {
            if table
                .column(spec.name)
                .is_some_and(|column| column.len() != rows)
            {
                let column = spec
                    .fill
                    .column(rows)
                    .unwrap_or_else(|| panic!("{}.{} has to be given", T::NAME, spec.name));
                table.set_column(spec.name, column).unwrap();
            }
        }
        table
    }

    /// A 110 kV grid bus, a 20 kV bus behind a transformer and a 20 kV bus at
    /// the end of a line, with a load there. 100 MVA base, 50 Hz.
    fn feeder() -> Network {
        Network {
            sn_mva: 100.0,
            buses: filled(Bus {
                index: vec![0, 1, 2],
                vn_kv: vec![110.0, 20.0, 20.0],
                ..Bus::default()
            }),
            ext_grids: filled(ExtGrid {
                index: vec![0],
                bus: vec![0],
                vm_pu: vec![1.02],
                va_degree: vec![10.0],
                ..ExtGrid::default()
            }),
            trafos: filled(Trafo {
                index: vec![0],
                hv_bus: vec![0],
                lv_bus: vec![1],
                sn_mva: vec![25.0],
                vn_hv_kv: vec![110.0],
                vn_lv_kv: vec![20.0],
                vk_percent: vec![12.0],
                vkr_percent: vec![0.0],
                pfe_kw: vec![0.0],
                i0_percent: vec![0.0],
                ..Trafo::default()
            }),
            lines: filled(Line {
                index: vec![7],
                from_bus: vec![1],
                to_bus: vec![2],
                length_km: vec![10.0],
                r_ohm_per_km: vec![0.1],
                x_ohm_per_km: vec![0.4],
                c_nf_per_km: vec![0.0],
                ..Line::default()
            }),
            loads: filled(Load {
                index: vec![3],
                bus: vec![2],
                p_mw: vec![4.0],
                q_mvar: vec![1.0],
                ..Load::default()
            }),
            ..Network::default()
        }
    }

    fn close(a: Complex64, b: Complex64) -> bool {
        (a - b).norm() <= 1e-12 * a.norm().max(b.norm()).max(1.0)
    }

    #[test]
    fn earthing_and_zero_sequence_data_change_neither_power_flow_nor_three_phase_fault() {
        use crate::short_circuit::{ShortCircuitOptions, compile_short_circuit};
        use perunit_model::Earthing;

        let mut plain = feeder();
        plain.ext_grids.s_sc_max_mva = vec![5000.0];
        plain.ext_grids.rx_max = vec![0.1];
        let mut earthed = plain.clone();
        earthed.earthings = filled(Earthing {
            index: vec![0],
            element_type: vec![Some("bus".into())],
            element: vec![1],
            x0_ohm: vec![6.0],
            rn_ohm: vec![50.5],
            ..Earthing::default()
        });
        earthed.lines.r0_ohm_per_km = vec![0.4];
        earthed.lines.x0_ohm_per_km = vec![1.6];
        earthed.lines.c0_nf_per_km = vec![150.0];
        earthed.trafos.vector_group = vec![Some("YNd".into())];
        earthed.trafos.vk0_percent = vec![12.0];
        earthed.trafos.vkr0_percent = vec![0.0];
        earthed.trafos.rn_ohm = vec![5.0];
        earthed.ext_grids.x0x_max = vec![1.0];
        earthed.ext_grids.r0x0_max = vec![0.1];
        assert_eq!(earthing::read(&earthed).unwrap().paths.len(), 1);

        let (a, b) = (compile(&plain).unwrap(), compile(&earthed).unwrap());
        assert_eq!(a.problem, b.problem);
        assert_eq!(a.provenance, b.provenance);
        let options = ShortCircuitOptions::default();
        let a = compile_short_circuit(&plain, &options).unwrap();
        let b = compile_short_circuit(&earthed, &options).unwrap();
        assert_eq!(a.problem, b.problem);
        assert_eq!(a.provenance, b.provenance);
    }

    #[test]
    fn a_line_is_a_pi_section_on_the_base_of_its_from_bus() {
        let mut net = feeder();
        net.lines.c_nf_per_km = vec![300.0];
        net.lines.g_us_per_km = vec![2.0];
        net.lines.parallel = vec![2];
        let compiled = compile(&net).unwrap();
        let line = compiled
            .branches
            .iter()
            .find(|b| b.element == ElementRef::new(Kind::Line, 7))
            .unwrap();
        // Base impedance 20^2 / 100 = 4 ohm; two systems of 1 + 4j ohm in parallel.
        let ys = (Complex64::new(1.0, 4.0) / 2.0 / 4.0).inv();
        let half =
            Complex64::new(2.0e-6, 2.0 * std::f64::consts::PI * 50.0 * 300.0e-9) * 10.0 * 2.0 * 4.0
                / 2.0;
        assert!(
            close(line.y[0], ys + half)
                && close(line.y[3], ys + half)
                && close(line.y[1], -ys)
                && close(line.y[2], -ys)
        );
        assert_eq!(
            (line.from, line.to, line.ratio, line.shift),
            (1, 2, 1.0, 0.0)
        );
        assert!((line.x - 0.5).abs() < 1e-15);
    }

    #[test]
    fn a_transformer_without_magnetising_branch_is_its_short_circuit_impedance() {
        let compiled = compile(&feeder()).unwrap();
        let trafo = &compiled.branches[1];
        assert_eq!(trafo.element, ElementRef::new(Kind::Trafo, 0));
        // 12 % on 25 MVA is 0.48 p.u. on 100 MVA.
        let ys = Complex64::new(0.0, 0.48).inv();
        assert!(close(trafo.y[0], ys) && close(trafo.y[3], ys) && close(trafo.y[1], -ys));
        assert!((trafo.x - 0.48).abs() < 1e-15 && trafo.ratio == 1.0);
    }

    #[test]
    fn a_ratio_tap_changer_and_a_vector_group_sit_at_the_high_voltage_side() {
        let mut net = feeder();
        net.trafos.tap_changer_type = vec![Some("Ratio".into())];
        net.trafos.tap_side = vec![Some("hv".into())];
        net.trafos.tap_neutral = vec![0.0];
        net.trafos.tap_pos = vec![-2.0];
        net.trafos.tap_step_percent = vec![2.5];
        net.trafos.shift_degree = vec![150.0];
        let trafo = compile(&net).unwrap().branches[1].clone();
        assert!(
            (trafo.ratio - 0.95).abs() < 1e-15
                && (trafo.shift - 150.0_f64.to_radians()).abs() < 1e-15
        );
        let ys = Complex64::new(0.0, 0.48).inv();
        let tap = Complex64::from_polar(0.95, 150.0_f64.to_radians());
        assert!(
            close(trafo.y[0], ys / (0.95 * 0.95))
                && close(trafo.y[1], -ys / tap.conj())
                && close(trafo.y[2], -ys / tap)
                && close(trafo.y[3], ys)
        );

        // On the low-voltage side the same steps act the other way and change the impedance.
        net.trafos.tap_side = vec![Some("lv".into())];
        let trafo = compile(&net).unwrap().branches[1].clone();
        assert!((trafo.ratio - 1.0 / 0.95).abs() < 1e-15);
        assert!((trafo.x - 0.48 * 0.95 * 0.95).abs() < 1e-15);
    }

    #[test]
    fn tap_changers_that_turn_the_angle() {
        let mut net = feeder();
        net.trafos.tap_side = vec![Some("hv".into())];
        net.trafos.tap_neutral = vec![0.0];
        net.trafos.tap_pos = vec![2.0];
        // ideal, in degrees: the ratio stays, the angle turns by two steps
        net.trafos.tap_changer_type = vec![Some("Ideal".into())];
        net.trafos.tap_step_degree = vec![1.5];
        let trafo = compile(&net).unwrap().branches[1].clone();
        assert_eq!(trafo.ratio, 1.0);
        assert!((trafo.shift - 3.0_f64.to_radians()).abs() < 1e-15);
        // on the low-voltage side the same steps turn the other way
        net.trafos.tap_side = vec![Some("lv".into())];
        let trafo = compile(&net).unwrap().branches[1].clone();
        assert!((trafo.shift + 3.0_f64.to_radians()).abs() < 1e-15);

        // a voltage added at 90 degrees: longer by Pythagoras, turned by its tangent
        net.trafos.tap_side = vec![Some("hv".into())];
        net.trafos.tap_changer_type = vec![Some("Symmetrical".into())];
        net.trafos.tap_step_percent = vec![5.0];
        net.trafos.tap_step_degree = vec![90.0];
        let trafo = compile(&net).unwrap().branches[1].clone();
        assert!((trafo.ratio - (1.0_f64 + 0.01).sqrt()).abs() < 1e-12);
        assert!((trafo.shift - 0.1_f64.atan()).abs() < 1e-12);

        // a second tap changer acts on what the first has left
        net.trafos.tap_changer_type = vec![Some("Ratio".into())];
        net.trafos.tap_step_degree = vec![0.0];
        net.trafos.tap2_side = vec![Some("hv".into())];
        net.trafos.tap2_changer_type = vec![Some("Ratio".into())];
        net.trafos.tap2_neutral = vec![0.0];
        net.trafos.tap2_pos = vec![-1.0];
        net.trafos.tap2_step_percent = vec![2.0];
        let trafo = compile(&net).unwrap().branches[1].clone();
        assert!((trafo.ratio - 1.1 * 0.98).abs() < 1e-12);

        // a characteristic table takes the place of the steps and gives the impedance
        let mut net = feeder();
        net.trafos.tap_side = vec![Some("hv".into())];
        net.trafos.tap_pos = vec![2.0];
        net.trafos.tap_dependency_table = vec![true];
        net.trafos.id_characteristic_table = vec![7.0];
        net.trafo_characteristics = filled(perunit_model::TrafoCharacteristic {
            index: vec![0, 1],
            id_characteristic: vec![7.0, 7.0],
            step: vec![1.0, 2.0],
            ..perunit_model::TrafoCharacteristic::default()
        });
        net.trafo_characteristics.voltage_ratio = vec![1.02, 1.04];
        net.trafo_characteristics.angle_deg = vec![0.0, 1.0];
        net.trafo_characteristics.vk_percent = vec![12.0, 15.0];
        net.trafo_characteristics.vkr_percent = vec![0.0, 0.0];
        let trafo = compile(&net).unwrap().branches[1].clone();
        assert!((trafo.ratio - 1.04).abs() < 1e-15);
        assert!((trafo.shift - 1.0_f64.to_radians()).abs() < 1e-15);
        assert!((trafo.x - 0.6).abs() < 1e-15);
    }

    #[test]
    fn a_tap_position_without_a_tap_changer_type_is_ignored_as_in_pandapower() {
        let mut net = feeder();
        net.trafos.tap_side = vec![Some("hv".into())];
        net.trafos.tap_neutral = vec![0.0];
        net.trafos.tap_pos = vec![-2.0];
        net.trafos.tap_step_percent = vec![2.5];
        let compiled = compile(&net).unwrap();
        assert_eq!(compiled.branches[1].ratio, 1.0);
        // but not in silence
        assert_eq!(
            compiled.caveats(),
            [Caveat::TapWithoutEffect {
                elements: vec![ElementRef::new(Kind::Trafo, 0)],
                missing: "tap_changer_type"
            }]
        );
    }

    #[test]
    fn a_tap_changer_that_does_not_do_what_it_says_is_named() {
        use crate::short_circuit::{ShortCircuitOptions, compile_short_circuit};
        type Change = fn(&mut Trafo);
        let complete = || {
            let mut net = feeder();
            net.trafos.tap_side = vec![Some("hv".into())];
            net.trafos.tap_changer_type = vec![Some("Ratio".into())];
            net.trafos.tap_neutral = vec![0.0];
            net.trafos.tap_pos = vec![-2.0];
            net.trafos.tap_step_percent = vec![2.5];
            net.trafos.tap_min = vec![-9.0];
            net.trafos.tap_max = vec![9.0];
            net
        };
        let without: [(Change, Option<&str>); 13] = [
            (|_| {}, None),
            (|t| t.tap_side = vec![None], Some("tap_side")),
            (|t| t.tap_side = vec![Some(String::new())], Some("tap_side")),
            (
                |t| t.tap_changer_type = vec![None],
                Some("tap_changer_type"),
            ),
            (|t| t.tap_neutral = vec![f64::NAN], Some("tap_neutral")),
            (
                |t| t.tap_step_percent = vec![f64::NAN],
                Some("tap_step_percent"),
            ),
            (
                |t| {
                    t.tap_changer_type = vec![Some("Ideal".into())];
                    t.tap_step_percent = vec![f64::NAN];
                },
                Some("tap_step_degree"),
            ),
            (
                |t| t.tap_changer_type = vec![Some("Tabular".into())],
                Some("tap_dependency_table"),
            ),
            // a step of zero is a value; without steps, kind or a position
            // there is no tap changer
            (|t| t.tap_step_percent = vec![0.0], None),
            (
                |t| {
                    t.tap_side = vec![None];
                    t.tap_changer_type = vec![None];
                    t.tap_step_percent = vec![f64::NAN];
                },
                None,
            ),
            (|t| t.tap_pos = vec![f64::NAN], None),
            // at neutral nothing is lost
            (
                |t| {
                    t.tap_changer_type = vec![None];
                    t.tap_pos = vec![0.0];
                },
                None,
            ),
            (
                |t| {
                    t.tap_neutral = vec![f64::NAN];
                    t.tap_pos = vec![0.0];
                },
                None,
            ),
        ];
        let elements = || vec![ElementRef::new(Kind::Trafo, 0)];
        for (k, (change, missing)) in without.into_iter().enumerate() {
            let mut net = complete();
            change(&mut net.trafos);
            let expected: Vec<Caveat> = missing
                .map(|missing| Caveat::TapWithoutEffect {
                    elements: elements(),
                    missing,
                })
                .into_iter()
                .collect();
            let compiled = compile(&net).unwrap();
            assert_eq!(compiled.caveats(), expected, "case {k}");
            let moved = compiled.branches[1].ratio != 1.0;
            assert_eq!(moved, k == 0, "case {k}");
        }
        for (pos, outside) in [(-9.0, false), (9.0, false), (-10.0, true), (9.5, true)] {
            let mut net = complete();
            net.trafos.tap_pos = vec![pos];
            let expected: Vec<Caveat> = outside
                .then(|| Caveat::TapOutOfRange {
                    elements: elements(),
                    column: "tap_pos",
                })
                .into_iter()
                .collect();
            let compiled = compile(&net).unwrap();
            assert_eq!(compiled.caveats(), expected, "position {pos}");
            assert!((compiled.branches[1].ratio - (1.0 + 0.025 * pos)).abs() < 1e-15);
        }
        // a fault is calculated at the principal tap, whatever the table says
        let mut net = complete();
        net.trafos.tap_changer_type = vec![None];
        net.trafos.tap_pos = vec![50.0];
        net.ext_grids.s_sc_max_mva = vec![1000.0];
        net.ext_grids.rx_max = vec![0.1];
        let fault = compile_short_circuit(&net, &ShortCircuitOptions::default()).unwrap();
        assert_eq!(fault.caveats(&net, &[1]), []);
    }

    #[test]
    fn a_transformer_connected_the_wrong_way_round_is_named() {
        use crate::short_circuit::{ShortCircuitOptions, compile_short_circuit};
        let mut net = feeder();
        net.ext_grids.s_sc_max_mva = vec![1000.0];
        net.ext_grids.rx_max = vec![0.1];
        let (hv, lv) = (net.trafos.hv_bus[0], net.trafos.lv_bus[0]);
        let named = |net: &Network| {
            let of_the_flow = compile(net).unwrap().caveats();
            let fault = compile_short_circuit(net, &ShortCircuitOptions::default()).unwrap();
            assert_eq!(fault.caveats(net, &[hv]), of_the_flow);
            of_the_flow
        };
        let exchanged = Caveat::BusesExchanged(vec![ElementRef::new(Kind::Trafo, 0)]);
        assert_eq!(named(&net), []);
        // rated voltages that are not the nominal ones are usual
        let rated = (net.trafos.vn_hv_kv[0], net.trafos.vn_lv_kv[0]);
        net.trafos.vn_hv_kv = vec![1.1 * rated.0];
        net.trafos.vn_lv_kv = vec![1.05 * rated.1];
        assert_eq!(named(&net), []);
        (net.trafos.hv_bus, net.trafos.lv_bus) = (vec![lv], vec![hv]);
        assert_eq!(named(&net), [exchanged]);
        // between two buses of one voltage either way is right
        net.buses.vn_kv = vec![net.buses.vn_kv[0]; net.buses.vn_kv.len()];
        assert_eq!(named(&net), []);
    }

    #[test]
    fn the_magnetising_branch_sits_in_the_middle_of_the_short_circuit_impedance() {
        let mut net = feeder();
        net.trafos.pfe_kw = vec![25.0];
        net.trafos.i0_percent = vec![0.4];
        let trafo = compile(&net).unwrap().branches[1].clone();
        // g = 0.025 MW on 100 MVA; y = 0.4 % of 25 MVA on 100 MVA.
        let (g, y) = (0.025 / 100.0, 0.004 * 25.0 / 100.0);
        let ym = Complex64::new(g, -(y * y - g * g).sqrt());
        let (half, zc) = (Complex64::new(0.0, 0.24), ym.inv());
        let sum = half * half + half * zc * 2.0;
        assert!(close(trafo.y[3], zc / sum + half / sum) && close(trafo.y[1], -zc / sum));

        // pandapower does not apply the sign of the no-load current.
        net.trafos.i0_percent = vec![-0.4];
        let as_pandapower = CompileOptions::pandapower();
        assert_eq!(as_pandapower.no_load_current, NoLoadCurrent::Magnitude);
        assert_eq!(
            compile_with(&net, &as_pandapower).unwrap().branches[1],
            trafo
        );

        // Read with its sign, which is the default, a negative no-load
        // current is a capacitance.
        let signed = CompileOptions::default();
        assert_eq!(signed.no_load_current, NoLoadCurrent::Signed);
        let capacitive = compile(&net).unwrap().branches[1].clone();
        let zc = Complex64::new(g, (y * y - g * g).sqrt()).inv();
        let sum = half * half + half * zc * 2.0;
        assert!(
            close(capacitive.y[3], zc / sum + half / sum) && capacitive.y[3].im > trafo.y[3].im
        );
        net.trafos.i0_percent = vec![0.4];
        assert_eq!(compile_with(&net, &signed).unwrap().branches[1], trafo);
    }

    #[test]
    fn a_shunt_is_an_admittance_scaled_to_the_voltage_of_its_bus() {
        let mut net = feeder();
        net.shunts = filled(Shunt {
            index: vec![0],
            bus: vec![2],
            q_mvar: vec![-2.0],
            p_mw: vec![0.5],
            step: vec![3.0],
            vn_kv: vec![10.0],
            ..Shunt::default()
        });
        let with = compile(&net).unwrap();
        let without = compile(&feeder()).unwrap();
        let diagonal =
            |c: &Compiled| c.problem.ybus.values()[c.problem.ybus.position(2, 2).unwrap()];
        // Three steps of 0.5 MW - 2 Mvar at 10 kV on a 20 kV bus: four times as much.
        assert!(close(
            diagonal(&with) - diagonal(&without),
            Complex64::new(0.5, 2.0) * 3.0 * 4.0 / 100.0
        ));
        assert_eq!(
            with.provenance.at_row[2],
            [
                ElementRef::new(Kind::Shunt, 0),
                ElementRef::new(Kind::Load, 3)
            ]
        );
    }

    #[test]
    fn injections_bus_types_and_setpoints() {
        let mut net = feeder();
        net.loads.scaling = vec![0.5];
        net.sgens = filled(Sgen {
            index: vec![0],
            bus: vec![2],
            p_mw: vec![1.0],
            q_mvar: vec![0.2],
            ..Sgen::default()
        });
        net.gens = filled(Gen {
            index: vec![5],
            bus: vec![1],
            p_mw: vec![8.0],
            vm_pu: vec![1.01],
            ..Gen::default()
        });
        let compiled = compile(&net).unwrap();
        assert_eq!(
            compiled.problem.bus_types,
            [BusType::Ref, BusType::Pv, BusType::Pq]
        );
        assert!(close(
            compiled.problem.s_sched[2],
            Complex64::new(-0.02 + 0.01, -0.005 + 0.002)
        ));
        assert!(close(
            compiled.problem.s_sched[1],
            Complex64::new(0.08, 0.0)
        ));
        assert!(close(
            compiled.problem.v_start[0],
            Complex64::from_polar(1.02, 10.0_f64.to_radians())
        ));
        // setpoints or 1, at the angle of the reference
        for (row, vm) in [(1, 1.01), (2, 1.0)] {
            let start = compiled.problem.v_start[row];
            assert!(close(
                start,
                Complex64::from_polar(vm, 10.0_f64.to_radians())
            ));
        }
        assert_eq!(compiled.provenance.bus_of_row, [0, 1, 2]);
    }

    #[test]
    fn the_dc_problem_carries_ratios_and_phase_shifts() {
        let mut net = feeder();
        net.trafos.shift_degree = vec![30.0];
        let compiled = compile(&net).unwrap();
        let dc = compiled.dc_problem().unwrap();
        let b = 1.0 / 0.48;
        assert!((dc.b.values()[dc.b.position(0, 0).unwrap()] - b).abs() < 1e-12);
        assert!((dc.p[0] - b * 30.0_f64.to_radians()).abs() < 1e-12);
        assert!((dc.p[2] + 0.04).abs() < 1e-15);
        assert_eq!(dc.reference[0], Some(10.0_f64.to_radians()));
        assert_eq!(dc.reference[1], None);
    }

    #[test]
    fn what_is_out_of_service_is_left_out_and_recorded() {
        let mut net = feeder();
        net.buses.index.push(9);
        net.buses.vn_kv.push(20.0);
        net.buses.name.push(None);
        net.buses.in_service.push(false);
        net.loads = filled(Load {
            index: vec![3, 4, 5],
            bus: vec![2, 2, 9],
            p_mw: vec![4.0, 1.0, 1.0],
            q_mvar: vec![1.0, 0.0, 0.0],
            ..Load::default()
        });
        net.loads.in_service = vec![true, false, true];
        let compiled = compile(&net).unwrap();
        assert_eq!(compiled.problem.n_bus(), 3);
        assert_eq!(compiled.provenance.row_of_bus(9), None);
        assert_eq!(
            compiled.provenance.dropped,
            [
                (ElementRef::new(Kind::Bus, 9), Dropped::OutOfService),
                (ElementRef::new(Kind::Load, 4), Dropped::OutOfService),
                (ElementRef::new(Kind::Load, 5), Dropped::BusOutOfService),
            ]
        );
        assert_eq!(compiled.provenance.internal_rows, 0);
        assert!(close(
            compiled.problem.s_sched[2],
            Complex64::new(-0.04, -0.01)
        ));
    }

    #[test]
    fn a_line_to_a_bus_out_of_service_stays_open_at_that_end() {
        let mut net = feeder();
        net.lines.c_nf_per_km = vec![300.0];
        net.buses.in_service[2] = false;
        net.loads.in_service = vec![false];
        let compiled = compile(&net).unwrap();
        // Two buses in service and the open end of the line.
        assert_eq!(compiled.problem.n_bus(), 3);
        assert_eq!(compiled.provenance.internal_rows, 1);
        assert_eq!(compiled.provenance.bus_of_row, [0, 1, 2]);
        assert_eq!(compiled.provenance.row_of_bus(2), None);
        let line = &compiled.branches[0];
        assert_eq!((line.from, line.to), (1, 2));
        // the bus to look at is not the one that it is open at
        assert_eq!([0, 1, 2].map(|row| compiled.bus_beside(row)), [0, 1, 1]);
        assert_eq!(compiled.problem.bus_types[2], BusType::Pq);
        assert_eq!(compiled.problem.s_sched[2], Complex64::ZERO);

        // Its results: the cable charges, the bus itself has no voltage.
        let v = [
            Complex64::from_polar(1.02, 0.0),
            Complex64::from_polar(1.02, 0.0),
            Complex64::from_polar(1.021, 0.0),
        ];
        let tables = results(&net, &compiled, &v);
        assert!(tables.buses.column("vm_pu").unwrap()[2].is_nan());
        assert_eq!(tables.lines.column("vm_to_pu").unwrap()[0], 1.021);
        assert!(tables.lines.column("q_from_mvar").unwrap()[0] < 0.0);

        // With both ends out of service the line is left out, and its row says so.
        net.buses.in_service[1] = false;
        let compiled = compile(&net).unwrap();
        assert_eq!(compiled.problem.n_bus(), 1);
        assert!(
            compiled
                .provenance
                .dropped
                .contains(&(ElementRef::new(Kind::Line, 7), Dropped::BusOutOfService))
        );
        let tables = results(&net, &compiled, &v[..1]);
        assert_eq!(tables.lines.column("p_from_mw").unwrap()[0], 0.0);
        assert!(tables.lines.column("i_ka").unwrap()[0].is_nan());
        // The transformer has one bus left: no power, the voltage of that bus.
        assert_eq!(tables.trafos.column("p_hv_mw").unwrap()[0], 0.0);
        assert_eq!(tables.trafos.column("vm_hv_pu").unwrap()[0], 1.02);
        assert!(tables.trafos.column("vm_lv_pu").unwrap()[0].is_nan());
        assert!(tables.trafos.column("loading_percent").unwrap()[0].is_nan());
    }

    #[test]
    fn the_leakage_shares_place_the_magnetising_branch() {
        let mut net = feeder();
        net.trafos.vkr_percent = vec![1.0];
        net.trafos.pfe_kw = vec![25.0];
        net.trafos.i0_percent = vec![0.4];
        let even = compile(&net).unwrap().branches[1].clone();
        net.trafos.leakage_resistance_ratio_hv = vec![1.0];
        net.trafos.leakage_reactance_ratio_hv = vec![1.0];
        let at_lv = compile(&net).unwrap().branches[1].clone();
        // All of the impedance on the high-voltage side: the magnetising
        // branch sits at the low-voltage terminal.
        let (g, y) = (0.025 / 100.0, 0.004 * 25.0 / 100.0);
        let ym = Complex64::new(g, -(y * y - g * g).sqrt());
        let z = Complex64::new(0.04, (0.48_f64 * 0.48 - 0.04 * 0.04).sqrt());
        assert!(close(at_lv.y[3], z.inv() + ym) && close(at_lv.y[0], z.inv()));
        assert!(!close(even.y[3], at_lv.y[3]));
    }

    #[test]
    fn external_grids_and_generators_share_what_their_bus_feeds_in() {
        let mut net = feeder();
        net.ext_grids = filled(ExtGrid {
            index: vec![0, 1],
            bus: vec![0, 0],
            vm_pu: vec![1.02, 1.02],
            va_degree: vec![10.0, 10.0],
            ..ExtGrid::default()
        });
        net.gens = filled(Gen {
            index: vec![0, 1, 2],
            bus: vec![0, 2, 2],
            p_mw: vec![1.0, 0.5, 0.25],
            vm_pu: vec![1.02, 1.0, 1.0],
            ..Gen::default()
        });
        net.gens.min_q_mvar = vec![f64::NAN, -1.0, -1.0];
        net.gens.max_q_mvar = vec![f64::NAN, 1.0, 3.0];
        net.gens.in_service = vec![true, true, true];
        let compiled = compile(&net).unwrap();
        let v = [
            Complex64::from_polar(1.02, 10.0_f64.to_radians()),
            Complex64::from_polar(1.01, 0.1),
            Complex64::from_polar(1.0, 0.05),
        ];
        let tables = results(&net, &compiled, &v);
        let (grids_p, grids_q) = (
            tables.ext_grids.column("p_mw").unwrap(),
            tables.ext_grids.column("q_mvar").unwrap(),
        );
        let (gens_p, gens_q) = (
            tables.gens.column("p_mw").unwrap(),
            tables.gens.column("q_mvar").unwrap(),
        );
        let bus_p = tables.buses.column("p_mw").unwrap();
        let bus_q = tables.buses.column("q_mvar").unwrap();
        // Reference bus: the generator holds its schedule, the external grids
        // share the rest equally; the reactive power is the generator's.
        assert_eq!(gens_p[0], 1.0);
        assert_eq!(grids_p[0], grids_p[1]);
        assert!((grids_p[0] + grids_p[1] + gens_p[0] + bus_p[0]).abs() < 1e-9);
        assert_eq!(grids_q, [0.0, 0.0]);
        assert!((gens_q[0] + bus_q[0]).abs() < 1e-9);
        // Two generators with reactive ranges of 2 and 4 Mvar: the same
        // share of each range.
        assert_eq!((gens_p[1], gens_p[2]), (0.5, 0.25));
        let total = gens_q[1] + gens_q[2];
        // the load at bus 2 takes 1 Mvar
        assert!((total - (1.0 - bus_q[2])).abs() < 1e-6 || (total + bus_q[2] - 1.0).abs() < 1e-6);
        assert!(((gens_q[1] + 1.0) / 2.0 - (gens_q[2] + 1.0) / 4.0).abs() < 1e-9);

        // Out of service: zeros, as pandapower writes them.
        net.gens.in_service = vec![true, true, false];
        let compiled = compile(&net).unwrap();
        let tables = results(&net, &compiled, &v);
        assert_eq!(
            [
                tables.gens.column("p_mw").unwrap()[2],
                tables.gens.column("vm_pu").unwrap()[2]
            ],
            [0.0, 0.0]
        );
    }

    fn switches(rows: &[(i64, i64, &str, bool)]) -> perunit_model::Switch {
        let mut table = filled(perunit_model::Switch {
            index: (0..rows.len() as i64).collect(),
            bus: rows.iter().map(|r| r.0).collect(),
            element: rows.iter().map(|r| r.1).collect(),
            ..perunit_model::Switch::default()
        });
        table.et = rows.iter().map(|r| Some(r.2.to_owned())).collect();
        table.closed = rows.iter().map(|r| r.3).collect();
        table
    }

    #[test]
    fn buses_joined_by_a_closed_switch_are_one_row() {
        let mut net = feeder();
        net.buses.index.extend([5, 6]);
        net.buses.vn_kv.extend([20.0, 20.0]);
        net.buses.name.extend([None, None]);
        net.buses.in_service.extend([true, true]);
        net.loads = filled(Load {
            index: vec![3, 4, 5],
            bus: vec![2, 5, 6],
            p_mw: vec![4.0, 2.0, 1.0],
            q_mvar: vec![1.0, 0.5, 0.0],
            ..Load::default()
        });
        // bus 5 is joined to bus 2; the switch to bus 6 is open
        net.switches = switches(&[(2, 5, "b", true), (2, 6, "b", false)]);
        let compiled = compile(&net).unwrap();
        assert_eq!(compiled.problem.n_bus(), 3);
        assert_eq!(compiled.provenance.row_of_bus(5), Some(2));
        assert_eq!(compiled.provenance.row_of_bus(6), None);
        assert!(close(
            compiled.problem.s_sched[2],
            Complex64::new(-0.06, -0.015)
        ));
        assert!(
            compiled
                .provenance
                .dropped
                .contains(&(ElementRef::new(Kind::Bus, 6), Dropped::Unsupplied))
        );
        assert!(
            compiled
                .provenance
                .dropped
                .contains(&(ElementRef::new(Kind::Load, 5), Dropped::Unsupplied))
        );

        // Each bus shows what its own elements take; the bus without supply
        // has no voltage and takes nothing.
        let v = [
            Complex64::from_polar(1.02, 0.17),
            Complex64::from_polar(1.0, 0.1),
            Complex64::from_polar(0.98, 0.05),
        ];
        let tables = results(&net, &compiled, &v);
        let (vm, p) = (
            tables.buses.column("vm_pu").unwrap(),
            tables.buses.column("p_mw").unwrap(),
        );
        assert!(vm[2] == vm[3] && (vm[2] - 0.98).abs() < 1e-15);
        assert_eq!((p[2], p[3], p[4]), (4.0, 2.0, 0.0));
        assert!(vm[4].is_nan());
        assert_eq!(tables.loads.column("p_mw").unwrap(), [4.0, 2.0, 0.0]);
    }

    #[test]
    fn an_open_switch_leaves_an_end_of_a_branch_open() {
        let mut net = feeder();
        net.lines.c_nf_per_km = vec![300.0];
        net.loads.in_service = vec![false];
        // open at the transformer's low-voltage side: it stays magnetised
        // from the grid, and what is behind it is without supply
        net.trafos.pfe_kw = vec![25.0];
        net.trafos.i0_percent = vec![0.4];
        net.switches = switches(&[(1, 0, "t", false)]);
        let compiled = compile(&net).unwrap();
        assert_eq!(compiled.problem.n_bus(), 2);
        assert_eq!(compiled.provenance.internal_rows, 1);
        assert_eq!(compiled.provenance.bus_of_row, [0, 1]);
        // not the bus that it is open at, which has no voltage
        assert_eq!(compiled.bus_beside(1), 0);
        assert_eq!(compiled.provenance.row_of_bus(1), None);
        assert_eq!(compiled.branches.len(), 1);
        assert!(
            compiled
                .provenance
                .dropped
                .contains(&(ElementRef::new(Kind::Line, 7), Dropped::Unsupplied))
        );

        // open at both ends: out
        net.switches = switches(&[(1, 0, "t", false), (0, 0, "t", false)]);
        let compiled = compile(&net).unwrap();
        assert_eq!(compiled.problem.n_bus(), 1);
        assert!(
            compiled
                .provenance
                .dropped
                .contains(&(ElementRef::new(Kind::Trafo, 0), Dropped::Open))
        );
        let mut net = feeder();
        net.switches = switches(&[(1, 7, "l", false), (2, 7, "l", false)]);
        let compiled = compile(&net).unwrap();
        assert!(
            compiled
                .provenance
                .dropped
                .contains(&(ElementRef::new(Kind::Line, 7), Dropped::Open))
        );
        assert_eq!(compiled.problem.n_bus(), 2);
    }

    #[test]
    fn errors_name_the_element() {
        let check = |change: &dyn Fn(&mut Network), message: &str| {
            let mut net = feeder();
            change(&mut net);
            assert_eq!(compile(&net).unwrap_err().to_string(), message);
        };
        check(
            &|net| net.lines.to_bus = vec![99],
            "line[7].to_bus refers to bus 99, which does not exist",
        );
        check(
            &|net| net.loads.p_mw = vec![f64::NAN],
            "load[3].p_mw has no usable value",
        );
        check(
            &|net| net.lines.length_km = vec![0.0],
            "line[7] has no series impedance",
        );
        check(
            &|net| net.trafos.vk_percent = vec![0.0],
            "trafo[0] has no series impedance",
        );
        check(
            &|net| net.trafos.vkr_percent = vec![13.0],
            "trafo[0].vkr_percent exceeds vk_percent: the resistive part of an impedance cannot exceed the impedance",
        );
        check(
            &|net| net.ext_grids.in_service = vec![false],
            "the network has no reference: no external grid and no slack generator is in service",
        );
        check(
            &|net| net.buses.vn_kv[1] = 0.0,
            "bus[1].vn_kv has to be a positive voltage",
        );
        check(
            &|net| net.sn_mva = 0.0,
            "the network's sn_mva = 0 and f_hz = 50 have to be positive numbers",
        );
        check(
            &|net| net.loads.index = vec![],
            "column load.name has 1 values for 0 rows",
        );
        check(
            &|net| {
                net.trafos.tap_dependency_table = vec![true];
                net.trafos.id_characteristic_table = vec![3.0];
                net.trafos.tap_pos = vec![1.0];
            },
            "trafo[0].id_characteristic_table and tap_pos have no row in trafo_characteristic_table",
        );
        check(
            &|net| {
                net.shunts = filled(Shunt {
                    index: vec![4],
                    bus: vec![2],
                    q_mvar: vec![1.0],
                    ..Shunt::default()
                });
                net.shunts.step_dependency_table = vec![true];
            },
            "shunt[4].id_characteristic_table has no usable value",
        );
        check(
            &|net| {
                net.ext_grids = filled(ExtGrid {
                    index: vec![0, 3],
                    bus: vec![0, 0],
                    vm_pu: vec![1.02, 1.02],
                    va_degree: vec![10.0, 0.0],
                    ..ExtGrid::default()
                });
            },
            "bus 0 has two voltage angles: ext_grid[0] asks for 10 degrees, ext_grid[3] for 0 degrees",
        );
        check(
            &|net| net.switches = switches(&[(0, 1, "b", true)]),
            "switch[0].element joins two buses of different nominal voltage",
        );
        check(
            &|net| net.switches = switches(&[(0, 9, "b", true)]),
            "switch[0].element refers to bus 9, which does not exist",
        );
        check(
            &|net| {
                net.trafos.tap_changer_type = vec![Some("Ideal".into())];
                net.trafos.tap_side = vec![Some("hv".into())];
                net.trafos.tap_pos = vec![1.0];
                net.trafos.tap_neutral = vec![0.0];
                net.trafos.tap_step_percent = vec![1.0];
                net.trafos.tap_step_degree = vec![2.0];
            },
            "trafo[0].tap_changer_type is \"Ideal\", which takes a step in percent or in degrees, not both",
        );
        check(
            &|net| {
                net.trafos.tap_changer_type = vec![Some("Stepped".into())];
                net.trafos.tap_side = vec![Some("hv".into())];
                net.trafos.tap_pos = vec![1.0];
                net.trafos.tap_neutral = vec![0.0];
            },
            "trafo[0].tap_changer_type has to be \"Ratio\", \"Symmetrical\", \"Ideal\" or \"Tabular\"",
        );
        check(
            &|net| {
                net.trafos.tap_changer_type = vec![Some("Ratio".into())];
                net.trafos.tap_side = vec![Some("hv".into())];
                net.trafos.tap_pos = vec![f64::INFINITY];
                net.trafos.tap_neutral = vec![0.0];
            },
            "trafo[0].tap_changer_type belongs to a tap changer with an infinite position, neutral position or step",
        );
        check(
            &|net| net.trafos.df = vec![0.0],
            "trafo[0].df has to be positive",
        );
        // a switch that would do nothing where it claims to sit
        check(
            &|net| net.switches = switches(&[(0, 7, "l", false)]),
            "switch[0].bus is not a bus of the line or transformer the switch belongs to",
        );
        check(
            &|net| net.switches = switches(&[(1, 5, "l", true)]),
            "switch[0].element is not the index of a line",
        );
        check(
            &|net| net.switches = switches(&[(1, 5, "t", false)]),
            "switch[0].element is not the index of a transformer",
        );
        check(
            &|net| {
                net.gens = filled(Gen {
                    index: vec![0],
                    bus: vec![0],
                    p_mw: vec![1.0],
                    vm_pu: vec![1.0],
                    ..Gen::default()
                });
            },
            "bus 0 has two voltage setpoints: ext_grid[0] asks for 1.02 p.u., gen[0] for 1 p.u.",
        );
        check(
            &|net| {
                net.gens = filled(Gen {
                    index: vec![4],
                    bus: vec![2],
                    p_mw: vec![1.0],
                    vm_pu: vec![1.0],
                    min_q_mvar: vec![2.0],
                    max_q_mvar: vec![-2.0],
                    ..Gen::default()
                });
            },
            "gen[4].min_q_mvar is above the highest value; generation counts as positive",
        );
        check(
            &|net| {
                net.lines.r_ohm_per_km = vec![0.0];
                net.lines.x_ohm_per_km = vec![1e-300];
            },
            "line[7] has an admittance that is not finite: its impedance is as good as zero, or \
             one of its values is too large to calculate with",
        );
    }

    #[test]
    fn a_branch_without_reactance_is_named_when_a_dc_power_flow_is_asked_for() {
        let mut net = feeder();
        net.lines.x_ohm_per_km = vec![0.0];
        let compiled = compile(&net).unwrap();
        assert_eq!(
            compiled.dc_problem().unwrap_err().to_string(),
            "line[7] has no series reactance, which a DC power flow divides by"
        );
        for variant in [Decoupling::Xb, Decoupling::Bx] {
            assert_eq!(
                compiled
                    .decoupled_matrices(variant)
                    .unwrap_err()
                    .to_string(),
                "line[7] has no series reactance, which the fast-decoupled method divides by"
            );
        }
        // For a start its resistance stands in: 10 km of 0.1 ohm/km on 4 ohm.
        let start = compiled.start_problem(1.0);
        let entry = |f, t| start.b.values()[start.b.position(f, t).unwrap()];
        assert!((entry(1, 2) + 4.0).abs() < 1e-12);
        assert!((entry(0, 1) + 1.0 / 0.48).abs() < 1e-12);
    }

    #[test]
    fn a_line_beside_a_closed_coupler_adds_its_charging_and_nothing_else() {
        // buses 1 and 3 joined by a switch, and by a line
        let mut net = feeder();
        net.buses.index.push(3);
        net.buses.vn_kv.push(20.0);
        net.buses.name.push(None);
        net.buses.in_service.push(true);
        net.switches = filled(perunit_model::Switch {
            index: vec![0],
            bus: vec![1],
            element: vec![3],
            et: vec![Some("b".to_owned())],
            closed: vec![true],
            ..perunit_model::Switch::default()
        });
        let without = compile(&net).unwrap();
        net.lines = filled(Line {
            index: vec![7, 8],
            from_bus: vec![1, 1],
            to_bus: vec![2, 3],
            length_km: vec![10.0, 0.5],
            r_ohm_per_km: vec![0.1, 0.1],
            x_ohm_per_km: vec![0.4, 0.12],
            c_nf_per_km: vec![0.0, 300.0],
            ..Line::default()
        });
        let with = compile(&net).unwrap();
        let row = with.provenance.row_of_bus(1).unwrap();
        // the charging of 0.5 km at 300 nF/km, on 4 ohm
        let charging = std::f64::consts::TAU * 50.0 * 150e-9 * 4.0;
        for variant in [Decoupling::Xb, Decoupling::Bx] {
            let diagonal = |compiled: &Compiled| {
                let matrices = compiled.decoupled_matrices(variant).unwrap();
                let at = |b: &CscMatrix<f64>| b.values()[b.position(row, row).unwrap()];
                (at(&matrices.b_p), at(&matrices.b_q))
            };
            let ((p, q), (p_without, q_without)) = (diagonal(&with), diagonal(&without));
            assert!((p - p_without).abs() < 1e-9, "{p} {p_without}");
            assert!((q - q_without + charging).abs() < 1e-9, "{q} {q_without}");
        }
    }

    #[test]
    fn phase_shifts_that_do_not_add_up_around_a_loop_are_named() {
        let shown = |net: &Network| -> Vec<String> {
            let compiled = compile(net).unwrap();
            compiled.caveats().iter().map(ToString::to_string).collect()
        };
        // two transformers in parallel, Dyn11 and Yyn0
        let mut net = feeder();
        let mut parallel = |shift: [f64; 2]| {
            net.trafos = filled(Trafo {
                index: vec![0, 4],
                hv_bus: vec![0; 2],
                lv_bus: vec![1; 2],
                sn_mva: vec![25.0; 2],
                vn_hv_kv: vec![110.0; 2],
                vn_lv_kv: vec![20.0; 2],
                vk_percent: vec![12.0; 2],
                vkr_percent: vec![0.0; 2],
                pfe_kw: vec![0.0; 2],
                i0_percent: vec![0.0; 2],
                shift_degree: shift.to_vec(),
                ..Trafo::default()
            });
            shown(&net)
        };
        assert!(parallel([330.0, 330.0]).is_empty());
        assert!(parallel([330.0, -30.0]).is_empty()); // the same angle
        assert_eq!(
            parallel([330.0, 0.0]),
            [
                "trafo[0] and trafo[4]: the phase shifts (shift_degree, tap changers) around a loop, or between \
                 two references, do not add up, and an angle of 30 degrees is left that drives a \
                 current whatever the load. Transformers in parallel need the same vector group"
            ]
        );
        assert!(parallel([330.0, 150.0])[0].contains("180 degrees"));

        // a second grid at the medium voltage whose angle leaves the shift out
        let mut net = feeder();
        net.trafos.shift_degree = vec![150.0];
        let mut second = |angle: f64| {
            net.ext_grids = filled(ExtGrid {
                index: vec![0, 1],
                bus: vec![0, 2],
                vm_pu: vec![1.02, 1.0],
                va_degree: vec![10.0, angle],
                ..ExtGrid::default()
            });
            shown(&net)
        };
        assert!(second(0.0)[0].starts_with("trafo[0]: the phase shifts"));
        assert!(second(-140.0).is_empty());
        assert!(second(-120.0).is_empty()); // a flow, not a mistake
        // angles that were given and nothing between that turns them
        net.trafos.shift_degree = vec![0.0];
        net.ext_grids.va_degree = vec![10.0, 100.0];
        assert!(shown(&net).is_empty());
    }

    #[test]
    fn the_magnitudes_of_a_start_lie_between_the_setpoints() {
        // 1.02 p.u. before the transformer and 1.05 p.u. at the end of the
        // line. Between them the voltage divides over the 0.48 p.u. of the
        // transformer, behind a tap changer that takes 5 % off, and the
        // 0.25 + 1.0i p.u. of the line.
        let mut net = feeder();
        net.trafos.tap_side = vec![Some("hv".to_owned())];
        net.trafos.tap_pos = vec![2.0];
        net.trafos.tap_neutral = vec![0.0];
        net.trafos.tap_step_percent = vec![2.5];
        net.trafos.tap_changer_type = vec![Some("Ratio".to_owned())];
        net.gens = filled(Gen {
            index: vec![0],
            bus: vec![2],
            p_mw: vec![1.0],
            vm_pu: vec![1.05],
            ..Gen::default()
        });
        let mut compiled = compile(&net).unwrap();
        let problem = compiled.magnitude_problem();
        let held = |k: usize, v: f64| problem.reference[k].is_some_and(|r| (r - v).abs() < 1e-15);
        assert!(held(0, 1.02) && problem.reference[1].is_none() && held(2, 1.05));
        let (trafo, line) = (1.0 / 0.48, 1.0 / 0.25f64.hypot(1.0));
        let divided = (1.02 / 1.05 * trafo + 1.05 * line) / (trafo + line);
        let row = |row: usize, v: [f64; 3]| {
            let entry = |k: usize| problem.b.values()[problem.b.position(row, k).unwrap()];
            (0..3)
                .filter(|&k| problem.b.position(row, k).is_some())
                .map(|k| entry(k) * v[k])
                .sum::<f64>()
        };
        assert!(row(1, [1.02, divided, 1.05]).abs() < 1e-12);
        // it takes the place of the 1 p.u. of a bus without a setpoint, and
        // leaves the angle and the setpoints as they are
        let before = compiled.problem.v_start.clone();
        compiled.set_start_magnitudes(&[7.0, divided, 7.0]);
        let after = &compiled.problem.v_start;
        assert_eq!((after[0], after[2]), (before[0], before[2]));
        assert!((after[1].norm() - divided).abs() < 1e-15);
        assert!((after[1].arg() - before[1].arg()).abs() < 1e-15);
        assert!((before[1].norm() - 1.0).abs() < 1e-15);
    }

    #[test]
    fn losses_are_what_the_branches_take_and_nothing_else() {
        // the transformer has no resistance, the line 0.25 + 1.0i p.u.; what
        // a shunt or a load takes is no loss
        let mut net = feeder();
        net.shunts = filled(Shunt {
            index: vec![0],
            bus: vec![2],
            q_mvar: vec![1.0],
            p_mw: vec![0.5],
            ..Shunt::default()
        });
        let v = [(1.02, 10.0), (1.0, 7.0), (0.9, 4.0f64)]
            .map(|(vm, degrees)| Complex64::from_polar(vm, degrees.to_radians()));
        let current = (v[1] - v[2]) / Complex64::new(0.25, 1.0);
        let compiled = compile(&net).unwrap();
        let branches = compiled.branches_at_rows();
        let all = branches.at(&v, &[0, 1, 2]);
        assert_eq!(all.odd_rows, [0; 0]);
        let by_hand = 0.25 * current.norm_sqr();
        assert!((all.lost_pu - by_hand).abs() < 1e-12, "{all:?} {by_hand}");
        assert!(by_hand > 1e-3);
        // all of it comes from bus 0, over the 0.48i p.u. of the transformer:
        // more than the line takes on, so that at bus 1 some is taken out
        let brought = 1.02 * 3f64.to_radians().sin() / 0.48;
        assert!(brought > (v[1] * current.conj()).re);
        assert!((all.fed_in_pu - brought).abs() < 1e-12, "{all:?}");
        // what is beside bus 1 is all of it too, and beside bus 0 there is
        // the transformer
        let beside_1 = branches.at(&v, &[1]);
        assert!((beside_1.lost_pu - by_hand).abs() < 1e-12);
        assert!((beside_1.fed_in_pu - brought).abs() < 1e-12);
        let beside_0 = branches.at(&v, &[0]);
        assert!(beside_0.lost_pu.abs() < 1e-12);
        assert!((beside_0.fed_in_pu - brought).abs() < 1e-12);
    }

    #[test]
    fn a_solution_with_more_than_a_quarter_of_a_turn_across_a_branch_is_named() {
        let mut net = feeder();
        net.trafos.shift_degree = vec![150.0];
        let compiled = compile(&net).unwrap();
        // the angles beside those of a network without flows
        let said = |angles: [f64; 3]| {
            let v: Vec<Complex64> = [10.0, -140.0, -140.0]
                .iter()
                .zip(angles)
                .map(|(a, b): (&f64, f64)| Complex64::from_polar(1.0, (a + b).to_radians()))
                .collect();
            let caveats = compiled.caveats_of(&v);
            // the rows at which it is odd are the ends of what is named,
            // whichever of them are asked about
            let at = |rows: &[usize]| compiled.branches_at_rows().at(&v, rows).odd_rows;
            let is_named = |kind| {
                caveats.iter().any(|caveat| match caveat {
                    Caveat::PastTheirLimit { elements, .. } => {
                        elements.iter().any(|e| e.kind == kind)
                    }
                    _ => false,
                })
            };
            let [trafo, line] = [Kind::Trafo, Kind::Line].map(is_named);
            let is_end = [trafo, trafo || line, line];
            let ends: Vec<usize> = (0..3).filter(|&row| is_end[row]).collect();
            assert_eq!(at(&[0, 1, 2]), ends);
            for row in 0..3 {
                assert_eq!(at(&[row]) == [row], is_end[row]);
            }
            caveats
        };
        assert!(said([0.0; 3]).is_empty());
        // what the vector group turns does not count
        assert!(said([0.0, -80.0, -89.0]).is_empty());
        assert!(said([0.0, 89.0, 0.0]).is_empty());
        let [Caveat::PastTheirLimit { elements, degrees }] = &said([0.0, 175.0, 170.0])[..] else {
            panic!();
        };
        assert_eq!(elements[..], [ElementRef::new(Kind::Trafo, 0)]);
        assert!((degrees - 175.0).abs() < 1e-9);
        let both = said([0.0, -91.0, 5.0]);
        let text = both[0].to_string();
        assert!(
            both.len() == 1 && text.starts_with("line[7] and trafo[0]: "),
            "{text}"
        );
        assert!(
            text.contains("more than 90 degrees apart, up to 96 degrees"),
            "{text}"
        );
    }

    /// Three buses at the windings of one transformer.
    fn with_three_windings() -> Network {
        let mut net = feeder();
        net.trafos = Trafo::default();
        net.trafo3ws = filled(Trafo3w {
            index: vec![4],
            hv_bus: vec![0],
            mv_bus: vec![1],
            lv_bus: vec![2],
            sn_hv_mva: vec![40.0],
            sn_mv_mva: vec![40.0],
            sn_lv_mva: vec![10.0],
            vn_hv_kv: vec![110.0],
            vn_mv_kv: vec![20.0],
            vn_lv_kv: vec![20.0],
            vk_hv_percent: vec![10.0],
            vk_mv_percent: vec![11.0],
            vk_lv_percent: vec![12.0],
            vkr_hv_percent: vec![0.3],
            vkr_mv_percent: vec![0.3],
            vkr_lv_percent: vec![0.3],
            pfe_kw: vec![0.0],
            i0_percent: vec![0.0],
            ..Trafo3w::default()
        });
        net
    }

    #[test]
    fn of_each_part_at_another_solution_the_bus_furthest_from_it_is_named() {
        let compiled = compile(&with_three_windings()).unwrap();
        let bus_types = &compiled.problem.bus_types;
        assert!(bus_types.len() == 4 && bus_types[0] == BusType::Ref);
        let here = [Complex64::ONE; 4];
        let there = |apart: f64| Complex64::from(1.0 - apart);
        let part = |level, rows: &[(usize, f64)]| Beyond {
            rows: rows.iter().map(|(row, _)| *row).collect(),
            level,
            voltages: rows.iter().map(|(_, apart)| there(*apart)).collect(),
        };
        let said = |parts: &[Beyond], limits| {
            let caveats = compiled.caveats_not_operated_at(&here, parts, limits);
            let of = |caveat| match caveat {
                Caveat::NotOperatedAt { buses, instead } => (buses, instead),
                other => panic!("{other}"),
            };
            caveats.into_iter().map(of).collect::<Vec<_>>()
        };
        let another = |apart| Instead::Another {
            here: Complex64::ONE,
            there: there(apart),
        };
        let none = |level| Instead::None { level };

        // neither the reference bus nor the star point
        let all = part(1.0, &[(0, 0.9), (1, 0.1), (2, 0.2), (3, 0.8)]);
        assert_eq!(said(&[all], None), [(vec![2], another(0.2))]);
        // the same solution, but for the tolerance
        assert_eq!(said(&[part(1.0, &[(1, 1e-3), (2, 2e-3)])], None), []);

        let two = |first, second| [part(first, &[(1, 0.1)]), part(second, &[(2, 0.2)])];
        assert_eq!(said(&two(1.0, 1.0), None), [(vec![2, 1], another(0.2))]);
        assert_eq!(said(&two(0.8, 0.5), None), [(vec![2, 1], none(Some(0.5)))]);
        assert_eq!(said(&two(0.5, 0.8), None), [(vec![2, 1], none(Some(0.5)))]);
        // what is known of one is not said of the other
        for (first, second) in [(1.0, 0.5), (0.5, f64::NAN), (1.0, f64::NAN)] {
            let instead = |level: f64, apart| match level {
                1.0 => another(apart),
                level => none((!level.is_nan()).then_some(level)),
            };
            let expected = [
                (vec![1], instead(first, 0.1)),
                (vec![2], instead(second, 0.2)),
            ];
            assert_eq!(said(&two(first, second), None), expected);
            // with limits there is nothing to tell apart
            let kept = LimitsKept::BySearch;
            let expected = [(vec![2, 1], Instead::WithinLimits(kept))];
            assert_eq!(said(&two(first, second), Some(kept)), expected);
        }
    }

    #[test]
    fn a_star_point_is_named_where_no_bus_beside_it_is() {
        let compiled = compile(&with_three_windings()).unwrap();
        assert_eq!(compiled.problem.n_bus(), 4);
        // buses and star point, per unit; what is said of them
        let said = |vm: [f64; 4]| {
            let v: Vec<Complex64> = vm.iter().map(|&vm| vm.into()).collect();
            let caveats = compiled.caveats_of(&v);
            let all = compiled.branches_at_rows().at(&v, &[0, 1, 2, 3]);
            // a network goes to a voltage that is too high, if it is fed so
            let low: Vec<usize> = (0..4).filter(|&row| vm[row] < 0.5).collect();
            assert_eq!(all.odd_rows, low);
            let mut texts = caveats.iter().map(ToString::to_string);
            let first = texts.next().unwrap_or_default();
            assert_eq!(texts.next(), None);
            first.split(" p.u.").next().unwrap().to_owned()
        };
        assert_eq!(said([1.02, 1.0, 0.98, 1.0]), "");
        assert_eq!(
            said([1.02, 1.0, 0.98, 0.0]),
            "at the star point of trafo3w[4] the voltage is below half the nominal one, down to 0.000"
        );
        assert_eq!(
            said([1.02, 1.0, 0.98, 4.33]),
            "at the star point of trafo3w[4] the voltage is above one and a half times the nominal \
             one, up to 4.330"
        );
        // beside a bus that is named it says nothing new
        assert_eq!(
            said([1.02, 1.0, 0.45, 0.4]),
            "at bus 2 the voltage is below half the nominal one, down to 0.450"
        );
        let places = Places {
            buses: vec![2, 3],
            inside: vec!["the star point of trafo3w[4]".into()],
        };
        assert_eq!(
            places.to_string(),
            "buses 2 and 3 and at the star point of trafo3w[4]"
        );
    }

    #[test]
    fn a_flat_start_has_the_angles_of_a_network_without_flows() {
        // 110 kV at 10 degrees, 20 kV behind 150 degrees, a second reference
        // at 40 degrees at the end of the line
        let mut net = feeder();
        net.trafos.shift_degree = vec![150.0];
        let angles = |net: &Network| -> Vec<f64> {
            let compiled = compile(net).unwrap();
            let start = compiled.problem.v_start.iter();
            start.map(|v| v.arg().to_degrees()).collect()
        };
        let near = |a: Vec<f64>, b: [f64; 3]| {
            a.iter()
                .zip(b)
                .all(|(a, b)| ((a - b + 180.0).rem_euclid(360.0) - 180.0).abs() < 1e-9)
        };
        assert!(near(angles(&net), [10.0, -140.0, -140.0]));
        // the shift counts from the high-voltage side whichever side the reference is at
        net.ext_grids.bus = vec![2];
        assert!(near(angles(&net), [160.0, 10.0, 10.0]));
        // every row takes the nearest reference
        net.ext_grids = filled(ExtGrid {
            index: vec![0, 1],
            bus: vec![0, 2],
            vm_pu: vec![1.02, 1.0],
            va_degree: vec![10.0, 40.0],
            ..ExtGrid::default()
        });
        assert!(near(angles(&net), [10.0, -140.0, 40.0]));
    }
}

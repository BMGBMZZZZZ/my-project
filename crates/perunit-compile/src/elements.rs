//! Element models in per-unit, aligned with pandapower's conventions.
//!
//! Per-unit base: the network's `sn_mva` and, for every bus, its `vn_kv`.
//! A branch is referred to the base of its to-side (the low-voltage side of
//! a transformer); the ratio between rated and nominal voltages sits at the
//! from-side as an off-nominal tap.

use std::collections::HashMap;
use std::f64::consts::PI;

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{BusType, Complex64};

use crate::{CompileError, Dropped, Provenance};

/// A line or a transformer as a two-port between two rows of the problem.
#[derive(Debug, Clone, PartialEq)]
pub struct Branch {
    /// The line or transformer.
    pub element: ElementRef,
    /// Row of the from-side: the from-bus of a line, the high-voltage bus of a transformer.
    pub from: usize,
    /// Row of the to-side.
    pub to: usize,
    /// The admittances `[Yff, Yft, Ytf, Ytt]` in per unit: the current into
    /// the branch at the from-side is `Yff Vf + Yft Vt`, at the to-side
    /// `Ytf Vf + Ytt Vt`.
    pub y: [Complex64; 4],
    /// Series reactance of the pi equivalent in per unit.
    pub x: f64,
    /// Off-nominal ratio at the from-side; 1 for a line.
    pub ratio: f64,
    /// Phase shift from the from-side to the to-side in radians; 0 for a line.
    pub shift: f64,
}

/// The network and where its buses went.
pub(crate) struct Rows<'a> {
    pub net: &'a Network,
    pub position_of_bus: &'a HashMap<i64, usize>,
    pub provenance: &'a mut Provenance,
    pub no_load_current: crate::NoLoadCurrent,
}

impl Rows<'_> {
    /// Nominal voltage and row of the bus an element refers to; `None` for
    /// the row if that bus is out of service.
    fn bus(
        &self,
        element: ElementRef,
        column: &'static str,
        bus: i64,
    ) -> Result<(f64, Option<usize>), CompileError> {
        let position = *self
            .position_of_bus
            .get(&bus)
            .ok_or(CompileError::MissingBus {
                element,
                column,
                bus,
            })?;
        let vn_kv = self.net.buses.vn_kv[position];
        if !(vn_kv.is_finite() && vn_kv > 0.0) {
            return Err(CompileError::BadValue {
                element: ElementRef::new(Kind::Bus, bus),
                column: "vn_kv",
                problem: "has to be a positive voltage",
            });
        }
        Ok((vn_kv, self.provenance.row_of_bus(bus)))
    }

    /// A new row for the open end of a line at a bus that is out of service.
    fn open_end(&mut self, bus: i64) -> usize {
        let row = self.provenance.bus_of_row.len();
        self.provenance.bus_of_row.push(bus);
        self.provenance.at_row.push(Vec::new());
        self.provenance.open_ends += 1;
        row
    }

    fn drop(&mut self, element: ElementRef, why: Dropped) {
        self.provenance.dropped.push((element, why));
    }
}

fn finite(value: f64, element: ElementRef, column: &'static str) -> Result<f64, CompileError> {
    if value.is_finite() {
        Ok(value)
    } else {
        Err(CompileError::MissingValue { element, column })
    }
}

/// The sign of a number, with 0 for 0 (not `f64::signum`, which gives 1).
fn sign(value: f64) -> f64 {
    if value > 0.0 {
        1.0
    } else if value < 0.0 {
        -1.0
    } else {
        0.0
    }
}

/// A line as a pi section.
pub(crate) fn line(rows: &mut Rows<'_>, i: usize) -> Result<Option<Branch>, CompileError> {
    let lines = &rows.net.lines;
    let element = ElementRef::new(Kind::Line, lines.index[i]);
    let (vn_from, from) = rows.bus(element, "from_bus", lines.from_bus[i])?;
    let (_, to) = rows.bus(element, "to_bus", lines.to_bus[i])?;
    if !lines.in_service[i] {
        rows.drop(element, Dropped::OutOfService);
        return Ok(None);
    }
    // A line between a bus in service and one out of service stays, as
    // pandapower keeps it: energised from one side, open at the other. The
    // open end gets a row of its own.
    let (from, to) = match (from, to) {
        (Some(from), Some(to)) => (from, to),
        (Some(from), None) => (from, rows.open_end(lines.to_bus[i])),
        (None, Some(to)) => (rows.open_end(lines.from_bus[i]), to),
        (None, None) => {
            rows.drop(element, Dropped::BusOutOfService);
            return Ok(None);
        }
    };
    let length = finite(lines.length_km[i], element, "length_km")?;
    let parallel = lines.parallel[i];
    if parallel < 1 {
        return Err(CompileError::BadValue {
            element,
            column: "parallel",
            problem: "has to be at least 1",
        });
    }
    let parallel = parallel as f64;
    let base_z = vn_from * vn_from / rows.net.sn_mva;
    let z = Complex64::new(
        finite(lines.r_ohm_per_km[i], element, "r_ohm_per_km")? * length,
        finite(lines.x_ohm_per_km[i], element, "x_ohm_per_km")? * length,
    ) / parallel
        / base_z;
    if z == Complex64::ZERO {
        return Err(CompileError::ZeroImpedance { element });
    }
    let ys = z.inv();
    let b = 2.0 * PI * rows.net.f_hz * finite(lines.c_nf_per_km[i], element, "c_nf_per_km")? * 1e-9;
    let g = finite(lines.g_us_per_km[i], element, "g_us_per_km")? * 1e-6;
    let half = Complex64::new(g, b) * (length * parallel * base_z / 2.0);
    Ok(Some(Branch {
        element,
        from,
        to,
        y: [ys + half, -ys, -ys, ys + half],
        x: z.im,
        ratio: 1.0,
        shift: 0.0,
    }))
}

/// A two-winding transformer: a T equivalent turned into a pi section, with
/// the tap changer and the vector group as a complex ratio at the
/// high-voltage side.
pub(crate) fn trafo(rows: &mut Rows<'_>, i: usize) -> Result<Option<Branch>, CompileError> {
    let t = &rows.net.trafos;
    let element = ElementRef::new(Kind::Trafo, t.index[i]);
    let (vn_hv_bus, from) = rows.bus(element, "hv_bus", t.hv_bus[i])?;
    let (vn_lv_bus, to) = rows.bus(element, "lv_bus", t.lv_bus[i])?;
    if !t.in_service[i] {
        rows.drop(element, Dropped::OutOfService);
        return Ok(None);
    }
    let (Some(from), Some(to)) = (from, to) else {
        rows.drop(element, Dropped::BusOutOfService);
        return Ok(None);
    };
    let sn = finite(t.sn_mva[i], element, "sn_mva")?;
    let vn_hv_rated = finite(t.vn_hv_kv[i], element, "vn_hv_kv")?;
    let vn_lv_rated = finite(t.vn_lv_kv[i], element, "vn_lv_kv")?;
    for (value, column) in [
        (sn, "sn_mva"),
        (vn_hv_rated, "vn_hv_kv"),
        (vn_lv_rated, "vn_lv_kv"),
    ] {
        if value <= 0.0 {
            return Err(CompileError::BadValue {
                element,
                column,
                problem: "has to be positive",
            });
        }
    }
    let parallel = t.parallel[i];
    if parallel < 1 {
        return Err(CompileError::BadValue {
            element,
            column: "parallel",
            problem: "has to be at least 1",
        });
    }
    let parallel = parallel as f64;
    if t.tap_dependency_table[i] {
        return Err(CompileError::Unsupported {
            element,
            what: "a characteristic table for its tap positions (tap_dependency_table)",
        });
    }
    if t.tap2_pos[i].is_finite() && t.tap2_pos[i] != t.tap2_neutral[i] {
        return Err(CompileError::Unsupported {
            element,
            what: "a second tap changer away from its neutral position (tap2_pos)",
        });
    }

    // A ratio tap changer moves the rated voltage of the winding it sits on.
    // pandapower applies a tap changer only if `tap_changer_type` names one:
    // a transformer with a tap position and no type is at its rated ratio.
    let (mut vn_hv, mut vn_lv) = (vn_hv_rated, vn_lv_rated);
    let steps = if t.tap_pos[i].is_finite() && t.tap_neutral[i].is_finite() {
        t.tap_pos[i] - t.tap_neutral[i]
    } else {
        0.0
    };
    match t.tap_changer_type[i].as_deref() {
        None => {}
        Some("Ratio") => {
            if steps != 0.0 && t.tap_step_degree[i].is_finite() && t.tap_step_degree[i] != 0.0 {
                return Err(CompileError::Unsupported {
                    element,
                    what: "a tap changer that shifts the angle (tap_step_degree)",
                });
            }
            let percent = if t.tap_step_percent[i].is_finite() {
                t.tap_step_percent[i]
            } else {
                0.0
            };
            let factor = 1.0 + steps * percent / 100.0;
            match t.tap_side[i].as_deref() {
                Some("hv") => vn_hv *= factor,
                Some("lv") => vn_lv *= factor,
                None => {}
                Some(_) => {
                    return Err(CompileError::BadValue {
                        element,
                        column: "tap_side",
                        problem: "has to be \"hv\" or \"lv\"",
                    });
                }
            }
        }
        Some(_) if steps == 0.0 => {}
        Some(_) => {
            return Err(CompileError::Unsupported {
                element,
                what: "a tap changer other than a ratio tap changer (tap_changer_type)",
            });
        }
    }
    let ratio = (vn_hv / vn_lv) * (vn_lv_bus / vn_hv_bus);
    if !(ratio.is_finite() && ratio > 0.0) {
        return Err(CompileError::BadValue {
            element,
            column: "tap_pos",
            problem: "moves the winding voltage to zero or below",
        });
    }

    // Short-circuit impedance, on the network base and the base of the low-voltage bus.
    let k = (vn_lv / vn_lv_bus).powi(2) * rows.net.sn_mva / sn;
    let z_abs = finite(t.vk_percent[i], element, "vk_percent")? / 100.0 * k;
    let r = finite(t.vkr_percent[i], element, "vkr_percent")? / 100.0 * k;
    if r.abs() > z_abs.abs() {
        return Err(CompileError::BadValue {
            element,
            column: "vkr_percent",
            problem: "exceeds vk_percent: the resistive part of an impedance cannot exceed the impedance",
        });
    }
    let z = Complex64::new(r, (z_abs * z_abs - r * r).sqrt() * sign(z_abs)) / parallel;
    if z == Complex64::ZERO {
        return Err(CompileError::ZeroImpedance { element });
    }
    // The shares of the short-circuit impedance on the high-voltage side of
    // the magnetising branch; half of each unless the data says otherwise.
    let share_r = finite(
        t.leakage_resistance_ratio_hv[i],
        element,
        "leakage_resistance_ratio_hv",
    )?;
    let share_x = finite(
        t.leakage_reactance_ratio_hv[i],
        element,
        "leakage_reactance_ratio_hv",
    )?;

    // Magnetising branch from the no-load losses and the no-load current.
    let base_r = vn_lv_bus * vn_lv_bus / rows.net.sn_mva;
    let pfe = finite(t.pfe_kw[i], element, "pfe_kw")? * 1e-3;
    let i0 = finite(t.i0_percent[i], element, "i0_percent")?;
    let g = pfe / (vn_lv_rated * vn_lv_rated) * base_r;
    let b = ((i0 / 100.0 * sn).powi(2) - pfe * pfe).max(0.0).sqrt() * base_r
        / (vn_lv_rated * vn_lv_rated);
    // pandapower 3.5.6 does not apply the sign of i0_percent: a negative
    // value, which its MATPOWER converter writes for a branch with line
    // charging, gives the same inductive branch as a positive one. perunit
    // follows pandapower by default; `NoLoadCurrent::Signed` reads a negative
    // value as the capacitance it was written for (see docs/reports/M1.md).
    let susceptance = match rows.no_load_current {
        crate::NoLoadCurrent::Magnitude => -b,
        crate::NoLoadCurrent::Signed => -b * sign(i0),
    };
    let ym = Complex64::new(g, susceptance) * parallel / (vn_lv / vn_lv_rated).powi(2);

    // T equivalent (the series impedance on both sides of the magnetising
    // branch) as a pi section, by a star-delta transformation.
    let (ys, y_from, y_to) = if ym == Complex64::ZERO {
        (z.inv(), Complex64::ZERO, Complex64::ZERO)
    } else {
        let za = Complex64::new(z.re * share_r, z.im * share_x);
        let (zb, zc) = (z - za, ym.inv());
        let sum = za * zb + za * zc + zb * zc;
        (zc / sum, zb / sum, za / sum)
    };
    let shift = finite(t.shift_degree[i], element, "shift_degree")?.to_radians();
    let tap = Complex64::from_polar(ratio, shift);
    Ok(Some(Branch {
        element,
        from,
        to,
        y: [
            (ys + y_from) / (ratio * ratio),
            -ys / tap.conj(),
            -ys / tap,
            ys + y_to,
        ],
        x: ys.inv().im,
        ratio,
        shift,
    }))
}

/// A shunt as an admittance to earth: its row and its admittance in per unit.
pub(crate) fn shunt(
    rows: &mut Rows<'_>,
    i: usize,
) -> Result<Option<(usize, Complex64)>, CompileError> {
    let shunts = &rows.net.shunts;
    let element = ElementRef::new(Kind::Shunt, shunts.index[i]);
    let (vn_bus, row) = rows.bus(element, "bus", shunts.bus[i])?;
    if !shunts.in_service[i] {
        rows.drop(element, Dropped::OutOfService);
        return Ok(None);
    }
    let Some(row) = row else {
        rows.drop(element, Dropped::BusOutOfService);
        return Ok(None);
    };
    // The powers are given at vn_kv of the shunt; without one, at the bus's.
    let vn = if shunts.vn_kv[i].is_finite() {
        shunts.vn_kv[i]
    } else {
        vn_bus
    };
    if vn <= 0.0 {
        return Err(CompileError::BadValue {
            element,
            column: "vn_kv",
            problem: "has to be positive",
        });
    }
    if shunts.step_dependency_table[i] {
        return Err(CompileError::Unsupported {
            element,
            what: "a characteristic table for its steps (step_dependency_table)",
        });
    }
    let step = finite(shunts.step[i], element, "step")?;
    let scale = step * (vn_bus / vn).powi(2) / rows.net.sn_mva;
    let p = finite(shunts.p_mw[i], element, "p_mw")?;
    let q = finite(shunts.q_mvar[i], element, "q_mvar")?;
    rows.provenance.at_row[row].push(element);
    Ok(Some((row, Complex64::new(p, -q) * scale)))
}

/// Adds loads and static generators to the scheduled injections.
pub(crate) fn injections(
    rows: &mut Rows<'_>,
    s_sched: &mut [Complex64],
) -> Result<(), CompileError> {
    let net = rows.net;
    for i in 0..net.loads.len() {
        let loads = &net.loads;
        let element = ElementRef::new(Kind::Load, loads.index[i]);
        let (_, row) = rows.bus(element, "bus", loads.bus[i])?;
        let Some(row) = active(rows, element, loads.in_service[i], row) else {
            continue;
        };
        for (share, column) in [
            (loads.const_z_p_percent[i], "const_z_p_percent"),
            (loads.const_z_q_percent[i], "const_z_q_percent"),
            (loads.const_i_p_percent[i], "const_i_p_percent"),
            (loads.const_i_q_percent[i], "const_i_q_percent"),
        ] {
            if finite(share, element, column)? != 0.0 {
                return Err(CompileError::Unsupported {
                    element,
                    what: "a voltage-dependent share (const_z, const_i)",
                });
            }
        }
        let scaling = finite(loads.scaling[i], element, "scaling")?;
        let s = Complex64::new(
            finite(loads.p_mw[i], element, "p_mw")?,
            finite(loads.q_mvar[i], element, "q_mvar")?,
        );
        s_sched[row] -= s * (scaling / net.sn_mva);
    }
    for i in 0..net.sgens.len() {
        let sgens = &net.sgens;
        let element = ElementRef::new(Kind::Sgen, sgens.index[i]);
        let (_, row) = rows.bus(element, "bus", sgens.bus[i])?;
        let Some(row) = active(rows, element, sgens.in_service[i], row) else {
            continue;
        };
        let scaling = finite(sgens.scaling[i], element, "scaling")?;
        let s = Complex64::new(
            finite(sgens.p_mw[i], element, "p_mw")?,
            finite(sgens.q_mvar[i], element, "q_mvar")?,
        );
        s_sched[row] += s * (scaling / net.sn_mva);
    }
    Ok(())
}

/// The row of an element that takes part, recorded; `None`, with the reason
/// recorded, for one that does not.
fn active(
    rows: &mut Rows<'_>,
    element: ElementRef,
    in_service: bool,
    row: Option<usize>,
) -> Option<usize> {
    if !in_service {
        rows.drop(element, Dropped::OutOfService);
        return None;
    }
    let Some(row) = row else {
        rows.drop(element, Dropped::BusOutOfService);
        return None;
    };
    rows.provenance.at_row[row].push(element);
    Some(row)
}

/// Bus types and the flat start vector from external grids and generators;
/// adds the active power of the generators to the scheduled injections.
pub(crate) fn setpoints(
    rows: &mut Rows<'_>,
    s_sched: &mut [Complex64],
) -> Result<(Vec<BusType>, Vec<Complex64>), CompileError> {
    let net = rows.net;
    let n = s_sched.len();
    let mut bus_types = vec![BusType::Pq; n];
    let mut v_start = vec![Complex64::ONE; n];
    // Who set the voltage of a row, and to what.
    let mut set_by: Vec<Option<(ElementRef, f64)>> = vec![None; n];
    // Which external grid set the angle of a row, and to what, in degrees.
    let mut angle_by: Vec<Option<(ElementRef, f64)>> = vec![None; n];

    let mut control = |rows: &Rows<'_>,
                       row: usize,
                       element: ElementRef,
                       vm: f64,
                       angle: Option<f64>,
                       bus_types: &mut [BusType],
                       v_start: &mut [Complex64]| {
        if !(vm.is_finite() && vm > 0.0) {
            return Err(CompileError::BadValue {
                element,
                column: "vm_pu",
                problem: "has to be a positive voltage",
            });
        }
        if let Some((first, first_vm)) = set_by[row] {
            if first_vm != vm {
                return Err(CompileError::ConflictingSetpoints {
                    bus: rows.provenance.bus_of_row[row],
                    first: (first, first_vm),
                    second: (element, vm),
                });
            }
        } else {
            set_by[row] = Some((element, vm));
        }
        match angle {
            Some(angle) => {
                bus_types[row] = BusType::Ref;
                v_start[row] = Complex64::from_polar(vm, angle);
            }
            None if bus_types[row] != BusType::Ref => {
                bus_types[row] = BusType::Pv;
                v_start[row] = Complex64::from_polar(vm, 0.0);
            }
            None => {}
        }
        Ok(())
    };

    for i in 0..net.ext_grids.len() {
        let grids = &net.ext_grids;
        let element = ElementRef::new(Kind::ExtGrid, grids.index[i]);
        let (_, row) = rows.bus(element, "bus", grids.bus[i])?;
        let Some(row) = active(rows, element, grids.in_service[i], row) else {
            continue;
        };
        let degrees = finite(grids.va_degree[i], element, "va_degree")?;
        match angle_by[row] {
            Some((first, first_degrees)) if first_degrees != degrees => {
                return Err(CompileError::ConflictingAngles {
                    bus: rows.provenance.bus_of_row[row],
                    first: (first, first_degrees),
                    second: (element, degrees),
                });
            }
            Some(_) => {}
            None => angle_by[row] = Some((element, degrees)),
        }
        let angle = degrees.to_radians();
        control(
            rows,
            row,
            element,
            grids.vm_pu[i],
            Some(angle),
            &mut bus_types,
            &mut v_start,
        )?;
    }
    for i in 0..net.gens.len() {
        let gens = &net.gens;
        let element = ElementRef::new(Kind::Gen, gens.index[i]);
        let (_, row) = rows.bus(element, "bus", gens.bus[i])?;
        let Some(row) = active(rows, element, gens.in_service[i], row) else {
            continue;
        };
        let p =
            finite(gens.p_mw[i], element, "p_mw")? * finite(gens.scaling[i], element, "scaling")?;
        s_sched[row] += Complex64::new(p / net.sn_mva, 0.0);
        control(
            rows,
            row,
            element,
            gens.vm_pu[i],
            gens.slack[i].then_some(0.0),
            &mut bus_types,
            &mut v_start,
        )?;
    }
    Ok((bus_types, v_start))
}

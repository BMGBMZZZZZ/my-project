//! Unbalanced faults in networks with three-winding transformers and
//! impedance elements, from the network to the result tables, against hand
//! calculation: every expected value below is put together from the data
//! of the network with the series and parallel connections written out,
//! not with the element models.
//!
//! The transformer has three different ratings and rated voltages that are
//! not the nominal voltages of its buses, so that an error in a referral
//! shows.

#![cfg(any(feature = "faer", feature = "klu"))]

use std::f64::consts::PI;

use perunit::compile::ResultTable;
use perunit::compile::sequence::{SequenceNetworks, compile_sequence};
use perunit::compile::sequence_results::{
    SequenceBranchFault, SequenceBranchResults, SequenceFaultValues,
};
use perunit::compile::short_circuit::{Currents, PeakMethod, ShortCircuitOptions};
use perunit::model::{Bus, Column, Earthing, ExtGrid, Impedance, Network, Table, Trafo3w};
use perunit::numeric::{Complex64, FaultKind};
use perunit::solve::fault::solve_unbalanced;
use perunit::solve::linear::DefaultLu;

fn filled<T: Table>(mut table: T) -> T {
    let rows = table.len();
    for spec in T::COLUMNS {
        if table
            .column(spec.name)
            .is_some_and(|column| column.len() != rows)
        {
            let column = spec.fill.column(rows).unwrap();
            table.set_column(spec.name, column).unwrap();
        }
    }
    table
}

const CURRENTS: Currents = Currents {
    method: PeakMethod::EquivalentFrequency,
    peak: false,
    thermal_s: None,
};

/// The tables of a fault of `kind` at `bus`.
fn tables(net: &Network, kind: FaultKind, bus: i64) -> (ResultTable, SequenceBranchResults) {
    let seq: SequenceNetworks = compile_sequence(net, &ShortCircuitOptions::default()).unwrap();
    let rows = seq.rows_of(&[bus]);
    let faults = solve_unbalanced::<DefaultLu>(&seq.problem(), kind, &rows, true).unwrap();
    let fault = &faults[0];
    let values = SequenceFaultValues {
        kind,
        z: fault.z,
        z0: fault.z0,
        i: fault.i,
        r_over_x_equivalent_frequency: fault.r_over_x_equivalent_frequency,
    };
    let buses = seq.bus_results(net, &[bus], kind, &|_| Some(values), &CURRENTS);
    let [zero, positive, negative] = fault.transfer.as_ref().unwrap();
    let branches = seq.branch_results(
        net,
        &SequenceBranchFault {
            row: fault.row,
            values,
            transfer: [zero, positive, negative],
        },
        &CURRENTS,
    );
    (buses, branches)
}

fn value(table: &ResultTable, column: &str) -> f64 {
    table.column(column).unwrap()[0]
}

fn close(found: f64, expected: f64) {
    assert!(
        (found - expected).abs() <= 1e-9 * expected.abs().max(1.0),
        "{found} is not {expected}"
    );
}

fn parallel(a: Complex64, b: Complex64) -> Complex64 {
    a * b / (a + b)
}

/// The angle of a current in degrees. The source voltage of the faulted
/// bus has the angle zero.
fn degrees(current: Complex64) -> f64 {
    current.arg().to_degrees()
}

const SN: f64 = 100.0;
/// The voltage factor for the highest currents, at every voltage here.
const C: f64 = 1.1;
/// Nominal voltages of the buses and rated voltages of the windings in kV.
const VN: [f64; 3] = [110.0, 20.0, 10.0];
const RATED: [f64; 3] = [115.0, 21.0, 10.5];
/// Rated powers of the windings in MVA.
const RATING: [f64; 3] = [40.0, 25.0, 15.0];
/// Short-circuit voltages of the pairs high-medium, medium-low, high-low in
/// percent, and their resistive parts: positive, then zero sequence.
const VK: [f64; 3] = [10.5, 6.5, 17.0];
const VKR: [f64; 3] = [0.4, 0.35, 0.5];
const VK0: [f64; 3] = [9.0, 6.0, 15.0];
const VKR0: [f64; 3] = [0.5, 0.3, 0.6];

/// A 110 kV feeder at bus 0, a 20 kV feeder at bus 1 and a 10 kV bus 2
/// with nothing at it, joined by a three-winding transformer of
/// 40/25/15 MVA rated 115/21/10.5 kV.
fn station(group: &str, shifts: [f64; 2]) -> Network {
    Network {
        sn_mva: SN,
        buses: filled(Bus {
            index: vec![0, 1, 2],
            vn_kv: VN.to_vec(),
            ..Bus::default()
        }),
        ext_grids: filled(ExtGrid {
            index: vec![0, 1],
            bus: vec![0, 1],
            vm_pu: vec![1.0, 1.0],
            s_sc_max_mva: vec![5000.0, 500.0],
            rx_max: vec![0.1, 0.2],
            x0x_max: vec![2.0, 1.5],
            r0x0_max: vec![0.2, 0.3],
            ..ExtGrid::default()
        }),
        trafo3ws: filled(Trafo3w {
            index: vec![0],
            hv_bus: vec![0],
            mv_bus: vec![1],
            lv_bus: vec![2],
            sn_hv_mva: vec![RATING[0]],
            sn_mv_mva: vec![RATING[1]],
            sn_lv_mva: vec![RATING[2]],
            vn_hv_kv: vec![RATED[0]],
            vn_mv_kv: vec![RATED[1]],
            vn_lv_kv: vec![RATED[2]],
            vk_hv_percent: vec![VK[0]],
            vk_mv_percent: vec![VK[1]],
            vk_lv_percent: vec![VK[2]],
            vkr_hv_percent: vec![VKR[0]],
            vkr_mv_percent: vec![VKR[1]],
            vkr_lv_percent: vec![VKR[2]],
            pfe_kw: vec![0.0],
            i0_percent: vec![0.0],
            shift_mv_degree: vec![shifts[0]],
            shift_lv_degree: vec![shifts[1]],
            vector_group: vec![Some(group.into())],
            vk0_hv_percent: vec![VK0[0]],
            vk0_mv_percent: vec![VK0[1]],
            vk0_lv_percent: vec![VK0[2]],
            vkr0_hv_percent: vec![VKR0[0]],
            vkr0_mv_percent: vec![VKR0[1]],
            vkr0_lv_percent: vec![VKR0[2]],
            ..Trafo3w::default()
        }),
        ..Network::default()
    }
}

/// The star of the transformer from the short-circuit voltages of its
/// pairs, per unit at the star point (the 110 kV bus, 100 MVA): high,
/// medium, low voltage.
///
/// Each pair is in percent of the smaller rating of its two windings and
/// is brought to 40 MVA; `K_T = 0.95 c_max / (1 + 0.6 x_T)` comes from the
/// positive-sequence values of the pair for either sequence; the star is
/// half the sum of the two pairs a winding is in less the third; a percent
/// of 115 kV and 40 MVA is 0.01 * 115^2 / 40 ohm.
fn star(vk: [f64; 3], vkr: [f64; 3]) -> [Complex64; 3] {
    let smaller = [RATING[1], RATING[2], RATING[2]];
    let pair = |k: usize| {
        let x_t = (VK[k] * VK[k] - VKR[k] * VKR[k]).sqrt() / 100.0;
        let k_t = 0.95 * C / (1.0 + 0.6 * x_t);
        let x = (vk[k] * vk[k] - vkr[k] * vkr[k]).sqrt();
        Complex64::new(vkr[k], x) * k_t * RATING[0] / smaller[k]
    };
    let (hm, ml, hl) = (pair(0), pair(1), pair(2));
    let per_unit = 0.01 * (RATED[0] * RATED[0] / RATING[0]) / (VN[0] * VN[0] / SN);
    [
        (hm + hl - ml) * 0.5 * per_unit,
        (hm + ml - hl) * 0.5 * per_unit,
        (hl + ml - hm) * 0.5 * per_unit,
    ]
}

/// The ratio of the medium- and of the low-voltage winding: what a voltage
/// at their bus is at the star point, both per unit.
fn ratio(k: usize) -> f64 {
    (RATED[0] / RATED[k]) / (VN[0] / VN[k])
}

/// The feeders at bus 0 and at bus 1, per unit at their own bus: positive,
/// then zero sequence. `Z1 = c Sb / S"k` at its `R/X`; `X0 = x0x X1`,
/// `R0 = r0x0 X0`.
fn feeders() -> [[Complex64; 2]; 2] {
    let x_hv = C * SN / 5000.0 / (1.0_f64 + 0.1 * 0.1).sqrt();
    let x_mv = C * SN / 500.0 / (1.0_f64 + 0.2 * 0.2).sqrt();
    [
        [
            Complex64::new(0.1 * x_hv, x_hv),
            Complex64::new(0.2 * x_mv, x_mv),
        ],
        [
            Complex64::new(0.2 * 2.0 * x_hv, 2.0 * x_hv),
            Complex64::new(0.3 * 1.5 * x_mv, 1.5 * x_mv),
        ],
    ]
}

/// Base current at bus `k` in kA.
fn base_ka(k: usize) -> f64 {
    SN / (3.0_f64.sqrt() * VN[k])
}

/// The positive-sequence impedance at the three buses, per unit at each:
/// the star with a feeder behind the high- and the medium-voltage leg.
fn z1() -> [Complex64; 3] {
    let [h, m, l] = star(VK, VKR);
    let [q_hv, q_mv] = feeders()[0];
    let (n_m, n_l) = (ratio(1), ratio(2));
    // an impedance at the 20 kV bus is n^2 times itself at the star point
    let behind_hv = h + q_hv;
    let behind_mv = m + q_mv * n_m * n_m;
    [
        parallel(q_hv, h + behind_mv),
        parallel(q_mv, (m + behind_hv) / (n_m * n_m)),
        (l + parallel(behind_hv, behind_mv)) / (n_l * n_l),
    ]
}

/// The current of a line-to-earth fault in kA from the sequence impedances
/// at the fault, per unit: three times `c / (2 Z1 + Z0)`.
fn line_to_earth(z1: Complex64, z0: Complex64, k: usize) -> f64 {
    3.0 * C / (z1 * 2.0 + z0).norm() * base_ka(k)
}

#[test]
fn earthed_star_earthed_star_delta_between_two_earthed_systems_by_hand() {
    let net = station("YNyn0d5", [0.0, 150.0]);
    let [h, m, l] = star(VK0, VKR0);
    let [q_hv, q_mv] = feeders()[1];
    let n_m = ratio(1);
    let z1 = z1();

    // A fault at the 110 kV bus: the feeder beside the high-voltage leg,
    // behind which the delta lies beside the medium-voltage leg and the
    // 20 kV feeder.
    let behind_mv = m + q_mv * n_m * n_m;
    let z0 = parallel(q_hv, h + parallel(l, behind_mv));
    let (bus, branches) = tables(&net, FaultKind::LineToEarth, 0);
    let base_z = VN[0] * VN[0] / SN;
    close(value(&bus, "rk0_ohm"), z0.re * base_z);
    close(value(&bus, "xk0_ohm"), z0.im * base_z);
    close(value(&bus, "rk_ohm"), z1[0].re * base_z);
    close(value(&bus, "xk_ohm"), z1[0].im * base_z);
    let ikss = line_to_earth(z1[0], z0, 0);
    close(value(&bus, "ikss_ka"), ikss);
    close(value(&bus, "ikss_e_ka"), ikss);
    close(value(&bus, "zero_path"), 2.0);
    // What the transformer carries of the zero sequence: the current of
    // the fault divides between the feeder and the transformer, and behind
    // the high-voltage leg between the delta and the 20 kV side.
    let i0 = C / (z1[0] * 2.0 + z0);
    let through = i0 * q_hv / (q_hv + h + parallel(l, behind_mv));
    let to_mv = through * l / (l + behind_mv);
    let t = &branches.trafo3ws;
    close(value(t, "ikss_e_hv_ka"), 3.0 * through.norm() * base_ka(0));
    // at the 20 kV bus the same current is n times as large per unit
    close(
        value(t, "ikss_e_mv_ka"),
        3.0 * to_mv.norm() * n_m * base_ka(1),
    );
    // nothing leaves the delta, and nothing is connected to it
    close(value(t, "ikss_e_lv_ka"), 0.0);
    close(value(t, "ikss_a_lv_ka"), 0.0);
    // The currents of a side are counted into the transformer. What the
    // transformer brings to the fault enters it at the 20 kV side and
    // leaves it at the 110 kV side: there it is counted against its sense.
    close(value(t, "ikss_e_mv_degree"), degrees(to_mv));
    close(value(t, "ikss_e_hv_degree"), degrees(-through));
    assert!((degrees(to_mv) - degrees(-through)).abs() > 170.0);

    // A fault at the 20 kV bus, per unit there: the feeder beside the
    // medium-voltage leg, behind which the delta lies beside the
    // high-voltage leg and the 110 kV feeder.
    let behind_hv = h + q_hv;
    let z0 = parallel(q_mv, (m + parallel(l, behind_hv)) / (n_m * n_m));
    let (bus, branches) = tables(&net, FaultKind::LineToEarth, 1);
    let base_z = VN[1] * VN[1] / SN;
    close(value(&bus, "rk0_ohm"), z0.re * base_z);
    close(value(&bus, "xk0_ohm"), z0.im * base_z);
    close(value(&bus, "rk_ohm"), z1[1].re * base_z);
    close(value(&bus, "xk_ohm"), z1[1].im * base_z);
    let ikss = line_to_earth(z1[1], z0, 1);
    close(value(&bus, "ikss_ka"), ikss);
    let i0 = C / (z1[1] * 2.0 + z0);
    let transformer = (m + parallel(l, behind_hv)) / (n_m * n_m);
    let through = i0 * q_mv / (q_mv + transformer);
    let to_hv = through / n_m * l / (l + behind_hv);
    let t = &branches.trafo3ws;
    close(value(t, "ikss_e_mv_ka"), 3.0 * through.norm() * base_ka(1));
    close(value(t, "ikss_e_hv_ka"), 3.0 * to_hv.norm() * base_ka(0));
    close(value(t, "ikss_e_lv_ka"), 0.0);
    // now it enters at the 110 kV side and leaves at the 20 kV side
    close(value(t, "ikss_e_hv_degree"), degrees(to_hv));
    close(value(t, "ikss_e_mv_degree"), degrees(-through));
    // the positive sequence divides in the same way between the feeder
    // and the transformer, with the positive-sequence impedances
    let [p_h, p_m, _] = star(VK, VKR);
    let [f_hv, f_mv] = feeders()[0];
    let i1 = i0 * f_mv / (f_mv + (p_m + p_h + f_hv) / (n_m * n_m));
    close(value(t, "ikss_1_mv_ka"), i1.norm() * base_ka(1));
    close(value(t, "ikss_2_mv_ka"), i1.norm() * base_ka(1));
    close(value(t, "ikss_1_hv_ka"), i1.norm() / n_m * base_ka(0));

    // A fault at the 10 kV bus, behind the delta: zero-sequence current
    // has no way back, and a line-to-earth fault draws nothing.
    let (bus, _) = tables(&net, FaultKind::LineToEarth, 2);
    assert_eq!(value(&bus, "rk0_ohm"), f64::INFINITY);
    close(value(&bus, "ikss_ka"), 0.0);
    close(value(&bus, "zero_path"), 0.0);
    close(value(&bus, "xk_ohm"), z1[2].im * VN[2] * VN[2] / SN);
    // two lines to earth there are two lines to each other
    let (bus, _) = tables(&net, FaultKind::LineToLineToEarth, 2);
    let two = 3.0_f64.sqrt() * C / (z1[2] * 2.0).norm() * base_ka(2);
    close(value(&bus, "ikss_ka"), two);
    close(value(&bus, "ikss_e_ka"), 0.0);
}

#[test]
fn two_lines_and_two_lines_to_earth_at_a_three_winding_transformer_by_hand() {
    let net = station("YNyn0d5", [0.0, 150.0]);
    let [h, m, l] = star(VK0, VKR0);
    let [q_hv, q_mv] = feeders()[1];
    let n_m = ratio(1);
    let z1 = z1()[1];
    let z0 = parallel(q_mv, (m + parallel(l, h + q_hv)) / (n_m * n_m));

    // two lines: sqrt(3) c / (Z1 + Z2), with Z2 = Z1
    let (bus, _) = tables(&net, FaultKind::LineToLine, 1);
    close(
        value(&bus, "ikss_ka"),
        3.0_f64.sqrt() * C / (z1 * 2.0).norm() * base_ka(1),
    );
    close(value(&bus, "ikss_a_ka"), 0.0);
    close(value(&bus, "ikss_e_ka"), 0.0);

    // two lines to earth: I1 = c / (Z1 + Z2 Z0 / (Z2 + Z0)), which divides
    // between the negative and the zero sequence by their admittances
    let i1 = C / (z1 + parallel(z1, z0));
    let i2 = -i1 * z0 / (z1 + z0);
    let i0 = -i1 * z1 / (z1 + z0);
    let a = Complex64::from_polar(1.0, 2.0 * PI / 3.0);
    let line_b = i0 + a * a * i1 + a * i2;
    let line_c = i0 + a * i1 + a * a * i2;
    let (bus, branches) = tables(&net, FaultKind::LineToLineToEarth, 1);
    close(value(&bus, "ikss_b_ka"), line_b.norm() * base_ka(1));
    close(value(&bus, "ikss_c_ka"), line_c.norm() * base_ka(1));
    close(
        value(&bus, "ikss_ka"),
        line_b.norm().max(line_c.norm()) * base_ka(1),
    );
    close(value(&bus, "ikss_a_ka"), 0.0);
    close(value(&bus, "ikss_e_ka"), 3.0 * i0.norm() * base_ka(1));
    // the share of the transformer in the earth current, as for one line
    let transformer = (m + parallel(l, h + q_hv)) / (n_m * n_m);
    let through = i0 * q_mv / (q_mv + transformer);
    close(
        value(&branches.trafo3ws, "ikss_e_mv_ka"),
        3.0 * through.norm() * base_ka(1),
    );
}

#[test]
fn a_neutral_impedance_from_the_earthing_table_by_hand() {
    // 8 + 2j ohm between the neutral of the 20 kV winding and earth
    let zn = Complex64::new(8.0, 2.0);
    let row = |closed: bool| {
        filled(Earthing {
            index: vec![7],
            element_type: vec![Some("trafo3w".into())],
            element: vec![0],
            side: vec![Some("mv".into())],
            rn_ohm: vec![zn.re],
            xn_ohm: vec![zn.im],
            closed: vec![closed],
            ..Earthing::default()
        })
    };
    let mut net = station("YNyn0d5", [0.0, 150.0]);
    net.earthings = row(true);
    let [h, m, l] = star(VK0, VKR0);
    let [q_hv, q_mv] = feeders()[1];
    let n_m = ratio(1);
    let z1 = z1();
    // Three times the impedance, on the 4 ohm of the 20 kV bus, in series
    // with the winding there; no K_T on it. The positive sequence does not
    // know it.
    let neutral = zn * 3.0 / (VN[1] * VN[1] / SN);
    let transformer = (m + parallel(l, h + q_hv)) / (n_m * n_m) + neutral;
    let z0 = parallel(q_mv, transformer);
    let (bus, branches) = tables(&net, FaultKind::LineToEarth, 1);
    let base_z = VN[1] * VN[1] / SN;
    close(value(&bus, "rk0_ohm"), z0.re * base_z);
    close(value(&bus, "xk0_ohm"), z0.im * base_z);
    close(value(&bus, "rk_ohm"), z1[1].re * base_z);
    close(value(&bus, "xk_ohm"), z1[1].im * base_z);
    close(value(&bus, "ikss_ka"), line_to_earth(z1[1], z0, 1));
    // the neutral carries three times the zero-sequence current of its
    // winding, and the impedance has the voltage that current raises
    let i0 = C / (z1[1] * 2.0 + z0);
    let through = 3.0 * (i0 * q_mv / (q_mv + transformer)).norm() * base_ka(1);
    close(value(&branches.trafo3ws, "ikss_e_mv_ka"), through);
    close(value(&branches.earthings, "ikss_e_ka"), through);
    close(value(&branches.earthings, "vm_n_kv"), through * zn.norm());
    assert!(through > 0.5);

    // seen from the 110 kV bus the impedance is behind the ratio
    let behind_mv = m + (q_mv + neutral) * n_m * n_m;
    let z0 = parallel(q_hv, h + parallel(l, behind_mv));
    let (bus, _) = tables(&net, FaultKind::LineToEarth, 0);
    close(value(&bus, "ikss_ka"), line_to_earth(z1[0], z0, 0));

    // The disconnector open: the 20 kV winding is an isolated star. The
    // 20 kV bus has its feeder only; the 110 kV bus the leg and the delta.
    net.earthings = row(false);
    let (bus, branches) = tables(&net, FaultKind::LineToEarth, 1);
    close(value(&bus, "rk0_ohm"), q_mv.re * base_z);
    close(value(&bus, "xk0_ohm"), q_mv.im * base_z);
    close(value(&bus, "ikss_ka"), line_to_earth(z1[1], q_mv, 1));
    close(value(&branches.trafo3ws, "ikss_e_mv_ka"), 0.0);
    // a row that is not in effect holds nothing
    assert!(value(&branches.earthings, "ikss_e_ka").is_nan());
    let (bus, _) = tables(&net, FaultKind::LineToEarth, 0);
    close(
        value(&bus, "ikss_ka"),
        line_to_earth(z1[0], parallel(q_hv, h + l), 0),
    );
}

#[test]
fn a_neutral_reactor_limits_the_current_to_about_the_voltage_over_three_times_it() {
    // A 115/10.5/10.5 kV transformer in Yyn0d5 between buses of 110, 10
    // and 10 kV, fed at 110 kV, with a reactor of 100 ohm at the neutral of
    // its medium-voltage winding: the only way back from the 10 kV bus.
    let mut net = station("Yyn0d5", [0.0, 150.0]);
    net.buses.vn_kv = vec![110.0, 10.0, 10.0];
    net.trafo3ws.vn_mv_kv = vec![10.5];
    net.ext_grids = filled(ExtGrid {
        index: vec![0],
        bus: vec![0],
        vm_pu: vec![1.0],
        s_sc_max_mva: vec![5000.0],
        rx_max: vec![0.1],
        x0x_max: vec![2.0],
        r0x0_max: vec![0.2],
        ..ExtGrid::default()
    });
    net.earthings = filled(Earthing {
        index: vec![0],
        element_type: vec![Some("trafo3w".into())],
        element: vec![0],
        side: vec![Some("mv".into())],
        xn_ohm: vec![100.0],
        ..Earthing::default()
    });
    // Per unit at the 10 kV bus (1 ohm base). The legs of `star` are at
    // the star point, behind the ratio (115 / 10.5) / (110 / 10).
    let n = (115.0 / 10.5) / 11.0;
    let [p_h, p_m, _] = star(VK, VKR);
    let [_, m, l] = star(VK0, VKR0);
    let feeder = feeders()[0][0];
    let z1 = (feeder + p_h + p_m) / (n * n);
    let z0 = (m + l) / (n * n) + Complex64::new(0.0, 300.0);
    let expected = 3.0 * C / (z1 * 2.0 + z0).norm() * SN / (3.0_f64.sqrt() * 10.0);
    let (bus, branches) = tables(&net, FaultKind::LineToEarth, 1);
    close(value(&bus, "ikss_ka"), expected);
    close(value(&branches.earthings, "ikss_e_ka"), expected);
    close(value(&branches.earthings, "vm_n_kv"), expected * 100.0);
    // sqrt(3) * 1.1 * 10 kV / 300 ohm = 0.0635 kA, less what the
    // transformer and the feeder add to 300 ohm
    let rough = 3.0_f64.sqrt() * C * 10.0 / 300.0;
    assert!(expected < rough && expected > 0.99 * rough, "{expected}");
    // bolted to earth it would be some hundred times that
    net.earthings.xn_ohm = vec![0.0];
    let (bus, _) = tables(&net, FaultKind::LineToEarth, 1);
    assert!(value(&bus, "ikss_ka") > 100.0 * expected);
}

#[test]
fn a_delta_at_the_high_voltage_side_by_hand() {
    // Dyn5yn5: the 115 kV delta at a bus of 110 kV is earth at the star
    // point; the two stars turn alike, and pass zero sequence between them.
    let mut net = station("Dyn5yn5", [150.0, 150.0]);
    let [h, m, l] = star(VK0, VKR0);
    let [q_hv, q_mv] = feeders()[1];
    let (n_m, n_l) = (ratio(1), ratio(2));
    let z1 = z1();

    // the 110 kV bus sees its feeder only
    let (bus, branches) = tables(&net, FaultKind::LineToEarth, 0);
    close(value(&bus, "ikss_ka"), line_to_earth(z1[0], q_hv, 0));
    close(value(&branches.trafo3ws, "ikss_e_hv_ka"), 0.0);

    // the 20 kV bus: nothing is connected at 10 kV, so behind the
    // medium-voltage leg there is the delta
    let z0 = parallel(q_mv, (m + h) / (n_m * n_m));
    let (bus, _) = tables(&net, FaultKind::LineToEarth, 1);
    let base_z = VN[1] * VN[1] / SN;
    close(value(&bus, "rk0_ohm"), z0.re * base_z);
    close(value(&bus, "xk0_ohm"), z0.im * base_z);
    close(value(&bus, "ikss_ka"), line_to_earth(z1[1], z0, 1));

    // the 10 kV bus: the low-voltage leg, behind it the delta beside the
    // medium-voltage leg with the 20 kV feeder
    let behind_mv = m + q_mv * n_m * n_m;
    let z0 = (l + parallel(h, behind_mv)) / (n_l * n_l);
    let (bus, branches) = tables(&net, FaultKind::LineToEarth, 2);
    let base_z = VN[2] * VN[2] / SN;
    close(value(&bus, "rk0_ohm"), z0.re * base_z);
    close(value(&bus, "xk0_ohm"), z0.im * base_z);
    let ikss = line_to_earth(z1[2], z0, 2);
    close(value(&bus, "ikss_ka"), ikss);
    // all of it comes through the low-voltage winding, part of it from
    // the 20 kV side
    let t = &branches.trafo3ws;
    close(value(t, "ikss_e_lv_ka"), ikss);
    close(value(t, "ikss_a_lv_ka"), ikss);
    let i0 = C / (z1[2] * 2.0 + z0);
    let from_mv = i0 / n_l * h / (h + behind_mv);
    close(
        value(t, "ikss_e_mv_ka"),
        3.0 * from_mv.norm() * n_m * base_ka(1),
    );
    close(value(t, "ikss_e_hv_ka"), 0.0);
    // behind the delta the current of the fault is in two lines
    let mut hv = ["a", "b", "c"].map(|p| value(t, &format!("ikss_{p}_hv_ka")));
    hv.sort_by(f64::total_cmp);
    assert!(hv[0] < 1e-9 * hv[2] && (hv[1] - hv[2]).abs() < 1e-9 * hv[2]);

    // with the medium-voltage winding turned the other way the zero
    // sequence changes its sign on the way, and nothing else changes
    net.trafo3ws.vector_group = vec![Some("Dyn11yn5".into())];
    net.trafo3ws.shift_mv_degree = vec![330.0];
    let (bus, branches) = tables(&net, FaultKind::LineToEarth, 2);
    close(value(&bus, "ikss_ka"), ikss);
    close(
        value(&branches.trafo3ws, "ikss_e_mv_ka"),
        3.0 * from_mv.norm() * n_m * base_ka(1),
    );
}

#[test]
fn a_transformer_whose_star_point_floats_is_open() {
    let z1 = z1();
    let [q_hv, q_mv] = feeders()[1];
    // no earthed star, or one that no second winding answers
    for (group, shifts) in [
        ("Yy0d5", [0.0, 150.0]),
        ("Dy5y5", [150.0, 150.0]),
        ("YNy0y0", [0.0, 0.0]),
    ] {
        let mut net = station(group, shifts);
        // none of its zero-sequence data are read
        net.trafo3ws.vk0_hv_percent = vec![f64::NAN];
        net.trafo3ws.vkr0_mv_percent = vec![f64::NAN];
        let (bus, branches) = tables(&net, FaultKind::LineToEarth, 0);
        close(value(&bus, "ikss_ka"), line_to_earth(z1[0], q_hv, 0));
        for side in ["hv", "mv", "lv"] {
            close(value(&branches.trafo3ws, &format!("ikss_e_{side}_ka")), 0.0);
        }
        let (bus, _) = tables(&net, FaultKind::LineToEarth, 1);
        close(value(&bus, "ikss_ka"), line_to_earth(z1[1], q_mv, 1));
        // a bus that zero-sequence current cannot return from: as without
        // the transformer
        let (bus, _) = tables(&net, FaultKind::LineToEarth, 2);
        assert_eq!(value(&bus, "rk0_ohm"), f64::INFINITY);
        close(value(&bus, "ikss_ka"), 0.0);
        close(value(&bus, "zero_path"), 0.0);
    }
    // an impedance at a neutral that carries nothing: the row is in
    // effect, and its current is zero
    let mut net = station("YNy0y0", [0.0, 0.0]);
    net.earthings = filled(Earthing {
        index: vec![0],
        element_type: vec![Some("trafo3w".into())],
        element: vec![0],
        side: vec![Some("hv".into())],
        rn_ohm: vec![40.0],
        ..Earthing::default()
    });
    let (_, branches) = tables(&net, FaultKind::LineToEarth, 0);
    assert_eq!(value(&branches.earthings, "ikss_e_ka"), 0.0);
    assert_eq!(value(&branches.earthings, "vm_n_kv"), 0.0);
}

#[test]
fn the_voltages_behind_a_three_winding_transformer_by_hand() {
    // With the low-voltage winding and its bus at 10 kV, and at 6 kV: in
    // per unit nothing changes, since nothing is connected there. At 6 kV
    // the ratio of that winding, (110 / 6) * (6 / 110), is 1 to rounding
    // only; it is the nominal ratio all the same, and the voltages are
    // written.
    for lv_kv in [10.0, 6.0] {
        the_voltages_with_the_low_voltage_side_at(lv_kv);
    }
}

fn the_voltages_with_the_low_voltage_side_at(lv_kv: f64) {
    // Rated voltages equal to the nominal ones, as the voltages need.
    let mut net = station("YNyn0d5", [0.0, 150.0]);
    net.buses.vn_kv[2] = lv_kv;
    net.trafo3ws.vn_hv_kv = vec![110.0];
    net.trafo3ws.vn_mv_kv = vec![20.0];
    net.trafo3ws.vn_lv_kv = vec![lv_kv];
    // the star on the base of 110 kV with rated 110 kV: 115^2 out, 110^2 in
    let rated = |z: [Complex64; 3]| z.map(|z| z * (110.0 * 110.0) / (115.0 * 115.0));
    let [p_h, p_m, _] = rated(star(VK, VKR));
    let [h, m, l] = rated(star(VK0, VKR0));
    let [[f_hv, f_mv], [q_hv, q_mv]] = feeders();
    // a line-to-earth fault at the 20 kV bus
    let z1 = parallel(f_mv, p_m + p_h + f_hv);
    let transformer = m + parallel(l, h + q_hv);
    let z0 = parallel(q_mv, transformer);
    let i = C / (z1 * 2.0 + z0);
    // what comes through the transformer in each sequence
    let i1 = i * f_mv / (f_mv + p_m + p_h + f_hv);
    let i0 = i * q_mv / (q_mv + transformer);
    let i0_hv = i0 * l / (l + h + q_hv);
    let (_, branches) = tables(&net, FaultKind::LineToEarth, 1);
    let v = &branches.voltages;
    let at = |column: &str, bus: usize| v.column(column).unwrap()[bus];
    // an angle between -180 and 180 degrees
    let wrap = |angle: f64| angle - 360.0 * (angle / 360.0).round();
    // The star point: the source voltage less the drop to it. Nothing
    // flows in the low-voltage leg, so the 10 kV bus has the voltage of
    // the star point, turned back by 150 degrees in the positive sequence
    // and forward in the negative.
    let v1 = C - i1 * (f_hv + p_h);
    let v2 = -i1 * (f_hv + p_h);
    close(at("vm_1_pu", 2), v1.norm());
    close(at("va_1_degree", 2), wrap(degrees(v1) - 150.0));
    close(at("vm_2_pu", 2), v2.norm());
    close(at("va_2_degree", 2), wrap(degrees(v2) + 150.0));
    // behind the delta the neutral floats: no zero-sequence voltage and no
    // voltages to earth
    assert!(at("vm_0_pu", 2).is_nan() && at("vm_a_pu", 2).is_nan());
    // the 110 kV bus: no turn; its zero-sequence voltage is what the
    // zero-sequence current raises across the feeder
    let v1 = C - i1 * f_hv;
    let v0 = -i0_hv * q_hv;
    close(at("vm_1_pu", 0), v1.norm());
    close(at("va_1_degree", 0), degrees(v1));
    close(at("vm_0_pu", 0), v0.norm());
    close(at("va_0_degree", 0), degrees(v0));
    let v2 = -i1 * f_hv;
    let line_a = v0 + v1 + v2;
    close(at("vm_a_pu", 0), line_a.norm());
    // the faulted bus: no voltage in the faulted line
    close(at("vm_a_pu", 1), 0.0);
}

#[test]
fn a_winding_at_a_bus_out_of_service_has_no_currents_and_its_neutral_no_row_in_effect() {
    // The 20 kV bus out of service, and with it the feeder there and the
    // medium-voltage winding with the impedance at its neutral.
    let mut net = station("YNyn0d5", [0.0, 150.0]);
    net.buses.in_service[1] = false;
    net.earthings = filled(Earthing {
        index: vec![4, 5],
        element_type: vec![Some("trafo3w".into()); 2],
        element: vec![0, 0],
        side: vec![Some("mv".into()), Some("hv".into())],
        rn_ohm: vec![8.0, 0.0],
        xn_ohm: vec![2.0, 0.0],
        ..Earthing::default()
    });
    // What is left: the 110 kV feeder, and behind the high-voltage leg the
    // delta. Nothing is behind the transformer in the positive sequence.
    let [h, _, l] = star(VK0, VKR0);
    let [f_hv, _] = feeders()[0];
    let [q_hv, _] = feeders()[1];
    let z0 = parallel(q_hv, h + l);
    let (bus, branches) = tables(&net, FaultKind::LineToEarth, 0);
    let ikss = line_to_earth(f_hv, z0, 0);
    close(value(&bus, "ikss_ka"), ikss);
    let through = 3.0 * (C / (f_hv * 2.0 + z0) * q_hv / (q_hv + h + l)).norm() * base_ka(0);
    let t = &branches.trafo3ws;
    close(value(t, "ikss_e_hv_ka"), through);
    // a few percent of the fault's current, beside a feeder of 5000 MVA
    assert!(through > 0.01 * ikss && through < 0.1 * ikss);
    // every column of the side at the bus out of service is NaN, and no
    // column of the two other sides
    for quantity in ["a", "b", "c", "e", "1", "2"] {
        for unit in ["ka", "degree"] {
            let column = |side: &str| value(t, &format!("ikss_{quantity}_{side}_{unit}"));
            assert!(column("mv").is_nan(), "{quantity} {unit}");
            assert!(column("hv").is_finite(), "{quantity} {unit}");
            assert!(column("lv").is_finite(), "{quantity} {unit}");
        }
    }
    assert_eq!(value(t, "ikss_e_lv_ka"), 0.0);
    // the row of the winding that is not there is not in effect; the row of
    // the high-voltage winding carries what that winding carries
    let earthing = |column: &str, row: usize| branches.earthings.column(column).unwrap()[row];
    for column in ["ikss_e_ka", "ikss_e_degree", "vm_n_kv"] {
        assert!(earthing(column, 0).is_nan(), "{column}");
    }
    close(earthing("ikss_e_ka", 1), through);
    assert_eq!(earthing("vm_n_kv", 1), 0.0);
}

#[test]
fn two_transformers_each_with_its_own_neutral_impedance_by_hand() {
    // Two transformers alike, side by side between the same three buses,
    // in Yyn0d5: the 20 kV winding of each is earthed through an impedance
    // of its own, and nothing else of them reaches earth but the delta.
    // Their labels are not their positions.
    let mut net = station("Yyn0d5", [0.0, 150.0]);
    let one = net.trafo3ws.clone();
    for spec in <Trafo3w as Table>::COLUMNS {
        let twice = match one.column(spec.name).unwrap() {
            Column::Float(v) => Column::Float([v.clone(), v].concat()),
            Column::Int(v) => Column::Int([v.clone(), v].concat()),
            Column::Bool(v) => Column::Bool([v.clone(), v].concat()),
            Column::Text(v) => Column::Text([v.clone(), v].concat()),
        };
        net.trafo3ws.set_column(spec.name, twice).unwrap();
    }
    net.trafo3ws.index = vec![7, 3];
    let zn = [Complex64::new(8.0, 2.0), Complex64::new(1.0, 5.0)];
    net.earthings = filled(Earthing {
        index: vec![11, 12],
        element_type: vec![Some("trafo3w".into()); 2],
        element: vec![3, 7],
        side: vec![Some("mv".into()); 2],
        rn_ohm: vec![zn[0].re, zn[1].re],
        xn_ohm: vec![zn[0].im, zn[1].im],
        ..Earthing::default()
    });
    let [p_h, p_m, _] = star(VK, VKR);
    let [_, m, l] = star(VK0, VKR0);
    let [[f_hv, f_mv], [_, q_mv]] = feeders();
    let n = ratio(1);
    // Per unit at the 20 kV bus. Positive sequence: the two transformers
    // are half of one. Zero sequence: each is its medium-voltage leg and
    // its delta, with three times its own impedance on the 4 ohm of the bus.
    let z1 = parallel(f_mv, ((p_m + p_h) * 0.5 + f_hv) / (n * n));
    let transformer = zn.map(|zn| (m + l) / (n * n) + zn * 3.0 / (VN[1] * VN[1] / SN));
    let y0 = q_mv.inv() + transformer[0].inv() + transformer[1].inv();
    let z0 = y0.inv();
    let (bus, branches) = tables(&net, FaultKind::LineToEarth, 1);
    let base_z = VN[1] * VN[1] / SN;
    close(value(&bus, "rk_ohm"), z1.re * base_z);
    close(value(&bus, "xk_ohm"), z1.im * base_z);
    close(value(&bus, "rk0_ohm"), z0.re * base_z);
    close(value(&bus, "xk0_ohm"), z0.im * base_z);
    close(value(&bus, "ikss_ka"), line_to_earth(z1, z0, 1));
    // the current to earth divides by the admittances; row 11 is at
    // transformer 3, the second in the table, row 12 at transformer 7
    let i0 = C / (z1 * 2.0 + z0);
    let neutral = transformer.map(|z| 3.0 * (i0 * z.inv() / y0).norm() * base_ka(1));
    assert!((neutral[0] - neutral[1]).abs() > 0.1 * neutral[0]);
    let at = |table: &ResultTable, column: &str, row: usize| table.column(column).unwrap()[row];
    for row in 0..2 {
        close(at(&branches.earthings, "ikss_e_ka", row), neutral[row]);
        close(
            at(&branches.earthings, "vm_n_kv", row),
            neutral[row] * zn[row].norm(),
        );
        close(
            at(&branches.trafo3ws, "ikss_e_mv_ka", 1 - row),
            neutral[row],
        );
    }
}

/// A 20 kV feeder at bus 0 and an impedance element of 40 MVA to bus 1,
/// whose zero-sequence impedance differs in the two directions.
fn with_impedance() -> Network {
    Network {
        sn_mva: SN,
        buses: filled(Bus {
            index: vec![0, 1],
            vn_kv: vec![20.0, 20.0],
            ..Bus::default()
        }),
        ext_grids: filled(ExtGrid {
            index: vec![0],
            bus: vec![0],
            vm_pu: vec![1.0],
            s_sc_max_mva: vec![500.0],
            rx_max: vec![0.2],
            x0x_max: vec![1.5],
            r0x0_max: vec![0.3],
            ..ExtGrid::default()
        }),
        impedances: filled(Impedance {
            index: vec![0],
            from_bus: vec![0],
            to_bus: vec![1],
            rft_pu: vec![0.02],
            xft_pu: vec![0.1],
            rtf_pu: vec![0.02],
            xtf_pu: vec![0.1],
            sn_mva: vec![40.0],
            rft0_pu: vec![0.05],
            xft0_pu: vec![0.3],
            rtf0_pu: vec![0.07],
            xtf0_pu: vec![0.35],
            gf0_pu: vec![0.0],
            bf0_pu: vec![0.0],
            gt0_pu: vec![0.0],
            bt0_pu: vec![0.0],
            ..Impedance::default()
        }),
        ..Network::default()
    }
}

#[test]
fn an_impedance_element_that_differs_in_its_two_directions_by_hand() {
    let net = with_impedance();
    let [f, q] = [feeders()[0][1], feeders()[1][1]];
    // per unit of 40 MVA on 100 MVA: times 2.5
    let z1 = f + Complex64::new(0.02, 0.1) * 2.5;
    let forward = Complex64::new(0.05, 0.3) * 2.5;
    let backward = Complex64::new(0.07, 0.35) * 2.5;
    // The element takes Vf / forward - Vt / forward at its from-side and
    // Vt / backward - Vf / backward at its to-side. With the feeder q at
    // the from-side and one unit of current into the to-side:
    //   Vf (1/q + 1/forward) = Vt / forward,  (Vt - Vf) / backward = 1,
    // so Vt = backward + backward q / forward.
    let z0 = backward + backward * q / forward;
    let (bus, _) = tables(&net, FaultKind::LineToEarth, 1);
    let base_z = 20.0 * 20.0 / SN;
    close(value(&bus, "rk0_ohm"), z0.re * base_z);
    close(value(&bus, "xk0_ohm"), z0.im * base_z);
    close(value(&bus, "rk_ohm"), z1.re * base_z);
    close(value(&bus, "xk_ohm"), z1.im * base_z);
    close(value(&bus, "ikss_ka"), line_to_earth(z1, z0, 1));
    // it is not the positive-sequence element, and not symmetric
    assert!((z0 - (q + backward)).norm() > 0.01 && (z0 - (q + forward)).norm() > 0.01);
    // at the from-side the element hangs open: the feeder alone (the base
    // current is that of 20 kV at either bus)
    let (bus, _) = tables(&net, FaultKind::LineToEarth, 0);
    close(value(&bus, "ikss_ka"), line_to_earth(f, q, 1));

    // admittances to earth at its ends: per unit of 40 MVA, divided by 2.5
    let mut net = with_impedance();
    net.impedances.rtf0_pu = vec![0.05];
    net.impedances.xtf0_pu = vec![0.3];
    net.impedances.bf0_pu = vec![0.02];
    net.impedances.gt0_pu = vec![0.01];
    net.impedances.bt0_pu = vec![0.03];
    let at_from = Complex64::new(0.0, 0.02) / 2.5;
    let at_to = Complex64::new(0.01, 0.03) / 2.5;
    // from the to-side: its admittance beside the series impedance, behind
    // which the feeder lies beside the admittance of the from-side
    let z0 = (at_to + (forward + (q.inv() + at_from).inv()).inv()).inv();
    let (bus, _) = tables(&net, FaultKind::LineToEarth, 1);
    close(value(&bus, "rk0_ohm"), z0.re * base_z);
    close(value(&bus, "xk0_ohm"), z0.im * base_z);
    close(value(&bus, "ikss_ka"), line_to_earth(z1, z0, 1));
}

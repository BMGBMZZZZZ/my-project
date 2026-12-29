//! The result tables of unbalanced faults against what is known without a
//! program: how a delta-star transformer spreads the currents of a fault
//! over the lines of its other side, and how the current of a line-to-earth
//! fault divides between a neutral resistor and the capacitance of a cable.

#![cfg(any(feature = "faer", feature = "klu"))]

use std::f64::consts::PI;

use perunit::compile::ResultTable;
use perunit::compile::sequence::{SequenceNetworks, compile_sequence};
use perunit::compile::sequence_results::{
    SequenceBranchFault, SequenceBranchResults, SequenceFaultValues,
};
use perunit::compile::short_circuit::{Currents, PeakMethod, ShortCircuitOptions};
use perunit::model::{Bus, Earthing, ExtGrid, Line, Network, Table, Trafo};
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
    peak: true,
    thermal_s: Some(1.0),
};

/// The tables of a fault of `kind` at `bus`.
fn tables(net: &Network, kind: FaultKind, bus: i64) -> (ResultTable, SequenceBranchResults) {
    let seq: SequenceNetworks = compile_sequence(net, &ShortCircuitOptions::default()).unwrap();
    let rows = seq.rows_of(&[bus]);
    let study = solve_unbalanced::<DefaultLu>(&seq.problem(), kind, &rows, true).unwrap();
    let fault = &study.faults[0];
    let values = SequenceFaultValues {
        kind,
        z: fault.z,
        z0: fault.z0,
        i: fault.i,
        source_voltage: study.sources.magnitudes[fault.row],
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
            source_voltages: &study.sources.voltages,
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

/// A 110 kV feeder, a 110/20 kV transformer of 25 MVA in Dyn1, 10 km of
/// 20 kV line without capacitance from bus 1 to bus 2.
fn delta_star() -> Network {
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
            vm_pu: vec![1.0],
            s_sc_max_mva: vec![5000.0],
            rx_max: vec![0.1],
            x0x_max: vec![1.0],
            r0x0_max: vec![0.1],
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
            vkr_percent: vec![0.4],
            pfe_kw: vec![0.0],
            i0_percent: vec![0.0],
            shift_degree: vec![30.0],
            vector_group: vec![Some("Dyn1".into())],
            vk0_percent: vec![12.0],
            vkr0_percent: vec![0.4],
            ..Trafo::default()
        }),
        lines: filled(Line {
            index: vec![0],
            from_bus: vec![1],
            to_bus: vec![2],
            length_km: vec![10.0],
            r_ohm_per_km: vec![0.12],
            x_ohm_per_km: vec![0.39],
            c_nf_per_km: vec![0.0],
            r0_ohm_per_km: vec![0.5],
            x0_ohm_per_km: vec![1.5],
            c0_nf_per_km: vec![0.0],
            ..Line::default()
        }),
        ..Network::default()
    }
}

#[test]
fn a_line_to_earth_fault_behind_a_delta_star_transformer_is_in_two_lines_before_it() {
    let (bus, branches) = tables(&delta_star(), FaultKind::LineToEarth, 2);
    let ikss = value(&bus, "ikss_ka");
    assert!(ikss > 1.0);
    close(value(&bus, "ikss_a_ka"), ikss);
    close(value(&bus, "ikss_b_ka"), 0.0);
    close(value(&bus, "ikss_c_ka"), 0.0);
    close(value(&bus, "ikss_e_ka"), ikss);
    close(value(&bus, "zero_path"), 2.0);

    // the line carries the fault current in its first phase, at both ends
    let line = &branches.lines;
    for end in ["from", "to"] {
        close(value(line, &format!("ikss_a_{end}_ka")), ikss);
        close(value(line, &format!("ikss_b_{end}_ka")), 0.0);
        close(value(line, &format!("ikss_c_{end}_ka")), 0.0);
        close(value(line, &format!("ikss_e_{end}_ka")), ikss);
        close(value(line, &format!("ikss_1_{end}_ka")), ikss / 3.0);
        close(value(line, &format!("ikss_2_{end}_ka")), ikss / 3.0);
    }
    close(value(line, "ikss_ka"), ikss);
    close(
        value(line, "ip_ka") / value(line, "ikss_ka"),
        value(&bus, "ip_ka") / ikss,
    );
    close(value(line, "ith_ka"), value(&bus, "ith_ka"));

    // The star side carries it in one line and in the neutral. The delta
    // side has no zero-sequence current: one winding carries the current,
    // and it lies between two lines.
    let trafo = &branches.trafos;
    close(value(trafo, "ikss_a_lv_ka"), ikss);
    close(value(trafo, "ikss_e_lv_ka"), ikss);
    close(value(trafo, "ikss_e_hv_ka"), 0.0);
    let before = ikss * 20.0 / 110.0 / 3.0_f64.sqrt();
    let mut hv = ["a", "b", "c"].map(|p| value(trafo, &format!("ikss_{p}_hv_ka")));
    hv.sort_by(f64::total_cmp);
    close(hv[0], 0.0);
    close(hv[1], before);
    close(hv[2], before);
    close(value(trafo, "ikss_ka"), ikss);
}

#[test]
fn a_line_to_line_fault_behind_a_delta_star_transformer_is_in_three_lines_before_it() {
    let (bus, branches) = tables(&delta_star(), FaultKind::LineToLine, 2);
    let ikss = value(&bus, "ikss_ka");
    close(value(&bus, "ikss_a_ka"), 0.0);
    close(value(&bus, "ikss_b_ka"), ikss);
    close(value(&bus, "ikss_c_ka"), ikss);
    close(value(&bus, "ikss_e_ka"), 0.0);
    close(value(&bus, "skss_mw"), ikss * 20.0 / 3.0_f64.sqrt());

    // two lines carry 1/sqrt(3) of the current by the ratio, the third both
    let trafo = &branches.trafos;
    let unit = ikss * 20.0 / 110.0 / 3.0_f64.sqrt();
    let mut hv = ["a", "b", "c"].map(|p| value(trafo, &format!("ikss_{p}_hv_ka")));
    hv.sort_by(f64::total_cmp);
    close(hv[0], unit);
    close(hv[1], unit);
    close(hv[2], 2.0 * unit);
    close(value(trafo, "ikss_e_hv_ka"), 0.0);
    close(value(trafo, "ikss_e_lv_ka"), 0.0);
    close(value(trafo, "ikss_1_hv_ka"), value(trafo, "ikss_2_hv_ka"));
}

#[test]
fn a_fault_of_two_lines_and_earth_returns_through_the_neutral() {
    let (bus, branches) = tables(&delta_star(), FaultKind::LineToLineToEarth, 2);
    let earth = value(&bus, "ikss_e_ka");
    assert!(earth > 0.1);
    close(value(&bus, "ikss_a_ka"), 0.0);
    close(value(&branches.trafos, "ikss_e_lv_ka"), earth);
    close(value(&branches.trafos, "ikss_e_hv_ka"), 0.0);
    close(value(&branches.lines, "ikss_e_from_ka"), earth);
}

const RN: f64 = 50.5;
const C0: f64 = 250e-9; // farad per km
const LENGTH: f64 = 5.0;

/// A 35 kV station behind a transformer in Yd: 5 km of cable from bus 1 to
/// bus 2, an earthing transformer of 6 ohm with 50.5 ohm at its neutral at
/// bus 1.
fn station(earthed: bool) -> Network {
    Network {
        sn_mva: 100.0,
        buses: filled(Bus {
            index: vec![0, 1, 2],
            vn_kv: vec![110.0, 35.0, 35.0],
            ..Bus::default()
        }),
        ext_grids: filled(ExtGrid {
            index: vec![0],
            bus: vec![0],
            vm_pu: vec![1.0],
            s_sc_max_mva: vec![5000.0],
            rx_max: vec![0.1],
            x0x_max: vec![f64::INFINITY],
            ..ExtGrid::default()
        }),
        trafos: filled(Trafo {
            index: vec![0],
            hv_bus: vec![0],
            lv_bus: vec![1],
            sn_mva: vec![50.0],
            vn_hv_kv: vec![110.0],
            vn_lv_kv: vec![35.0],
            vk_percent: vec![10.5],
            vkr_percent: vec![0.4],
            pfe_kw: vec![0.0],
            i0_percent: vec![0.0],
            shift_degree: vec![30.0],
            vector_group: vec![Some("Yd".into())],
            ..Trafo::default()
        }),
        lines: filled(Line {
            index: vec![0],
            from_bus: vec![1],
            to_bus: vec![2],
            length_km: vec![LENGTH],
            r_ohm_per_km: vec![0.08],
            x_ohm_per_km: vec![0.12],
            c_nf_per_km: vec![250.0],
            r0_ohm_per_km: vec![0.5],
            x0_ohm_per_km: vec![0.4],
            c0_nf_per_km: vec![C0 * 1e9],
            ..Line::default()
        }),
        earthings: filled(Earthing {
            index: vec![7],
            element_type: vec![Some("bus".into())],
            element: vec![1],
            x0_ohm: vec![6.0],
            rn_ohm: vec![RN],
            closed: vec![earthed],
            ..Earthing::default()
        }),
        ..Network::default()
    }
}

#[test]
fn the_current_of_an_earth_fault_divides_between_resistor_and_cable() {
    let (bus, branches) = tables(&station(true), FaultKind::LineToEarth, 2);
    let fault = value(&bus, "ikss_ka");
    close(value(&bus, "ikss_e_ka"), fault);

    // In ohm, seen from the fault at bus 2: half the capacitance of the
    // cable there, then the cable, then the other half beside the earthing
    // transformer with three times its resistor.
    let half = Complex64::new(0.0, 2.0 * PI * 50.0 * C0 * LENGTH / 2.0);
    let earthing = Complex64::new(3.0 * RN, 6.0);
    let at_bus_1 = (earthing.inv() + half).inv();
    let z0 = ((at_bus_1 + Complex64::new(0.5, 0.4) * LENGTH).inv() + half).inv();
    close(value(&bus, "rk0_ohm"), z0.re);
    close(value(&bus, "xk0_ohm"), z0.im);
    // the share that goes through the cable, and of that through the resistor
    let share = (Complex64::ONE - half * z0) * at_bus_1 / earthing;
    let through_resistor = fault * share.norm();
    let table = &branches.earthings;
    assert_eq!(table.index, [7]);
    close(value(table, "ikss_e_ka"), through_resistor);
    close(value(table, "vm_n_kv"), through_resistor * RN);
    // below the 440 A the resistor is rated for, and most of the fault's
    assert!(through_resistor < 0.44 && through_resistor > 0.95 * fault);
    // The cable carries the whole current at the fault, its own
    // capacitance included, and at the other end what the resistor takes.
    close(value(&branches.lines, "ikss_e_to_ka"), fault);
    close(value(&branches.lines, "ikss_e_from_ka"), through_resistor);
    // the transformer in Yd carries the positive and the negative sequence
    // only: a third of the current each, two lines alike at the 35 kV side
    let trafo = &branches.trafos;
    close(value(trafo, "ikss_e_lv_ka"), 0.0);
    close(value(trafo, "ikss_1_lv_ka"), fault / 3.0);
    close(value(trafo, "ikss_2_lv_ka"), fault / 3.0);
}

#[test]
fn an_isolated_station_has_the_capacitive_current_and_none_in_the_open_earthing() {
    let (bus, branches) = tables(&station(false), FaultKind::LineToEarth, 2);
    close(value(&bus, "zero_path"), 1.0);
    let fault = value(&bus, "ikss_ka");
    // about sqrt(3) c U omega C: 1.1 * 35 kV, 5 km of 250 nF/km
    let estimate = 3.0_f64.sqrt() * 1.1 * 35.0 * 2.0 * PI * 50.0 * C0 * LENGTH;
    assert!((fault / estimate - 1.0).abs() < 0.01, "{fault} {estimate}");
    assert!(value(&branches.earthings, "ikss_e_ka").is_nan());
    // all of it is the charging current of the cable, which nothing
    // feeds from the other end
    close(value(&branches.lines, "ikss_e_to_ka"), fault);
    close(value(&branches.lines, "ikss_e_from_ka"), 0.0);
}

fn at(table: &ResultTable, column: &str, row: usize) -> f64 {
    table.column(column).unwrap()[row]
}

/// The difference of two angles in degrees, as an angle.
fn turned(found: f64, expected: f64) -> f64 {
    let d = (found - expected).to_radians();
    d.sin().atan2(d.cos()).to_degrees().abs()
}

#[test]
fn the_voltages_of_a_line_to_earth_fault_follow_from_the_impedances() {
    let (bus, branches) = tables(&delta_star(), FaultKind::LineToEarth, 2);
    let v = &branches.voltages;
    assert_eq!(v.index, [0, 1, 2]);
    // at the fault: nothing in the faulted line; in the others
    // a^2 E - I0 (Z0 - Z1) and a E - I0 (Z0 - Z1), with E = c
    close(at(v, "vm_a_pu", 2), 0.0);
    let base_z = 20.0 * 20.0 / 100.0;
    let z1 = Complex64::new(value(&bus, "rk_ohm"), value(&bus, "xk_ohm")) / base_z;
    let z0 = Complex64::new(value(&bus, "rk0_ohm"), value(&bus, "xk0_ohm")) / base_z;
    let i0 = Complex64::new(1.1, 0.0) / (z1 * 2.0 + z0);
    let a = Complex64::from_polar(1.0, 2.0 * PI / 3.0);
    for (phase, turn) in [("b", a * a), ("c", a)] {
        let expected = turn * 1.1 - i0 * (z0 - z1);
        close(at(v, &format!("vm_{phase}_pu"), 2), expected.norm());
        assert!(
            turned(
                at(v, &format!("va_{phase}_degree"), 2),
                expected.arg().to_degrees()
            ) < 1e-9
        );
    }
    close(at(v, "vm_0_pu", 2), (z0 * i0).norm());
    close(
        at(v, "vm_1_pu", 2),
        (Complex64::new(1.1, 0.0) - z1 * i0).norm(),
    );
    close(at(v, "vm_2_pu", 2), (z1 * i0).norm());
    // Before the transformer no zero-sequence voltage comes from this
    // fault, and the positive sequence leads that behind it by 30 degrees.
    close(at(v, "vm_0_pu", 0), 0.0);
    assert!(turned(at(v, "va_1_degree", 0) - at(v, "va_1_degree", 1), 30.0) < 1.0);
    assert!(at(v, "vm_1_pu", 0) > at(v, "vm_1_pu", 1));

    // The current of the faulted line: out of the line at the fault, into
    // it at the other end, behind the source voltage by the angle of the
    // impedances.
    let line = &branches.lines;
    let angle = (i0 * 3.0).arg().to_degrees();
    assert!(turned(value(line, "ikss_a_from_degree"), angle) < 1e-9);
    assert!(turned(value(line, "ikss_e_from_degree"), angle) < 1e-9);
    assert!(turned(value(line, "ikss_a_to_degree"), angle + 180.0) < 1e-9);
    // What a directional earth-fault relay at the head of the line sees:
    // 3 I0 into the line against -U0 at its bus by the angle of the
    // zero-sequence impedance behind the relay, the transformer's.
    let behind = value(line, "ikss_e_from_degree") - (at(v, "va_0_degree", 1) + 180.0);
    let x_t = (0.12_f64 * 0.12 - 0.004 * 0.004).sqrt();
    assert!(turned(behind, -(x_t / 0.004).atan().to_degrees()) < 1e-6);
}

#[test]
fn an_isolated_neutral_takes_the_voltage_of_the_faulted_line() {
    let (_, branches) = tables(&station(false), FaultKind::LineToEarth, 2);
    let v = &branches.voltages;
    // the neutral is displaced by the whole voltage, the sound lines rise
    // to the voltage between lines: sqrt(3) c
    close(at(v, "vm_a_pu", 2), 0.0);
    for bus in [1, 2] {
        assert!((at(v, "vm_0_pu", bus) / 1.1 - 1.0).abs() < 1e-2);
        for phase in ["b", "c"] {
            let found = at(v, &format!("vm_{phase}_pu"), bus);
            assert!((found / (3.0_f64.sqrt() * 1.1) - 1.0).abs() < 1e-2);
        }
    }
    // the current into the capacitance of the cable leads U0 by 90 degrees
    let lead = value(&branches.lines, "ikss_e_to_degree") - at(v, "va_0_degree", 2);
    assert!(turned(lead, 90.0) < 0.1, "{lead}");
    // at 110 kV zero-sequence current has no way back: the neutral floats
    assert!(at(v, "vm_0_pu", 0).is_nan() && at(v, "vm_a_pu", 0).is_nan());
    assert!(at(v, "vm_1_pu", 0) > 1.0);
}

#[test]
fn a_fault_impedance_carries_the_voltage_of_the_faulted_line() {
    let net = delta_star();
    let options = ShortCircuitOptions {
        r_fault_ohm: 3.0,
        ..ShortCircuitOptions::default()
    };
    let seq = compile_sequence(&net, &options).unwrap();
    let rows = seq.rows_of(&[2]);
    let study =
        solve_unbalanced::<DefaultLu>(&seq.problem(), FaultKind::LineToEarth, &rows, true).unwrap();
    let fault = &study.faults[0];
    let values = SequenceFaultValues {
        kind: FaultKind::LineToEarth,
        z: fault.z,
        z0: fault.z0,
        i: fault.i,
        source_voltage: study.sources.magnitudes[fault.row],
        r_over_x_equivalent_frequency: fault.r_over_x_equivalent_frequency,
    };
    let [zero, positive, negative] = fault.transfer.as_ref().unwrap();
    let branches = seq.branch_results(
        &net,
        &SequenceBranchFault {
            row: fault.row,
            values,
            transfer: [zero, positive, negative],
            source_voltages: &study.sources.voltages,
        },
        &CURRENTS,
    );
    let bus = seq.bus_results(
        &net,
        &[2],
        FaultKind::LineToEarth,
        &|_| Some(values),
        &CURRENTS,
    );
    // U = R I, in kV to earth
    let volts = at(&branches.voltages, "vm_a_pu", 2) * 20.0 / 3.0_f64.sqrt();
    close(volts, 3.0 * value(&bus, "ikss_ka"));
}

#[test]
fn the_clock_number_decides_which_lines_carry_the_fault_before_the_transformer() {
    // By the balance of ampere-turns on each limb: the faulted winding of
    // the star (phase a) shares its limb with one winding of the delta,
    // which lies between two lines. Which two, and in which sense, is the
    // clock number: Dy1 between A and C, Dy5 between B and A, Dy11 between
    // A and B, the first named carrying the current towards the fault.
    for (group, shift, without, towards) in [
        ("Dyn1", 30.0, "b", "a"),
        ("Dyn5", 150.0, "c", "b"),
        ("Dyn11", 330.0, "c", "a"),
        ("Dyn11", -30.0, "c", "a"),
    ] {
        let mut net = delta_star();
        net.trafos.vector_group = vec![Some(group.into())];
        net.trafos.shift_degree = vec![shift];
        let (_, branches) = tables(&net, FaultKind::LineToEarth, 2);
        let trafo = &branches.trafos;
        close(value(trafo, &format!("ikss_{without}_hv_ka")), 0.0);
        // towards the fault: in phase with the current the line carries to it
        let line = value(&branches.lines, "ikss_a_from_degree");
        let found = value(trafo, &format!("ikss_{towards}_hv_degree"));
        assert!(
            turned(found, line) < 1e-9,
            "{group}: {found} against {line}"
        );
        let other = ["a", "b", "c"]
            .into_iter()
            .find(|p| *p != without && *p != towards)
            .unwrap();
        let back = value(trafo, &format!("ikss_{other}_hv_degree"));
        assert!(turned(back, line + 180.0) < 1e-9, "{group}");
    }
}

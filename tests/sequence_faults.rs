//! Unbalanced faults from the network to the current, against hand
//! calculation: a 35 kV station that is earthed through an earthing
//! transformer with a neutral resistor while its disconnector is closed,
//! and isolated while it is open. pandapower has no element for this
//! (ADR-0010), so there is nothing to compare with but arithmetic.

#![cfg(any(feature = "faer", feature = "klu"))]

use std::f64::consts::PI;

use perunit::compile::sequence::{ZeroPath, compile_sequence};
use perunit::compile::short_circuit::ShortCircuitOptions;
use perunit::model::{Bus, Earthing, ExtGrid, Line, Network, Table, Trafo};
use perunit::numeric::{Complex64, FaultKind, SequenceFaultProblem};
use perunit::solve::fault::{UnbalancedFault, solve_faults, solve_unbalanced};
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

const SN: f64 = 100.0;
const RN: f64 = 50.5;
const LENGTH: f64 = 5.0;
const C0: f64 = 250e-9; // farad per km

/// A 110 kV feeder whose zero sequence is open, a 110/35 kV transformer of
/// 50 MVA in YNd, 5 km of 35 kV cable from bus 1 to bus 2, and an earthing
/// transformer of 6 ohm with 50.5 ohm at its neutral at bus 1.
fn station(earthed: bool) -> Network {
    Network {
        sn_mva: SN,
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
            index: vec![0],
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

/// The positive-sequence impedance at bus 2, per unit: feeder, transformer
/// with `K_T`, cable.
fn z1() -> Complex64 {
    let feeder = {
        let x = 1.1 * SN / 5000.0 / 1.01_f64.sqrt();
        Complex64::new(0.1 * x, x)
    };
    let x_t = (0.105_f64 * 0.105 - 0.004 * 0.004).sqrt();
    let k_t = 0.95 * 1.1 / (1.0 + 0.6 * x_t);
    let trafo = Complex64::new(0.004, x_t) * (SN / 50.0) * k_t;
    let cable = Complex64::new(0.08, 0.12) * LENGTH / (35.0 * 35.0 / SN);
    feeder + trafo + cable
}

/// The fault of one kind at one row.
fn fault_at(problem: &SequenceFaultProblem, kind: FaultKind, row: usize) -> UnbalancedFault {
    solve_unbalanced::<DefaultLu>(problem, kind, &[row], true)
        .unwrap()
        .faults
        .remove(0)
}

/// Base current at 35 kV in kA.
fn base_ka() -> f64 {
    SN / (3.0_f64.sqrt() * 35.0)
}

#[test]
fn a_line_to_earth_fault_behind_a_neutral_resistor_by_hand() {
    let net = station(true);
    let seq = compile_sequence(&net, &ShortCircuitOptions::default()).unwrap();
    assert_eq!(
        seq.zero_path,
        [ZeroPath::Open, ZeroPath::Earthed, ZeroPath::Earthed]
    );
    let fault = fault_at(&seq.problem(), FaultKind::LineToEarth, 2);

    // Zero sequence at bus 2, in ohm: the earthing transformer with three
    // times its resistor, beside half the capacitance of the cable; then
    // the cable; then the other half of its capacitance.
    let half = Complex64::new(0.0, 2.0 * PI * 50.0 * C0 * LENGTH / 2.0);
    let earthing = Complex64::new(3.0 * RN, 6.0);
    let at_bus_1 = (earthing.inv() + half).inv();
    let z0_ohm = ((at_bus_1 + Complex64::new(0.5, 0.4) * LENGTH).inv() + half).inv();
    let z0 = z0_ohm / (35.0 * 35.0 / SN);
    assert!((fault.z0.unwrap() - z0).norm() < 1e-12 * z0.norm());
    assert!((fault.z[0] - z1()).norm() < 1e-12);

    let expected = 3.0 * 1.1 / (z1() * 2.0 + z0).norm() * base_ka();
    let found = fault.initial_current() * base_ka();
    assert!(
        (found - expected).abs() < 1e-12,
        "{found} kA, {expected} kA"
    );
    // The resistor governs: c Un / (sqrt(3) RN) = 440 A, less what the
    // other impedances take.
    let by_resistor = 1.1 * 35.0 / 3.0_f64.sqrt() / RN;
    assert!(
        found < by_resistor && found > 0.97 * by_resistor,
        "{found} kA"
    );
    // all of it returns through earth
    assert!((fault.earth_current().norm() - fault.initial_current()).abs() < 1e-12);
}

#[test]
fn with_the_disconnector_open_the_fault_drives_the_capacitive_current() {
    let net = station(false);
    let seq = compile_sequence(&net, &ShortCircuitOptions::default()).unwrap();
    assert_eq!(
        seq.zero_path,
        [ZeroPath::Open, ZeroPath::Capacitive, ZeroPath::Capacitive]
    );
    let problem = seq.problem();
    let fault = fault_at(&problem, FaultKind::LineToEarth, 2);
    // Ic = sqrt(3) w C0 l c Un = 26.2 A; the series impedances change it by less than 1 %
    let capacitive = 3.0_f64.sqrt() * 2.0 * PI * 50.0 * C0 * LENGTH * 1.1 * 35.0;
    let found = fault.initial_current() * base_ka();
    assert!(
        (found / capacitive - 1.0).abs() < 0.01,
        "{found} kA, {capacitive} kA"
    );
    assert!((capacitive * 1e3 - 26.2).abs() < 0.1);

    // a second line to earth makes it a line-to-line fault but for those 26 A
    let two = fault_at(&problem, FaultKind::LineToLine, 2);
    let two_earth = fault_at(&problem, FaultKind::LineToLineToEarth, 2);
    let three = &solve_faults::<DefaultLu>(&problem.positive, &[2], false)
        .unwrap()
        .faults[0];
    let line_to_line = three.from_voltage_source.norm() * 3.0_f64.sqrt() / 2.0;
    assert!((two.initial_current() - line_to_line).abs() < 1e-12);
    assert!((two_earth.initial_current() / line_to_line - 1.0).abs() < 1e-3);
    assert!(two_earth.earth_current().norm() * base_ka() < capacitive * 1.01);

    // at 110 kV, where nothing is earthed, no current at all
    let grid = fault_at(&problem, FaultKind::LineToEarth, 0);
    assert_eq!((grid.z0, grid.initial_current()), (None, 0.0));
}

#[test]
fn the_cable_is_behind_a_vector_group() {
    let seq = compile_sequence(&station(true), &ShortCircuitOptions::default()).unwrap();
    let lag = -30.0_f64.to_radians();
    assert!(seq.shift[0] == 0.0 && (seq.shift[2] - lag).abs() < 1e-12);
}

//! The thermal equivalent current in the result tables: which factor the
//! heat of the decaying component is found with.
//!
//! `Ith = I"k sqrt(m + 1)` far from generators, with
//! `m = (e^(2x) - 1) / x`, `x = 2 f Tk ln(kappa - 1)` (IEC 60909-0 as it is
//! recalled; the text of the standard was not at hand). Two things are
//! perunit's own, both declared in `docs/reports/M2S.md` (differences 14
//! and 15): `m` follows the formula up to a factor of 2, where pandapower
//! 3.5.6 writes 0 above 1.99; and under method B for meshed networks `m` is
//! found with the factor of `R/X` at the fault, without the 1.15 and the
//! limits of the peak current, where pandapower uses the factor of the
//! peak current. What is checked here is that the tables hold what the
//! formulas written out below say; `python/tests/test_thermal_current.py`
//! measures the differences from pandapower.

#![cfg(any(feature = "faer", feature = "klu"))]

use perunit::compile::ResultTable;
use perunit::compile::sequence::compile_sequence;
use perunit::compile::sequence_results::{SequenceBranchFault, SequenceFaultValues};
use perunit::compile::short_circuit::{
    BranchFault, Currents, FaultValues, PeakMethod, ShortCircuitOptions, compile_short_circuit,
};
use perunit::model::{Bus, ExtGrid, Line, Network, Sgen, Table, Trafo};
use perunit::numeric::FaultKind;
use perunit::solve::fault::{solve_faults, solve_unbalanced};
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

const METHODS: [PeakMethod; 3] = [
    PeakMethod::Radial,
    PeakMethod::MeshedB,
    PeakMethod::EquivalentFrequency,
];

/// The factor of the peak current from `R/X`.
fn kappa(r_over_x: f64) -> f64 {
    1.02 + 0.98 * (-3.0 * r_over_x).exp()
}

/// `sqrt(m + 1)` from the factor, the frequency and the duration, by the
/// formula at the head of this file.
fn heat(kappa: f64, f_hz: f64, duration_s: f64) -> f64 {
    let x = 2.0 * f_hz * duration_s * (kappa - 1.0).ln();
    let m = if x == 0.0 {
        2.0
    } else {
        (2.0 * x).exp_m1() / x
    };
    (m + 1.0).sqrt()
}

fn close(found: f64, expected: f64) -> bool {
    (found / expected - 1.0).abs() < 1e-12
}

/// A 110 kV feeder with `R/X` of `rx` at bus 0, alone.
fn feeder(rx: f64) -> Network {
    Network {
        sn_mva: 100.0,
        buses: filled(Bus {
            index: vec![0],
            vn_kv: vec![110.0],
            ..Bus::default()
        }),
        ext_grids: filled(ExtGrid {
            index: vec![0],
            bus: vec![0],
            vm_pu: vec![1.0],
            s_sc_max_mva: vec![5000.0],
            rx_max: vec![rx],
            x0x_max: vec![1.0],
            r0x0_max: vec![0.1],
            ..ExtGrid::default()
        }),
        ..Network::default()
    }
}

/// The feeder with `R/X = 0.1` at bus 0, a 110/20 kV transformer of
/// 25 MVA to bus 1, a ring of three 20 kV lines over buses 1, 2 and 3 of
/// which one is a cable with much more resistance than reactance, and a
/// 20/0.4 kV transformer from bus 3 to bus 4.
fn ring() -> Network {
    Network {
        buses: filled(Bus {
            index: vec![0, 1, 2, 3, 4],
            vn_kv: vec![110.0, 20.0, 20.0, 20.0, 0.4],
            ..Bus::default()
        }),
        trafos: filled(Trafo {
            index: vec![0, 1],
            hv_bus: vec![0, 3],
            lv_bus: vec![1, 4],
            sn_mva: vec![25.0, 0.63],
            vn_hv_kv: vec![110.0, 20.0],
            vn_lv_kv: vec![20.0, 0.4],
            vk_percent: vec![12.0, 6.0],
            vkr_percent: vec![0.4, 1.1],
            pfe_kw: vec![0.0, 0.0],
            i0_percent: vec![0.0, 0.0],
            shift_degree: vec![30.0, 150.0],
            vector_group: vec![Some("Dyn1".into()), Some("Dyn5".into())],
            vk0_percent: vec![12.0, 6.0],
            vkr0_percent: vec![0.4, 1.1],
            ..Trafo::default()
        }),
        lines: filled(Line {
            index: vec![0, 1, 2],
            from_bus: vec![1, 2, 1],
            to_bus: vec![2, 3, 3],
            length_km: vec![4.0, 3.0, 5.0],
            r_ohm_per_km: vec![0.12, 0.12, 0.32],
            x_ohm_per_km: vec![0.39, 0.39, 0.11],
            c_nf_per_km: vec![0.0; 3],
            r0_ohm_per_km: vec![0.5, 0.5, 1.0],
            x0_ohm_per_km: vec![1.5, 1.5, 0.4],
            c0_nf_per_km: vec![0.0; 3],
            ..Line::default()
        }),
        ..feeder(0.1)
    }
}

fn currents(method: PeakMethod, duration_s: f64) -> Currents {
    Currents {
        method,
        peak: true,
        thermal_s: Some(duration_s),
    }
}

/// `res_bus_sc` of three-phase faults at every bus, and `res_line_sc` of
/// each of these faults, in the order of the buses.
fn three_phase(net: &Network, currents: &Currents) -> (ResultTable, Vec<ResultTable>) {
    let compiled = compile_short_circuit(net, &ShortCircuitOptions::default()).unwrap();
    let buses = &net.buses.index;
    let rows = compiled.rows_of(buses);
    assert_eq!(rows.len(), buses.len());
    let study = solve_faults::<DefaultLu>(&compiled.problem, &rows, true).unwrap();
    let at_row = |row: usize| {
        let fault = &study.faults[rows.binary_search(&row).ok()?];
        Some(FaultValues {
            impedance: fault.impedance,
            from_voltage_source: fault.from_voltage_source,
            from_current_sources: fault.from_current_sources,
            r_over_x_equivalent_frequency: fault.r_over_x_equivalent_frequency,
        })
    };
    let table = compiled.bus_results(net, buses, &at_row, currents);
    let lines = buses
        .iter()
        .map(|&bus| {
            let row = compiled.rows_of(&[bus])[0];
            let fault = &study.faults[rows.binary_search(&row).unwrap()];
            let branches = compiled.branch_results(
                net,
                &BranchFault {
                    row,
                    values: at_row(row).unwrap(),
                    transfer: fault.transfer.as_deref().unwrap(),
                    source_voltages: &study.source_voltages,
                },
                currents,
            );
            branches.lines
        })
        .collect();
    (table, lines)
}

/// `res_bus_sc` and `res_line_sc` of an unbalanced fault of `kind` at `bus`.
fn unbalanced(
    net: &Network,
    kind: FaultKind,
    bus: i64,
    currents: &Currents,
) -> (ResultTable, ResultTable) {
    let seq = compile_sequence(net, &ShortCircuitOptions::default()).unwrap();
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
    let table = seq.bus_results(net, &[bus], kind, &|_| Some(values), currents);
    let [zero, positive, negative] = fault.transfer.as_ref().unwrap();
    let branches = seq.branch_results(
        net,
        &SequenceBranchFault {
            row: fault.row,
            values,
            transfer: [zero, positive, negative],
        },
        currents,
    );
    (table, branches.lines)
}

fn column<'a>(table: &'a ResultTable, name: &str) -> &'a [f64] {
    table.column(name).unwrap()
}

fn bits(values: &[f64]) -> Vec<u64> {
    values.iter().map(|value| value.to_bits()).collect()
}

/// The limit of the factor of the peak current under method B.
fn limit(vn_kv: f64) -> f64 {
    if vn_kv <= 1.0 { 1.8 } else { 2.0 }
}

#[test]
fn under_method_b_the_bus_table_has_the_thermal_current_of_a_radial_network_and_another_peak_current()
 {
    let net = ring();
    for duration in [0.1, 1.0] {
        let [radial, meshed, by_c] =
            METHODS.map(|method| three_phase(&net, &currents(method, duration)).0);
        // the method changes neither the initial current nor the impedance
        for name in ["ikss_ka", "skss_mw", "rk_ohm", "xk_ohm"] {
            assert_eq!(bits(column(&radial, name)), bits(column(&meshed, name)));
            assert_eq!(bits(column(&radial, name)), bits(column(&by_c, name)));
        }
        // under method B the thermal current is that of a radial network,
        // bit for bit
        assert_eq!(
            bits(column(&meshed, "ith_ka")),
            bits(column(&radial, "ith_ka"))
        );
        let mut c_differs = 0;
        for k in 0..net.buses.len() {
            let value = |table: &ResultTable, name: &str| column(table, name)[k];
            let ikss = value(&radial, "ikss_ka");
            assert!(ikss > 0.0);
            // the factor of R/X at the fault, from the impedance in the table
            let at_fault = kappa(value(&radial, "rk_ohm") / value(&radial, "xk_ohm"));
            let sqrt2 = 2.0_f64.sqrt();
            assert!(close(value(&radial, "ip_ka"), sqrt2 * at_fault * ikss));
            // the peak current of method B has 1.15 times it, within its
            // limit: another one at every bus of this network (the least
            // at bus 1, where the factor is 1.899 and the limit 2)
            let product = (1.15 * at_fault).min(limit(net.buses.vn_kv[k]));
            assert!(close(value(&meshed, "ip_ka"), sqrt2 * product * ikss));
            assert!(value(&meshed, "ip_ka") > 1.05 * value(&radial, "ip_ka"));
            // the thermal current of both by the formula, with the factor itself
            let expected = ikss * heat(at_fault, 50.0, duration);
            assert!(close(value(&radial, "ith_ka"), expected), "bus {k}");
            assert!(close(value(&meshed, "ith_ka"), expected), "bus {k}");
            // with the factor of the peak current it would be another
            assert!((heat(product, 50.0, duration) / heat(at_fault, 50.0, duration) - 1.0) > 1e-3);
            // method C has one factor for the peak and for the heat
            let by_frequency = value(&by_c, "ip_ka") / (sqrt2 * ikss);
            assert!(close(
                value(&by_c, "ith_ka"),
                ikss * heat(by_frequency, 50.0, duration)
            ));
            c_differs += usize::from((by_frequency / at_fault - 1.0).abs() > 1e-3);
        }
        // in the mesh the equivalent frequency finds another factor than R/X
        assert!(c_differs >= 2, "{c_differs}");
    }
}

#[test]
fn the_thermal_current_at_the_feeders_bus_by_hand() {
    // A fault at the bus of the feeder: nothing behind the transformer
    // feeds it, so the impedance is the feeder's, with R/X = 0.1.
    //   I"k   = 5000 MVA / (sqrt(3) 110 kV) = 26.243194 kA
    //   kappa = 1.02 + 0.98 e^(-0.3) = 1.02 + 0.98 * 0.7408182 = 1.7460019
    //   x     = 2 * 50 Hz * 0.5 s * ln(0.7460019) = 50 * (-0.2930272) = -14.651360
    //   m     = (e^(2x) - 1) / x = (1.9e-13 - 1) / (-14.651360) = 0.0682531
    //   Ith   = 26.243194 kA * sqrt(1.0682531) = 26.243194 kA * 1.0335633 = 27.124002 kA
    let net = ring();
    for method in [PeakMethod::Radial, PeakMethod::MeshedB] {
        let (table, _) = three_phase(&net, &currents(method, 0.5));
        assert!((column(&table, "ikss_ka")[0] - 26.243_194).abs() < 1e-6);
        assert!((column(&table, "ith_ka")[0] - 27.124_002).abs() < 1e-6);
    }
    // The peak current of method B has 1.15 * 1.7460019 = 2.0079, limited
    // to 2: sqrt(2) * 2 * 26.243194 kA = 74.226962 kA. Found with that
    // factor the thermal current would be sqrt(3) I"k by the formula, and
    // I"k in pandapower, which writes m = 0 above 1.99.
    let (table, _) = three_phase(&net, &currents(PeakMethod::MeshedB, 0.5));
    assert!((column(&table, "ip_ka")[0] - 74.226_962).abs() < 1e-6);
}

#[test]
fn the_lines_of_a_fault_have_the_factor_of_the_faulted_bus() {
    let net = ring();
    let mut compared = 0;
    let [radial, meshed, by_c] = METHODS.map(|method| three_phase(&net, &currents(method, 0.3)));
    for k in 0..net.buses.len() {
        for (table, lines) in [&radial, &meshed, &by_c] {
            let ratio = column(table, "ith_ka")[k] / column(table, "ikss_ka")[k];
            let lines = &lines[k];
            for line in 0..net.lines.len() {
                let ikss = column(lines, "ikss_ka")[line];
                let ith = column(lines, "ith_ka")[line];
                if ikss > 1e-9 {
                    assert!(close(ith / ikss, ratio), "fault at bus {k}, line {line}");
                    compared += 1;
                } else {
                    assert!(ith.abs() < 1e-9);
                }
            }
        }
        // under method B the thermal currents of the lines are those of a
        // radial network, their peak currents are not
        let (radial, meshed) = (&radial.1[k], &meshed.1[k]);
        assert_eq!(
            bits(column(meshed, "ith_ka")),
            bits(column(radial, "ith_ka"))
        );
        assert_eq!(
            bits(column(meshed, "ikss_ka")),
            bits(column(radial, "ikss_ka"))
        );
        for line in 0..net.lines.len() {
            if column(radial, "ikss_ka")[line] > 1e-9 {
                assert!(column(meshed, "ip_ka")[line] > 1.05 * column(radial, "ip_ka")[line]);
            }
        }
    }
    // a fault at the feeder's bus draws nothing through the lines; every
    // other fault does through at least two of them
    assert!(compared >= 3 * 4 * 2, "{compared}");
}

#[test]
fn unbalanced_faults_take_the_factor_of_the_three_phase_fault_for_the_heat_too() {
    let net = ring();
    let duration = 0.2;
    for kind in [
        FaultKind::LineToLine,
        FaultKind::LineToEarth,
        FaultKind::LineToLineToEarth,
    ] {
        for bus in [2, 4] {
            let [radial, meshed, by_c] =
                METHODS.map(|method| unbalanced(&net, kind, bus, &currents(method, duration)));
            let value =
                |tables: &(ResultTable, ResultTable), name: &str| column(&tables.0, name)[0];
            let ikss = value(&radial, "ikss_ka");
            assert!(ikss > 0.0 && ikss.to_bits() == value(&meshed, "ikss_ka").to_bits());
            // the factor of R/X of the positive-sequence impedance at the fault
            let at_fault = kappa(value(&radial, "rk_ohm") / value(&radial, "xk_ohm"));
            let sqrt2 = 2.0_f64.sqrt();
            let product = (1.15 * at_fault).min(limit(if bus == 4 { 0.4 } else { 20.0 }));
            assert!(close(value(&radial, "ip_ka"), sqrt2 * at_fault * ikss));
            assert!(close(value(&meshed, "ip_ka"), sqrt2 * product * ikss));
            assert!(product > 1.1 * at_fault);
            let expected = ikss * heat(at_fault, 50.0, duration);
            assert!(
                close(value(&radial, "ith_ka"), expected),
                "{kind:?} at {bus}"
            );
            assert_eq!(
                value(&meshed, "ith_ka").to_bits(),
                value(&radial, "ith_ka").to_bits()
            );
            let by_frequency = value(&by_c, "ip_ka") / (sqrt2 * ikss);
            assert!(close(
                value(&by_c, "ith_ka"),
                ikss * heat(by_frequency, 50.0, duration)
            ));
            // the lines follow the bus, and under method B those of a radial network
            let mut compared = 0;
            for tables in [&radial, &meshed, &by_c] {
                let ratio = value(tables, "ith_ka") / value(tables, "ikss_ka");
                for line in 0..net.lines.len() {
                    let ikss = column(&tables.1, "ikss_ka")[line];
                    if ikss > 1e-9 {
                        assert!(close(column(&tables.1, "ith_ka")[line] / ikss, ratio));
                        compared += 1;
                    }
                }
            }
            assert!(compared >= 6, "{kind:?} at {bus}: {compared}");
            assert_eq!(
                bits(column(&meshed.1, "ith_ka")),
                bits(column(&radial.1, "ith_ka"))
            );
        }
    }
}

#[test]
fn the_thermal_current_has_no_step_and_ends_at_sqrt_3_without_resistance() {
    // A feeder alone, its R/X swept through the places at which
    // pandapower's thermal current jumps: 0.0034, where the factor of R/X
    // passes 1.99, and 0.103 to 0.107, where 1.15 times it does. The
    // equivalent frequency finds the factor of R/X for a single source, so
    // all three methods have the same thermal current here.
    let sweep = [
        0.0, 1e-9, 1e-6, 0.001, 0.003, 0.0034, 0.0035, 0.004, 0.01, 0.05, 0.1, 0.103, 0.104, 0.107,
        0.108, 0.11, 0.2, 0.5,
    ];
    for duration in [0.1, 1.0] {
        for method in METHODS {
            let mut last = f64::INFINITY;
            for rx in sweep {
                let (table, _) = three_phase(&feeder(rx), &currents(method, duration));
                let ratio = column(&table, "ith_ka")[0] / column(&table, "ikss_ka")[0];
                assert!(
                    (ratio / heat(kappa(rx), 50.0, duration) - 1.0).abs() < 1e-9,
                    "{method:?}, R/X = {rx}: {ratio}"
                );
                // it falls as the resistance grows, from sqrt(3)
                assert!(ratio < last, "{method:?}, R/X = {rx}: {ratio} after {last}");
                if rx == 0.0 {
                    assert!((ratio - 3.0_f64.sqrt()).abs() < 1e-15, "{ratio}");
                }
                last = ratio;
            }
            assert!(last > 1.0);
        }
    }
    // No step: two feeders whose R/X differ by 2e-6 across 0.003419, where
    // the factor passes 1.99, have thermal currents within 3e-4 of each
    // other. pandapower has the initial current on one side and 1.364
    // times it on the other.
    let ratio = |rx: f64, method| {
        let (table, _) = three_phase(&feeder(rx), &currents(method, 1.0));
        column(&table, "ith_ka")[0] / column(&table, "ikss_ka")[0]
    };
    assert!(kappa(0.003_418) > 1.99 && kappa(0.003_420) < 1.99);
    for method in METHODS {
        let (above, below) = (ratio(0.003_418, method), ratio(0.003_420, method));
        assert!(above > below && above - below < 3e-4, "{above} {below}");
        assert!((1.36..1.37).contains(&below));
    }
    // And under method B across 0.10317, where 1.15 times the factor
    // passes 2, and across 0.10723, where it passes 1.99 and pandapower's
    // thermal current goes from the initial current to 1.364 times it.
    assert!(1.15 * kappa(0.103_16) > 2.0 && 1.15 * kappa(0.103_18) < 2.0);
    assert!(1.15 * kappa(0.107_22) > 1.99 && 1.15 * kappa(0.107_24) < 1.99);
    for (lower, upper) in [(0.103_16, 0.103_18), (0.107_22, 0.107_24)] {
        let (above, below) = (
            ratio(lower, PeakMethod::MeshedB),
            ratio(upper, PeakMethod::MeshedB),
        );
        assert!(above > below && above - below < 1e-5, "{above} {below}");
        assert!((1.015..1.017).contains(&below), "{below}");
    }
}

#[test]
fn a_factor_above_2_is_taken_as_2_for_the_heat() {
    // A feeder of 2.66 ohm behind a line with a series capacitor that
    // outweighs it: at the end of the line the impedance has a negative
    // reactance, R/X is below zero and the factor of the peak current
    // above 2. The component the formula for `m` would then describe
    // grows, which nothing in such a circuit does; the factor is taken as
    // 2 and the heat is that of a component that does not decay, m = 2.
    // That is a convention there, neither the heat of the circuit nor a
    // bound of it (M2S report, difference 14); what is held here is that
    // the tables have it.
    let net = Network {
        buses: filled(Bus {
            index: vec![0, 1],
            vn_kv: vec![110.0, 110.0],
            ..Bus::default()
        }),
        lines: filled(Line {
            index: vec![0],
            from_bus: vec![0],
            to_bus: vec![1],
            length_km: vec![1.0],
            r_ohm_per_km: vec![0.5],
            x_ohm_per_km: vec![-6.0],
            c_nf_per_km: vec![0.0],
            ..Line::default()
        }),
        ..feeder(0.1)
    };
    let sqrt2 = 2.0_f64.sqrt();
    for method in METHODS {
        let (table, _) = three_phase(&net, &currents(method, 1.0));
        let value = |name: &str| column(&table, name)[1];
        let (r, x) = (value("rk_ohm"), value("xk_ohm"));
        assert!(r > 0.0 && x < 0.0, "{r} {x}");
        let ikss = value("ikss_ka");
        assert!(close(value("ith_ka"), 3.0_f64.sqrt() * ikss), "{method:?}");
        // the peak current is what it was: the factor as the formula gives
        // it, above 2, and under method B the limit
        match method {
            PeakMethod::Radial => {
                assert!(kappa(r / x) > 2.0);
                assert!(close(value("ip_ka"), sqrt2 * kappa(r / x) * ikss));
            }
            PeakMethod::MeshedB => assert!(close(value("ip_ka"), sqrt2 * 2.0 * ikss)),
            PeakMethod::EquivalentFrequency => assert!(value("ip_ka") > sqrt2 * 2.0 * ikss),
        }
        // at the feeder's own bus nothing of this shows
        let at_feeder = column(&table, "ith_ka")[0] / column(&table, "ikss_ka")[0];
        assert!(close(at_feeder, heat(kappa(0.1), 50.0, 1.0)));
    }
}

/// `ith / ikss` of every line of a fault that carries current has to be
/// `expected`; the number of such lines.
fn lines_with_the_heat(lines: &ResultTable, expected: f64) -> usize {
    let mut carrying = 0;
    for (&ikss, &ith) in column(lines, "ikss_ka").iter().zip(column(lines, "ith_ka")) {
        if ikss > 1e-9 {
            assert!(
                close(ith / ikss, expected),
                "{} against {expected}",
                ith / ikss
            );
            carrying += 1;
        } else {
            assert!(ith.abs() < 1e-9);
        }
    }
    carrying
}

#[test]
fn the_frequency_of_the_network_is_in_the_heat_of_every_table() {
    // The ring at 60 Hz. Nothing of its impedances depends on the frequency
    // (the feeder is given by its power, the lines in ohm, none has a
    // capacitance), so R/X at every fault is what it is at 50 Hz and only
    // `x` of the formula differs: the same component decays over more
    // periods in the same time. At the feeder's bus, by hand
    // (R/X = 0.1, kappa = 1.7460019, I"k = 26.243194 kA, 0.5 s):
    //   x   = 2 * 60 Hz * 0.5 s * ln(0.7460019) = 60 * (-0.2930272) = -17.581631
    //   m   = (e^(2x) - 1) / x = 1 / 17.581631 = 0.0568775
    //   Ith = 26.243194 kA * sqrt(1.0568775) = 26.979197 kA
    // where 50 Hz has 27.124002 kA.
    let duration = 0.5;
    let at_60 = Network {
        f_hz: 60.0,
        ..ring()
    };
    let at_50 = ring();
    let sqrt2 = 2.0_f64.sqrt();
    // the factor that the heat of a row is of: that of R/X at the fault in
    // a radial network and under method B, that of the peak current under
    // method C
    let factor_of = |method: PeakMethod, table: &ResultTable, k: usize| {
        let value = |name: &str| column(table, name)[k];
        match method {
            PeakMethod::EquivalentFrequency => value("ip_ka") / (sqrt2 * value("ikss_ka")),
            _ => kappa(value("rk_ohm") / value("xk_ohm")),
        }
    };
    for method in METHODS {
        let (table, lines) = three_phase(&at_60, &currents(method, duration));
        let (fifty, _) = three_phase(&at_50, &currents(method, duration));
        for name in ["ikss_ka", "ip_ka", "rk_ohm", "xk_ohm"] {
            assert_eq!(bits(column(&table, name)), bits(column(&fifty, name)));
        }
        let mut carrying = 0;
        for k in 0..at_60.buses.len() {
            let factor = factor_of(method, &table, k);
            let expected = heat(factor, 60.0, duration);
            let ratio = column(&table, "ith_ka")[k] / column(&table, "ikss_ka")[k];
            assert!(close(ratio, expected), "{method:?}, bus {k}: {ratio}");
            // with 50 Hz in the formula it would be more, as it is at 50 Hz
            assert!(heat(factor, 50.0, duration) > 1.001 * expected);
            let ratio = column(&fifty, "ith_ka")[k] / column(&fifty, "ikss_ka")[k];
            assert!(close(ratio, heat(factor, 50.0, duration)));
            // the lines of the fault at this bus
            carrying += lines_with_the_heat(&lines[k], expected);
        }
        assert!(carrying >= 4 * 2, "{method:?}: {carrying}");
        if method != PeakMethod::EquivalentFrequency {
            assert!((column(&table, "ith_ka")[0] - 26.979_197).abs() < 1e-6);
            assert!((column(&fifty, "ith_ka")[0] - 27.124_002).abs() < 1e-6);
        }
        // the unbalanced faults, at a bus of the ring and at 0.4 kV
        for kind in [
            FaultKind::LineToLine,
            FaultKind::LineToEarth,
            FaultKind::LineToLineToEarth,
        ] {
            for bus in [2, 4] {
                let (table, lines) = unbalanced(&at_60, kind, bus, &currents(method, duration));
                let factor = factor_of(method, &table, 0);
                let expected = heat(factor, 60.0, duration);
                let ratio = column(&table, "ith_ka")[0] / column(&table, "ikss_ka")[0];
                assert!(
                    close(ratio, expected),
                    "{method:?}, {kind:?} at {bus}: {ratio}"
                );
                assert!(heat(factor, 50.0, duration) > 1.001 * expected);
                assert!(lines_with_the_heat(&lines, expected) >= 2);
            }
        }
    }
}

/// The ring with a doubly-fed asynchronous generator at bus 2, which
/// prescribes a factor of 1.7 for the peak current of a fault at its bus.
fn ring_with_a_doubly_fed_generator() -> Network {
    Network {
        sgens: filled(Sgen {
            index: vec![0],
            bus: vec![2],
            p_mw: vec![2.0],
            q_mvar: vec![0.0],
            sn_mva: vec![2.5],
            generator_type: vec![Some("async_doubly_fed".into())],
            max_ik_ka: vec![0.6],
            kappa: vec![1.7],
            rx: vec![0.1],
            ..Sgen::default()
        }),
        ..ring()
    }
}

#[test]
fn a_factor_that_a_machine_prescribes_is_in_the_heat_of_its_bus_in_every_table() {
    // A doubly-fed generator gives the factor of the peak current of a
    // fault at its bus, 1.7 here, in every method: method B does not
    // multiply it. The heat of that fault is of the same factor, at the bus
    // and in the lines, whatever the kind of fault. By hand, 50 Hz, 1 s:
    //   x = 100 ln(0.7) = -35.667494, m = 1 / 35.667494 = 0.028037,
    //   Ith = sqrt(1.028037) I"k = 1.013921 I"k
    // The machine is at bus 2, which is not the first row of the network.
    let net = ring_with_a_doubly_fed_generator();
    let sqrt2 = 2.0_f64.sqrt();
    assert!((heat(1.7, 50.0, 1.0) - 1.013_921).abs() < 1e-6);
    for duration in [1.0, 0.2] {
        let expected = heat(1.7, 50.0, duration);
        for method in METHODS {
            let (table, lines) = three_phase(&net, &currents(method, duration));
            for k in 0..net.buses.len() {
                let value = |name: &str| column(&table, name)[k];
                let ikss = value("ikss_ka");
                let ratio = value("ith_ka") / ikss;
                let at_fault = kappa(value("rk_ohm") / value("xk_ohm"));
                if k == 2 {
                    assert!(close(value("ip_ka"), sqrt2 * 1.7 * ikss), "{method:?}");
                    assert!(close(ratio, expected), "{method:?}: {ratio}");
                    // the factor of R/X there would give another heat
                    assert!((heat(at_fault, 50.0, duration) / expected - 1.0).abs() > 1e-3);
                    // both lines at the bus carry the fault's current
                    assert!(lines_with_the_heat(&lines[k], expected) >= 2);
                    let (ikss, ip) = (column(&lines[k], "ikss_ka"), column(&lines[k], "ip_ka"));
                    for line in 0..net.lines.len() {
                        if ikss[line] > 1e-9 {
                            assert!(close(ip[line], sqrt2 * 1.7 * ikss[line]));
                        }
                    }
                } else if method != PeakMethod::EquivalentFrequency {
                    // a fault elsewhere has the factor of its own R/X
                    let own = heat(at_fault, 50.0, duration);
                    assert!(close(ratio, own), "{method:?}, bus {k}: {ratio}");
                    lines_with_the_heat(&lines[k], own);
                }
            }
            for kind in [
                FaultKind::LineToLine,
                FaultKind::LineToEarth,
                FaultKind::LineToLineToEarth,
            ] {
                let (table, lines) = unbalanced(&net, kind, 2, &currents(method, duration));
                let ikss = column(&table, "ikss_ka")[0];
                assert!(ikss > 0.0);
                assert!(close(column(&table, "ip_ka")[0], sqrt2 * 1.7 * ikss));
                let ratio = column(&table, "ith_ka")[0] / ikss;
                assert!(close(ratio, expected), "{method:?}, {kind:?}: {ratio}");
                assert!(lines_with_the_heat(&lines, expected) >= 2);
                // and at the bus beside it the factor of that bus
                if method != PeakMethod::EquivalentFrequency {
                    let (table, lines) = unbalanced(&net, kind, 3, &currents(method, duration));
                    let at_fault = kappa(column(&table, "rk_ohm")[0] / column(&table, "xk_ohm")[0]);
                    let own = heat(at_fault, 50.0, duration);
                    assert!((own / expected - 1.0).abs() > 1e-3);
                    let ratio = column(&table, "ith_ka")[0] / column(&table, "ikss_ka")[0];
                    assert!(close(ratio, own), "{method:?}, {kind:?}: {ratio}");
                    assert!(lines_with_the_heat(&lines, own) >= 2);
                }
            }
        }
    }
}

#[test]
fn where_the_reactance_at_the_fault_changes_its_sign_the_thermal_current_steps() {
    // The feeder (Z = 1.1 * 110^2 / 5000 = 2.662 ohm with R/X = 0.1:
    // X = 2.648789 ohm, R = 0.264879 ohm) behind a series capacitor
    // without resistance that leaves one millionth of an ohm of reactance
    // at the fault, inductive or capacitive. The current is the same in
    // both, 1.1 * 110 kV / (sqrt(3) * 0.264879 ohm) = 263.7408 kA.
    //   inductive:  R/X = 264879, kappa = 1.02, x = 100 ln(0.02) = -391.20230,
    //               m = 1 / 391.20230 = 0.0025562, Ith = 1.0012773 I"k
    //   capacitive: R/X = -264879, the factor is without bound and is taken
    //               as 2, m = 2, Ith = sqrt(3) I"k = 1.7320508 I"k
    // A step of 73 % in the thermal current for the same current through
    // the same resistance. It is the step of the factor itself at X = 0,
    // which the peak current had before (from 1.02 to no bound), as the
    // decision "a factor above 2 is taken as 2" passes it on. No circuit
    // does this: with a capacitor in series nothing grows, and `m = 2` is
    // then a convention, not a heat (docs/reports/M2S.md, difference 14).
    let x_feeder = 1.1 * 110.0 * 110.0 / 5000.0 / 1.01_f64.sqrt();
    let behind_a_capacitor = |x_at_fault: f64| Network {
        buses: filled(Bus {
            index: vec![0, 1],
            vn_kv: vec![110.0, 110.0],
            ..Bus::default()
        }),
        lines: filled(Line {
            index: vec![0],
            from_bus: vec![0],
            to_bus: vec![1],
            length_km: vec![1.0],
            r_ohm_per_km: vec![0.0],
            x_ohm_per_km: vec![x_at_fault - x_feeder],
            c_nf_per_km: vec![0.0],
            ..Line::default()
        }),
        ..feeder(0.1)
    };
    let sqrt2 = 2.0_f64.sqrt();
    assert!((heat(1.02, 50.0, 1.0) - 1.001_277_3).abs() < 1e-7);
    for method in METHODS {
        let [inductive, capacitive] = [1e-6, -1e-6].map(|x_at_fault| {
            let (table, _) = three_phase(&behind_a_capacitor(x_at_fault), &currents(method, 1.0));
            let value = |name: &str| column(&table, name)[1];
            assert!((value("rk_ohm") - 0.264_879).abs() < 1e-6);
            assert!((value("xk_ohm") - x_at_fault).abs() < 1e-12);
            assert!((value("ikss_ka") - 263.7408).abs() < 1e-4);
            (
                value("ith_ka") / value("ikss_ka"),
                value("ip_ka") / (sqrt2 * value("ikss_ka")),
            )
        });
        assert!(
            close(inductive.0, heat(1.02, 50.0, 1.0)),
            "{method:?}: {}",
            inductive.0
        );
        assert!(
            close(capacitive.0, 3.0_f64.sqrt()),
            "{method:?}: {}",
            capacitive.0
        );
        assert!((capacitive.0 / inductive.0 - 1.729_841).abs() < 1e-6);
        // the peak current is what it was on both sides
        match method {
            PeakMethod::MeshedB => {
                assert!(close(inductive.1, 1.15 * 1.02) && close(capacitive.1, 2.0));
            }
            _ => assert!(close(inductive.1, 1.02) && capacitive.1 == f64::INFINITY),
        }
    }
}

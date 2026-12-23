//! Power station units from the network to the current, against hand
//! calculation: a generator of 150 MVA behind its unit transformer at a
//! 110 kV bus, which a feeder supplies over 12 km of line.
//!
//! The factors `K_S`, `K_SO`, `K_G,S` and `K_G,SO` are those of
//! IEC 60909-0:2016 as they are recalled; the text of the standard was not
//! at hand. pandapower 3.5.6 gives the same currents for three-phase faults
//! (`python/tests/test_power_station_units.py`), so what is checked here
//! is that perunit calculates what the formulas written out below say.

#![cfg(any(feature = "faer", feature = "klu"))]

use perunit::compile::CompileError;
use perunit::compile::ResultTable;
use perunit::compile::sequence::{ZeroPath, compile_sequence};
use perunit::compile::sequence_results::{SequenceBranchFault, SequenceFaultValues};
use perunit::compile::short_circuit::{
    BranchFault, Currents, Fault, FaultValues, PeakMethod, ShortCircuitOptions, UnitRatings,
    Variant, compile_short_circuit,
};
use perunit::model::{Bus, Earthing, ExtGrid, Gen, Line, Network, Table, Trafo};
use perunit::model::{ElementRef, Kind};
use perunit::numeric::{Complex64, FaultKind};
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

const SN: f64 = 100.0;
/// Rated voltage of the generator in kV; its bus has a nominal voltage of 20 kV.
const U_RG: f64 = 21.0;
/// Reactance between the neutral of the unit transformer and earth, in ohm.
const XN: f64 = 10.0;

/// What differs between the units of the tests.
#[derive(Clone, Copy)]
struct Unit {
    /// Whether the unit transformer has an on-load tap changer.
    oltc: bool,
    /// `p_G` in percent.
    pg_percent: f64,
    /// `p_T` in percent.
    pt_percent: f64,
}

const WITH_TAP_CHANGER: Unit = Unit {
    oltc: true,
    pg_percent: 0.0,
    pt_percent: f64::NAN,
};
const WITHOUT_TAP_CHANGER: Unit = Unit {
    oltc: false,
    pg_percent: 5.0,
    pt_percent: 3.0,
};

/// A feeder of 4000 MVA (2000 MVA for the lowest currents) at bus 0, 12 km
/// of 110 kV line to bus 1, a unit transformer of 150 MVA, 115/21 kV, YNd5
/// with 10 ohm at its neutral, to bus 2 (20 kV), and there a generator of
/// 150 MVA, 21 kV.
fn station(unit: Unit) -> Network {
    Network {
        sn_mva: SN,
        buses: filled(Bus {
            index: vec![0, 1, 2],
            vn_kv: vec![110.0, 110.0, 20.0],
            ..Bus::default()
        }),
        ext_grids: filled(ExtGrid {
            index: vec![0],
            bus: vec![0],
            vm_pu: vec![1.0],
            s_sc_max_mva: vec![4000.0],
            rx_max: vec![0.1],
            s_sc_min_mva: vec![2000.0],
            rx_min: vec![0.15],
            x0x_max: vec![3.0],
            r0x0_max: vec![0.2],
            x0x_min: vec![3.0],
            r0x0_min: vec![0.2],
            ..ExtGrid::default()
        }),
        lines: filled(Line {
            index: vec![0],
            from_bus: vec![0],
            to_bus: vec![1],
            length_km: vec![12.0],
            r_ohm_per_km: vec![0.1],
            x_ohm_per_km: vec![0.4],
            c_nf_per_km: vec![0.0],
            r0_ohm_per_km: vec![0.3],
            x0_ohm_per_km: vec![1.2],
            c0_nf_per_km: vec![0.0],
            endtemp_degree: vec![80.0],
            ..Line::default()
        }),
        trafos: filled(Trafo {
            index: vec![0],
            hv_bus: vec![1],
            lv_bus: vec![2],
            sn_mva: vec![150.0],
            vn_hv_kv: vec![115.0],
            vn_lv_kv: vec![21.0],
            vk_percent: vec![16.0],
            vkr_percent: vec![0.5],
            pfe_kw: vec![0.0],
            i0_percent: vec![0.0],
            shift_degree: vec![150.0],
            vector_group: vec![Some("YNd".into())],
            vk0_percent: vec![15.0],
            vkr0_percent: vec![0.5],
            xn_ohm: vec![XN],
            power_station_unit: vec![true],
            oltc: vec![unit.oltc],
            pt_percent: vec![unit.pt_percent],
            ..Trafo::default()
        }),
        gens: filled(Gen {
            index: vec![0],
            bus: vec![2],
            p_mw: vec![100.0],
            vm_pu: vec![1.0],
            vn_kv: vec![U_RG],
            sn_mva: vec![150.0],
            xdss_pu: vec![0.14],
            rdss_ohm: vec![0.002],
            cos_phi: vec![0.85],
            pg_percent: vec![unit.pg_percent],
            power_station_trafo: vec![0.0],
            ..Gen::default()
        }),
        ..Network::default()
    }
}

fn parallel(a: Complex64, b: Complex64) -> Complex64 {
    a * b / (a + b)
}

/// The impedances of the station in ohm and the factors of its unit, as
/// the formulas give them.
struct Hand {
    /// The voltage factor of the case at 110 and at 20 kV.
    c: f64,
    /// The feeder and the line, positive sequence, at 110 kV.
    feeder: Complex64,
    line: Complex64,
    /// Feeder and line in series, positive and zero sequence.
    grid: Complex64,
    grid0: Complex64,
    /// The unit transformer at its high-voltage side, and its zero-sequence
    /// impedance there.
    trafo_hv: Complex64,
    trafo0_hv: Complex64,
    /// The generator at its own voltage.
    generator: Complex64,
    /// Rated ratio of the transformer.
    ratio: f64,
    /// `K_S` or `K_SO`.
    k_s: f64,
    /// `K_G,S` or `K_G,SO`.
    k_gs: f64,
}

fn hand(unit: Unit, maximum: bool) -> Hand {
    let c = if maximum { 1.1 } else { 1.0 };
    // feeder: Z = c Un^2 / S"k, split by R/X; X0 = 3 X, R0 = 0.2 X0
    let (s_sc, rx) = if maximum {
        (4000.0, 0.1)
    } else {
        (2000.0, 0.15)
    };
    let x_q = c * 110.0 * 110.0 / s_sc / 1.0_f64.hypot(rx);
    let feeder = Complex64::new(rx * x_q, x_q);
    let feeder0 = Complex64::new(0.2 * 3.0 * x_q, 3.0 * x_q);
    // line: for the lowest currents its resistances at 80 degrees
    let warm = if maximum {
        1.0
    } else {
        1.0 + 0.004 * (80.0 - 20.0)
    };
    let line = Complex64::new(12.0 * 0.1 * warm, 12.0 * 0.4);
    let line0 = Complex64::new(12.0 * 0.3 * warm, 12.0 * 1.2);
    // transformer: 16 % with 0.5 % losses, 15 % in the zero sequence
    let x_t = (0.16_f64 * 0.16 - 0.005 * 0.005).sqrt();
    let x0_t = (0.15_f64 * 0.15 - 0.005 * 0.005).sqrt();
    let trafo_hv = Complex64::new(0.005, x_t) * (115.0 * 115.0 / 150.0);
    let trafo0_hv = Complex64::new(0.005, x0_t) * (115.0 * 115.0 / 150.0);
    // generator: R_G = 0.002 ohm, X"d = 0.14 at 21 kV and 150 MVA
    let generator = Complex64::new(0.002, 0.14 * U_RG * U_RG / 150.0);
    let sin_phi = (1.0_f64 - 0.85 * 0.85).sqrt();
    // The factors, with c_max = 1.1 whatever the case. U_nQ = 110 kV,
    // U_rG = 21 kV, U_rTLV / U_rTHV = 21 / 115.
    let (p_g, p_t) = (unit.pg_percent / 100.0, unit.pt_percent / 100.0);
    let (k_s, k_gs) = if unit.oltc {
        (
            (110.0 / U_RG).powi(2) * (21.0_f64 / 115.0).powi(2) * 1.1
                / (1.0 + (0.14 - x_t).abs() * sin_phi),
            1.1 / (1.0 + 0.14 * sin_phi),
        )
    } else {
        (
            110.0 / (U_RG * (1.0 + p_g)) * (21.0 / 115.0) * (1.0 - p_t) * 1.1
                / (1.0 + 0.14 * sin_phi),
            1.1 / (1.0 + 0.14 * sin_phi) / (1.0 + p_g),
        )
    };
    Hand {
        c,
        feeder,
        line,
        grid: feeder + line,
        grid0: feeder0 + line0,
        trafo_hv,
        trafo0_hv,
        generator,
        ratio: 115.0 / 21.0,
        k_s,
        k_gs,
    }
}

impl Hand {
    /// The unit seen from its high-voltage side for a fault outside it:
    /// `Z_S = K_S (t_r^2 Z_G + Z_THV)`.
    fn unit_outside(&self) -> Complex64 {
        (self.generator * self.ratio * self.ratio + self.trafo_hv) * self.k_s
    }

    /// The initial current of a three-phase fault at bus 1, in kA.
    fn at_high_voltage_bus(&self) -> f64 {
        let z = parallel(self.unit_outside(), self.grid);
        self.c * 110.0 / (3.0_f64.sqrt() * z.norm())
    }

    /// The impedance at the terminals of the generator for a fault there,
    /// in ohm at 21 kV: `K_G,S Z_G` beside the transformer without a
    /// factor and what is behind it.
    fn z_at_generator(&self) -> Complex64 {
        let behind = (self.trafo_hv + self.grid) / (self.ratio * self.ratio);
        parallel(self.generator * self.k_gs, behind)
    }

    /// The initial current of a three-phase fault at bus 2, in kA: the
    /// voltage there is that of the generator, `c U_rG / sqrt(3)`.
    fn at_generator(&self) -> f64 {
        self.c * U_RG / (3.0_f64.sqrt() * self.z_at_generator().norm())
    }

    /// The initial current of a line-to-earth fault at bus 1, in kA: the
    /// zero-sequence impedance of the transformer has the factor of the
    /// unit, what is at its neutral has none.
    fn line_to_earth_at_high_voltage_bus(&self) -> f64 {
        let z1 = parallel(self.unit_outside(), self.grid);
        let z0 = parallel(
            self.trafo0_hv * self.k_s + Complex64::new(0.0, 3.0 * XN),
            self.grid0,
        );
        3.0_f64.sqrt() * self.c * 110.0 / (z1 * 2.0 + z0).norm()
    }
}

fn options(maximum: bool) -> ShortCircuitOptions {
    ShortCircuitOptions {
        fault: Fault {
            maximum,
            ..ShortCircuitOptions::default().fault
        },
        ..ShortCircuitOptions::default()
    }
}

const NO_PEAK: Currents = Currents {
    method: PeakMethod::EquivalentFrequency,
    peak: false,
    thermal_s: None,
};

/// `res_bus_sc` of three-phase faults at `buses`, as a caller puts it
/// together: every network the buses need is compiled and solved for its
/// own rows.
fn three_phase(net: &Network, options: &ShortCircuitOptions, buses: &[i64]) -> ResultTable {
    three_phase_with(net, options, buses, &NO_PEAK)
}

/// The same with the columns `currents` asks for.
fn three_phase_with(
    net: &Network,
    options: &ShortCircuitOptions,
    buses: &[i64],
    currents: &Currents,
) -> ResultTable {
    let outside = compile_short_circuit(net, options).unwrap();
    let mut merged: Option<ResultTable> = None;
    for variant in outside.variants_of(buses) {
        let compiled = compile_short_circuit(
            net,
            &ShortCircuitOptions {
                variant,
                ..*options
            },
        )
        .unwrap();
        assert_eq!(compiled.variant, variant);
        let rows = compiled.rows_of(buses);
        let study = solve_faults::<DefaultLu>(&compiled.problem, &rows, false).unwrap();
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
        match merged.as_mut() {
            Some(merged) => merged.fill_from(&table),
            None => merged = Some(table),
        }
    }
    merged.unwrap()
}

fn close(found: f64, expected: f64) -> bool {
    (found / expected - 1.0).abs() < 1e-12
}

#[test]
fn the_factors_of_a_unit_from_its_data() {
    // x_T = sqrt(0.16^2 - 0.005^2) = 0.159922, sin(phi_rG) = sqrt(1 - 0.85^2) = 0.526783
    let x_t = (0.16_f64 * 0.16 - 0.005 * 0.005).sqrt();
    let with = UnitRatings {
        system_kv: 110.0,
        generator_kv: 21.0,
        trafo_hv_kv: 115.0,
        trafo_lv_kv: 21.0,
        x_t,
        xdss: 0.14,
        sin_phi: (1.0_f64 - 0.85 * 0.85).sqrt(),
        regulation: 0.05,
        tap: 0.03,
        on_load_tap_changer: true,
        c_max: 1.1,
    };
    // With a tap changer, where p_G and p_T are not read:
    // K_S = (110/21)^2 (21/115)^2 1.1 / (1 + |0.14 - 0.159922| 0.526783) = 0.995975,
    // K_G,S = 1.1 / (1 + 0.14 * 0.526783) = 1.024447.
    assert!(
        (with.outside() - 0.995975).abs() < 1e-6,
        "{}",
        with.outside()
    );
    assert!(
        (with.at_generator() - 1.024447).abs() < 1e-6,
        "{}",
        with.at_generator()
    );
    // Without one, p_G = 5 %, p_T = 3 %:
    // K_SO = 110 / (21 * 1.05) * 21/115 * 0.97 * 1.1 / (1 + 0.14 * 0.526783) = 0.905247,
    // K_G,SO = 1.024447 / 1.05 = 0.975664.
    let without = UnitRatings {
        on_load_tap_changer: false,
        ..with
    };
    assert!(
        (without.outside() - 0.905247).abs() < 1e-6,
        "{}",
        without.outside()
    );
    assert!(
        (without.at_generator() - 0.975664).abs() < 1e-6,
        "{}",
        without.at_generator()
    );
    // the formulas written out for the hand calculations below are the same
    let by_hand = hand(WITH_TAP_CHANGER, true);
    assert!(close(by_hand.k_s, with.outside()) && close(by_hand.k_gs, with.at_generator()));
    let by_hand = hand(WITHOUT_TAP_CHANGER, true);
    assert!(close(by_hand.k_s, without.outside()) && close(by_hand.k_gs, without.at_generator()));
}

#[test]
fn three_phase_faults_outside_the_unit_and_at_its_generator_by_hand() {
    for unit in [WITH_TAP_CHANGER, WITHOUT_TAP_CHANGER] {
        for maximum in [true, false] {
            let net = station(unit);
            let expected = hand(unit, maximum);
            let table = three_phase(&net, &options(maximum), &[0, 1, 2]);
            let ikss = table.column("ikss_ka").unwrap();
            // at the feeder: the feeder beside line and unit
            let at_feeder = parallel(expected.feeder, expected.line + expected.unit_outside());
            let at_feeder = expected.c * 110.0 / (3.0_f64.sqrt() * at_feeder.norm());
            assert!(close(ikss[0], at_feeder), "{} {at_feeder}", ikss[0]);
            assert!(
                close(ikss[1], expected.at_high_voltage_bus()),
                "{} {}",
                ikss[1],
                expected.at_high_voltage_bus()
            );
            assert!(
                close(ikss[2], expected.at_generator()),
                "{} {}",
                ikss[2],
                expected.at_generator()
            );
            // the impedance at the generator is written in ohm as it is,
            // the power with the nominal voltage of the bus
            let z = expected.z_at_generator();
            let (rk, xk) = (
                table.column("rk_ohm").unwrap()[2],
                table.column("xk_ohm").unwrap()[2],
            );
            assert!(close(rk, z.re) && close(xk, z.im), "{rk} {xk} {z}");
            let skss = table.column("skss_mw").unwrap()[2];
            assert!(close(skss, 3.0_f64.sqrt() * 20.0 * ikss[2]));
        }
    }
    // The numbers themselves, for the highest currents with a tap changer:
    // Z_S = 0.995975 (29.9887 * (0.002 + 0.4116j) + 0.4408 + 14.0998j) ohm
    // = 0.4988 + 26.3367j ohm, beside feeder and line 1.5311 + 8.1110j ohm:
    // 1.1 * 110 kV / (sqrt(3) * 6.3009 ohm) = 11.087 kA at bus 1;
    // at the generator 1.1 * 21 kV / (sqrt(3) * 0.26929 ohm) = 49.525 kA.
    let table = three_phase(&station(WITH_TAP_CHANGER), &options(true), &[1, 2]);
    let ikss = table.column("ikss_ka").unwrap();
    assert!((ikss[0] - 11.087194).abs() < 1e-6 && (ikss[1] - 49.525207).abs() < 1e-6);
}

#[test]
fn every_network_writes_the_rows_of_its_own_faults() {
    let net = station(WITH_TAP_CHANGER);
    let outside = compile_short_circuit(&net, &options(true)).unwrap();
    assert_eq!(outside.variant, Variant::Outside);
    assert_eq!(outside.variant_of(1), Variant::Outside);
    assert_eq!(outside.variant_of(2), Variant::AtGenerator(2));
    assert_eq!(
        outside.variants_of(&[0, 1, 2]),
        [Variant::Outside, Variant::AtGenerator(2)]
    );
    assert_eq!(outside.variants_of(&[2]), [Variant::AtGenerator(2)]);
    assert_eq!(outside.variants_of(&[1]), [Variant::Outside]);
    assert_eq!(outside.variants_of(&[]), [Variant::Outside]);
    // the network for faults outside has no row for the generator's bus
    assert_eq!(outside.rows_of(&[0, 1, 2]), [0, 1]);
    let at_generator = compile_short_circuit(
        &net,
        &ShortCircuitOptions {
            variant: Variant::AtGenerator(2),
            ..options(true)
        },
    )
    .unwrap();
    assert_eq!(at_generator.variant, Variant::AtGenerator(2));
    assert_eq!(at_generator.rows_of(&[0, 1, 2]), [2]);
    // and gives the same answers about the networks
    assert_eq!(
        at_generator.variants_of(&[0, 2]),
        outside.variants_of(&[0, 2])
    );
    // the voltage at the fault: that of the generator, 1.1 * 21 / 20
    assert_eq!(outside.problem.voltage_factor, [1.1, 1.1, 1.1]);
    assert_eq!(at_generator.problem.voltage_factor[..2], [1.1, 1.1]);
    assert!(close(
        at_generator.problem.voltage_factor[2],
        1.1 * U_RG / 20.0
    ));

    // A fault solved in the wrong network is not written: whoever does
    // not ask which network a bus needs gets no number, not a wrong one.
    let study = solve_faults::<DefaultLu>(&outside.problem, &[2], false).unwrap();
    let at_row = |_: usize| {
        let fault = &study.faults[0];
        Some(FaultValues {
            impedance: fault.impedance,
            from_voltage_source: fault.from_voltage_source,
            from_current_sources: fault.from_current_sources,
            r_over_x_equivalent_frequency: fault.r_over_x_equivalent_frequency,
        })
    };
    let table = outside.bus_results(&net, &[2], &at_row, &NO_PEAK);
    assert!(table.column("ikss_ka").unwrap()[0].is_nan());
    // Nor are the branches during it: every table of the fault is empty,
    // while the network of that bus writes them.
    let nothing = |table: &ResultTable| {
        table.column_names().all(|name| {
            table
                .column(name)
                .unwrap()
                .iter()
                .all(|value| value.is_nan())
        })
    };
    let branches_of = |compiled: &perunit::compile::short_circuit::ShortCircuit| {
        let study = solve_faults::<DefaultLu>(&compiled.problem, &[2], true).unwrap();
        let fault = &study.faults[0];
        compiled.branch_results(
            &net,
            &BranchFault {
                row: 2,
                values: FaultValues {
                    impedance: fault.impedance,
                    from_voltage_source: fault.from_voltage_source,
                    from_current_sources: fault.from_current_sources,
                    r_over_x_equivalent_frequency: fault.r_over_x_equivalent_frequency,
                },
                transfer: fault.transfer.as_deref().unwrap(),
                source_voltages: &study.source_voltages,
            },
            &NO_PEAK,
        )
    };
    let branches = branches_of(&outside);
    assert!(nothing(&branches.lines) && nothing(&branches.trafos));
    let branches = branches_of(&at_generator);
    assert!(branches.lines.column("ikss_ka").unwrap()[0] > 0.0);
    assert!(branches.trafos.column("ikss_lv_ka").unwrap()[0] > 0.0);
    // the same for an unbalanced fault
    let sequence_branches_of = |variant: Variant| {
        let seq = compile_sequence(
            &net,
            &ShortCircuitOptions {
                variant,
                ..options(true)
            },
        )
        .unwrap();
        let faults =
            solve_unbalanced::<DefaultLu>(&seq.problem(), FaultKind::LineToLine, &[2], true)
                .unwrap();
        let fault = &faults[0];
        let values = SequenceFaultValues {
            kind: FaultKind::LineToLine,
            z: fault.z,
            z0: fault.z0,
            i: fault.i,
            r_over_x_equivalent_frequency: fault.r_over_x_equivalent_frequency,
        };
        let table = seq.bus_results(
            &net,
            &[2],
            FaultKind::LineToLine,
            &|_| Some(values),
            &NO_PEAK,
        );
        let [zero, positive, negative] = fault.transfer.as_ref().unwrap();
        let branches = seq.branch_results(
            &net,
            &SequenceBranchFault {
                row: 2,
                values,
                transfer: [zero, positive, negative],
            },
            &NO_PEAK,
        );
        (table, branches)
    };
    let (table, branches) = sequence_branches_of(Variant::Outside);
    assert!(nothing(&table));
    assert!(nothing(&branches.lines) && nothing(&branches.trafos) && nothing(&branches.voltages));
    let (table, branches) = sequence_branches_of(Variant::AtGenerator(2));
    assert!(table.column("ikss_ka").unwrap()[0] > 0.0);
    assert!(branches.lines.column("ikss_b_from_ka").unwrap()[0] > 0.0);
    assert!(branches.trafos.column("ikss_b_lv_ka").unwrap()[0] > 0.0);

    // a bus at which no generator of a unit is has no network of its own
    let asked_for_nothing = compile_short_circuit(
        &net,
        &ShortCircuitOptions {
            variant: Variant::AtGenerator(1),
            ..options(true)
        },
    )
    .unwrap();
    assert_eq!(asked_for_nothing.variant, Variant::Outside);
    assert_eq!(asked_for_nothing.problem, outside.problem);
}

#[test]
fn a_line_to_earth_fault_outside_the_unit_by_hand() {
    for unit in [WITH_TAP_CHANGER, WITHOUT_TAP_CHANGER] {
        for maximum in [true, false] {
            let net = station(unit);
            let expected = hand(unit, maximum);
            let seq = compile_sequence(&net, &options(maximum)).unwrap();
            // the delta of the transformer keeps zero-sequence current
            // from the generator's bus
            assert_eq!(
                seq.zero_path,
                [ZeroPath::Earthed, ZeroPath::Earthed, ZeroPath::Open]
            );
            let fault =
                &solve_unbalanced::<DefaultLu>(&seq.problem(), FaultKind::LineToEarth, &[1], false)
                    .unwrap()[0];
            let found = fault.initial_current() * SN / (3.0_f64.sqrt() * 110.0);
            let by_hand = expected.line_to_earth_at_high_voltage_bus();
            assert!(close(found, by_hand), "{found} {by_hand}");
        }
    }
    // The number itself, for the highest currents with a tap changer:
    // Z0 of the transformer 0.995975 * (0.4408 + 13.2177j) + 30j ohm beside
    // feeder and line 5.5866 + 24.3330j ohm; with twice the 0.9207 + 6.2333j
    // ohm of the positive sequence sqrt(3) * 1.1 * 110 kV / 28.505 ohm = 7.352 kA.
    let seq = compile_sequence(&station(WITH_TAP_CHANGER), &options(true)).unwrap();
    let fault = &solve_unbalanced::<DefaultLu>(&seq.problem(), FaultKind::LineToEarth, &[1], false)
        .unwrap()[0];
    let found = fault.initial_current() * SN / (3.0_f64.sqrt() * 110.0);
    assert!((found - 7.352298).abs() < 1e-6, "{found}");
}

#[test]
fn a_line_to_earth_fault_at_the_generator_by_hand() {
    // The neutral of the generator earthed through 1000 ohm, its own
    // zero-sequence reactance 0.08 ohm: at its bus, behind the delta of the
    // transformer, this is the only way back.
    let mut net = station(WITH_TAP_CHANGER);
    net.earthings = filled(Earthing {
        index: vec![0],
        element_type: vec![Some("gen".into())],
        element: vec![0],
        x0_ohm: vec![0.08],
        rn_ohm: vec![1000.0],
        ..Earthing::default()
    });
    let expected = hand(WITH_TAP_CHANGER, true);
    let at_generator = ShortCircuitOptions {
        variant: Variant::AtGenerator(2),
        ..options(true)
    };
    let seq = compile_sequence(&net, &at_generator).unwrap();
    assert_eq!(seq.positive.variant, Variant::AtGenerator(2));
    assert_eq!(seq.rows_of(&[0, 1, 2]), [2]);
    let fault = &solve_unbalanced::<DefaultLu>(&seq.problem(), FaultKind::LineToEarth, &[2], false)
        .unwrap()[0];
    // The network is that of the three-phase fault at this bus: the
    // generator with K_G,S, the transformer without a factor, the voltage
    // that of the generator. The zero-sequence impedance of the generator
    // has its factor, what is at its neutral has none.
    let z1 = expected.z_at_generator();
    let z0 = Complex64::new(0.0, 0.08) * expected.k_gs + Complex64::new(3.0 * 1000.0, 0.0);
    let by_hand = 3.0_f64.sqrt() * 1.1 * U_RG / (z1 * 2.0 + z0).norm();
    let found = fault.initial_current() * SN / (3.0_f64.sqrt() * 20.0);
    assert!(close(found, by_hand), "{found} {by_hand}");
    // 1.1 * 21 kV / sqrt(3) across 1000 ohm: 13.3 A
    assert!((found * 1e3 - 13.34).abs() < 0.01, "{found}");
}

#[test]
fn two_units_at_one_bus_by_hand() {
    // A second generator of the same rated voltage at bus 2, with a unit
    // transformer of its own that has no tap changer.
    let mut net = station(WITH_TAP_CHANGER);
    let first = &net.trafos;
    net.trafos = filled(Trafo {
        index: vec![0, 1],
        hv_bus: vec![1, 1],
        lv_bus: vec![2, 2],
        sn_mva: vec![150.0, 100.0],
        vn_hv_kv: vec![115.0, 120.0],
        vn_lv_kv: vec![21.0, 21.0],
        vk_percent: vec![16.0, 12.0],
        vkr_percent: vec![0.5, 0.5],
        pfe_kw: vec![0.0, 0.0],
        i0_percent: vec![0.0, 0.0],
        shift_degree: vec![150.0, 150.0],
        vector_group: vec![first.vector_group[0].clone(), Some("Yd".into())],
        vk0_percent: vec![15.0, 12.0],
        vkr0_percent: vec![0.5, 0.5],
        xn_ohm: vec![XN, 0.0],
        power_station_unit: vec![true, true],
        oltc: vec![true, false],
        pt_percent: vec![f64::NAN, 2.0],
        ..Trafo::default()
    });
    net.gens = filled(Gen {
        index: vec![0, 1],
        bus: vec![2, 2],
        p_mw: vec![100.0, 60.0],
        vm_pu: vec![1.0, 1.0],
        vn_kv: vec![U_RG, U_RG],
        sn_mva: vec![150.0, 100.0],
        xdss_pu: vec![0.14, 0.16],
        rdss_ohm: vec![0.002, 0.005],
        cos_phi: vec![0.85, 0.9],
        pg_percent: vec![0.0, 7.5],
        power_station_trafo: vec![0.0, 1.0],
        ..Gen::default()
    });
    let first = hand(WITH_TAP_CHANGER, true);
    // the second unit: 12 % with 0.5 % losses at 120/21 kV and 100 MVA;
    // X"d = 0.16 at 21 kV and 100 MVA; p_G = 7.5 %, p_T = 2 %
    let x_t = (0.12_f64 * 0.12 - 0.005 * 0.005).sqrt();
    let trafo_hv = Complex64::new(0.005, x_t) * (120.0 * 120.0 / 100.0);
    let generator = Complex64::new(0.005, 0.16 * U_RG * U_RG / 100.0);
    let ratio = 120.0 / 21.0;
    let sin_phi = (1.0_f64 - 0.9 * 0.9).sqrt();
    let k_so =
        110.0 / (U_RG * 1.075) * (21.0 / 120.0) * (1.0 - 0.02) * 1.1 / (1.0 + 0.16 * sin_phi);
    let k_gso = 1.1 / (1.0 + 0.16 * sin_phi) / 1.075;

    let table = three_phase(&net, &options(true), &[1, 2]);
    let ikss = table.column("ikss_ka").unwrap();
    // Outside, every generator and every transformer has the factor of its
    // own unit. The two transformers join the same two buses, so the
    // generators are in parallel behind the transformers in parallel:
    // referred to 21 kV by the ratio of each transformer, a current
    // divides as the admittances say. The node equations of the two buses,
    // at 110 kV with the generator's bus referred by 115/21:
    let y = |z: Complex64| z.inv();
    let (ta, tb) = (first.trafo_hv * first.k_s, trafo_hv * k_so);
    let (ga, gb) = (first.generator * first.k_s, generator * k_so);
    let (na, nb) = (first.ratio, ratio);
    // currents at bus 1 (110 kV) and bus 2 (21 kV) for voltages v1, v2:
    // a transformer of ratio n and impedance z (at its high-voltage side)
    // carries (v1 - n v2) / z at bus 1 and n times that out of bus 2.
    let y11 = y(first.grid) + y(ta) + y(tb);
    let y12 = -(y(ta) * na + y(tb) * nb);
    let y22 = y(ta) * na * na + y(tb) * nb * nb + y(ga) + y(gb);
    // the impedance at bus 1: (Y^-1)_11 of the symmetric 2 x 2 matrix
    let z11 = y22 / (y11 * y22 - y12 * y12);
    let outside = 1.1 * 110.0 / (3.0_f64.sqrt() * z11.norm());
    assert!(close(ikss[0], outside), "{} {outside}", ikss[0]);
    // At the bus of the generators both units are inside: the generators
    // with K_G,S and K_G,SO, neither transformer with a factor.
    let y11 = y(first.grid) + y(first.trafo_hv) + y(trafo_hv);
    let y12 = -(y(first.trafo_hv) * na + y(trafo_hv) * nb);
    let y22 = y(first.trafo_hv) * na * na
        + y(trafo_hv) * nb * nb
        + y(first.generator * first.k_gs)
        + y(generator * k_gso);
    let z22 = y11 / (y11 * y22 - y12 * y12);
    let inside = 1.1 * U_RG / (3.0_f64.sqrt() * z22.norm());
    assert!(close(ikss[1], inside), "{} {inside}", ikss[1]);
}

/// [`station`] with a second generator at bus 2 that names no transformer:
/// 30 MVA, rated `rated_kv`, `x"d` 0.2, `cos(phi)` 0.8, 0.01 ohm.
fn with_a_generator_that_is_no_unit(mut net: Network, rated_kv: f64) -> Network {
    net.gens = filled(Gen {
        index: vec![0, 1],
        bus: vec![2, 2],
        p_mw: vec![100.0, 10.0],
        vm_pu: vec![1.0, 1.0],
        vn_kv: vec![U_RG, rated_kv],
        sn_mva: vec![150.0, 30.0],
        xdss_pu: vec![0.14, 0.2],
        rdss_ohm: vec![0.002, 0.01],
        cos_phi: vec![0.85, 0.8],
        pg_percent: vec![0.0, 0.0],
        power_station_trafo: vec![0.0, f64::NAN],
        ..Gen::default()
    });
    net
}

#[test]
fn a_generator_that_is_no_unit_at_the_bus_of_a_units_generator_by_hand() {
    // What a generator feeds into a fault at its terminals is its own:
    // with Z_GK = K_G Z_G and K_G = Un / U_rG * c_max / (1 + x"d sin(phi))
    // the voltage c Un / sqrt(3) drives
    // c / c_max * U_rG (1 + x"d sin(phi)) / (sqrt(3) Z_G), whatever Un is.
    // The factor has the voltage of the source in it. At the bus of a
    // unit's generator, for a fault there, that voltage is the rated
    // voltage of the unit's generator, so K_G of another generator at the
    // bus has that voltage where Un stands, as K_G,S of the unit's own
    // generator has. Then its current is its own again, and the current of
    // the fault does not depend on the nominal voltage the bus is given.
    let sqrt3 = 3.0_f64.sqrt();
    let sin_phi = 0.6; // of cos(phi) = 0.8
    for rated_kv in [U_RG, 20.5] {
        for maximum in [true, false] {
            let expected = hand(WITH_TAP_CHANGER, maximum);
            let generator = Complex64::new(0.01, 0.2 * rated_kv * rated_kv / 30.0);
            // K_G with the voltage of the fault, c_max whatever the case
            let k_g = U_RG / rated_kv * 1.1 / (1.0 + 0.2 * sin_phi);
            let behind = (expected.trafo_hv + expected.grid) / (expected.ratio * expected.ratio);
            let z = parallel(
                parallel(expected.generator * expected.k_gs, generator * k_g),
                behind,
            );
            let by_hand = expected.c * U_RG / (sqrt3 * z.norm());
            // The same as a sum: what the unit drives into the fault, and
            // what the other generator drives into a fault at its
            // terminals wherever it is.
            let of_the_unit = Complex64::new(expected.c * U_RG / sqrt3, 0.0)
                / parallel(expected.generator * expected.k_gs, behind);
            let its_own = Complex64::new(
                expected.c / 1.1 * rated_kv * (1.0 + 0.2 * sin_phi) / sqrt3,
                0.0,
            ) / generator;
            assert!(close((of_the_unit + its_own).norm(), by_hand));
            for bus_kv in [20.0, 21.0] {
                let mut net = with_a_generator_that_is_no_unit(station(WITH_TAP_CHANGER), rated_kv);
                net.buses.vn_kv[2] = bus_kv;
                let table = three_phase(&net, &options(maximum), &[2]);
                let ikss = table.column("ikss_ka").unwrap()[0];
                assert!(
                    close(ikss, by_hand),
                    "{rated_kv} kV at a bus of {bus_kv} kV: {ikss} {by_hand}"
                );
                let (rk, xk) = (
                    table.column("rk_ohm").unwrap()[0],
                    table.column("xk_ohm").unwrap()[0],
                );
                assert!(close(rk, z.re) && close(xk, z.im), "{rk} {xk} {z}");
            }
            // Outside the generators' bus nothing changes: the generator
            // has K_G with the nominal voltage of its bus, behind the
            // transformer with K_S.
            let net = with_a_generator_that_is_no_unit(station(WITH_TAP_CHANGER), rated_kv);
            let k_g = 20.0 / rated_kv * 1.1 / (1.0 + 0.2 * sin_phi);
            let generators = parallel(expected.generator * expected.k_s, generator * k_g);
            let unit =
                expected.trafo_hv * expected.k_s + generators * expected.ratio * expected.ratio;
            let at_high_voltage =
                expected.c * 110.0 / (sqrt3 * parallel(unit, expected.grid).norm());
            let ikss = three_phase(&net, &options(maximum), &[1])
                .column("ikss_ka")
                .unwrap()[0];
            assert!(close(ikss, at_high_voltage), "{ikss} {at_high_voltage}");
        }
    }
    // The numbers themselves, highest currents, both generators of 21 kV:
    // the unit alone 49.525 kA (above), the other generator
    // 21 kV * 1.12 / (sqrt(3) * 2.940 ohm) = 4.619 kA at its terminals,
    // together 54.142 kA; at the high-voltage bus 11.257 kA.
    let net = with_a_generator_that_is_no_unit(station(WITH_TAP_CHANGER), U_RG);
    let ikss = three_phase(&net, &options(true), &[1, 2]);
    let ikss = ikss.column("ikss_ka").unwrap();
    assert!((ikss[0] - 11.257024).abs() < 1e-6 && (ikss[1] - 54.141855).abs() < 1e-6);
}

#[test]
fn the_factors_of_a_unit_have_the_voltage_factor_of_the_generators_bus() {
    // A unit of 3 MVA whose generator is at 0.69 kV. With a tolerance of
    // 6 % the voltage factor c_max at low voltage is 1.05, and that of the
    // generator's bus is the one in K_S and K_G,S, not the 1.1 of the
    // 110 kV bus at the other side of the transformer.
    let sqrt3 = 3.0_f64.sqrt();
    for tolerance in [6, 10] {
        for maximum in [true, false] {
            let mut net = station(WITH_TAP_CHANGER);
            net.buses.vn_kv[2] = 0.69;
            net.trafos.sn_mva[0] = 3.0;
            net.trafos.vn_lv_kv[0] = 0.69;
            net.gens.vn_kv[0] = 0.69;
            net.gens.sn_mva[0] = 3.0;
            net.gens.rdss_ohm[0] = 1e-4;
            let asked = ShortCircuitOptions {
                fault: Fault {
                    maximum,
                    lv_tolerance_percent: tolerance,
                    correct_transformers_at_minimum: false,
                },
                ..ShortCircuitOptions::default()
            };
            // the voltage factors of table 1 at 0.69 kV
            let (c_max, c_min) = if tolerance == 6 {
                (1.05, 0.95)
            } else {
                (1.1, 0.9)
            };
            let c_low = if maximum { c_max } else { c_min };
            // feeder and line as in the station
            let grid = hand(WITH_TAP_CHANGER, maximum);
            let x_t = (0.16_f64 * 0.16 - 0.005 * 0.005).sqrt();
            let trafo_hv = Complex64::new(0.005, x_t) * (115.0 * 115.0 / 3.0);
            let generator = Complex64::new(1e-4, 0.14 * 0.69 * 0.69 / 3.0);
            let ratio = 115.0 / 0.69;
            let sin_phi = (1.0_f64 - 0.85 * 0.85).sqrt();
            let k_s = (110.0_f64 / 0.69).powi(2) * (0.69_f64 / 115.0).powi(2) * c_max
                / (1.0 + (0.14 - x_t).abs() * sin_phi);
            let k_gs = c_max / (1.0 + 0.14 * sin_phi);
            let unit = (generator * ratio * ratio + trafo_hv) * k_s;
            let at_high_voltage = grid.c * 110.0 / (sqrt3 * parallel(unit, grid.grid).norm());
            let behind = (trafo_hv + grid.grid) / (ratio * ratio);
            let at_generator = c_low * 0.69 / (sqrt3 * parallel(generator * k_gs, behind).norm());
            let table = three_phase(&net, &asked, &[1, 2]);
            let ikss = table.column("ikss_ka").unwrap();
            assert!(
                close(ikss[0], at_high_voltage),
                "{tolerance} %: {} {at_high_voltage}",
                ikss[0]
            );
            assert!(
                close(ikss[1], at_generator),
                "{tolerance} %: {} {at_generator}",
                ikss[1]
            );
        }
    }
}

/// [`station`] with a second unit at the same 110 kV bus, its generator at
/// a bus of its own (bus 3, 10 kV): a transformer of 100 MVA, 120/10.5 kV,
/// 12 %, without a tap changer, and a generator of 100 MVA, 10.5 kV.
fn two_stations() -> Network {
    let mut net = station(WITH_TAP_CHANGER);
    net.buses = filled(Bus {
        index: vec![0, 1, 2, 3],
        vn_kv: vec![110.0, 110.0, 20.0, 10.0],
        ..Bus::default()
    });
    net.trafos = filled(Trafo {
        index: vec![0, 1],
        hv_bus: vec![1, 1],
        lv_bus: vec![2, 3],
        sn_mva: vec![150.0, 100.0],
        vn_hv_kv: vec![115.0, 120.0],
        vn_lv_kv: vec![21.0, 10.5],
        vk_percent: vec![16.0, 12.0],
        vkr_percent: vec![0.5, 0.5],
        pfe_kw: vec![0.0, 0.0],
        i0_percent: vec![0.0, 0.0],
        shift_degree: vec![150.0, 150.0],
        vector_group: vec![Some("YNd".into()), Some("Yd".into())],
        vk0_percent: vec![15.0, 12.0],
        vkr0_percent: vec![0.5, 0.5],
        xn_ohm: vec![XN, 0.0],
        power_station_unit: vec![true, true],
        oltc: vec![true, false],
        pt_percent: vec![f64::NAN, 2.0],
        ..Trafo::default()
    });
    net.gens = filled(Gen {
        index: vec![0, 1],
        bus: vec![2, 3],
        p_mw: vec![100.0, 60.0],
        vm_pu: vec![1.0, 1.0],
        vn_kv: vec![U_RG, 10.5],
        sn_mva: vec![150.0, 100.0],
        xdss_pu: vec![0.14, 0.16],
        rdss_ohm: vec![0.002, 0.005],
        cos_phi: vec![0.85, 0.9],
        pg_percent: vec![0.0, 7.5],
        power_station_trafo: vec![0.0, 1.0],
        ..Gen::default()
    });
    net
}

#[test]
fn two_units_at_buses_of_their_own_by_hand() {
    // A fault at the bus of one generator has that unit inside and the
    // other outside.
    let net = two_stations();
    let sqrt3 = 3.0_f64.sqrt();
    let a = hand(WITH_TAP_CHANGER, true);
    // the second unit: K_SO and K_G,SO with p_G = 7.5 %, p_T = 2 %
    let x_t = (0.12_f64 * 0.12 - 0.005 * 0.005).sqrt();
    let trafo_b = Complex64::new(0.005, x_t) * (120.0 * 120.0 / 100.0);
    let generator_b = Complex64::new(0.005, 0.16 * 10.5 * 10.5 / 100.0);
    let ratio_b = 120.0 / 10.5;
    let sin_phi = (1.0_f64 - 0.9 * 0.9).sqrt();
    let k_so =
        110.0 / (10.5 * 1.075) * (10.5 / 120.0) * (1.0 - 0.02) * 1.1 / (1.0 + 0.16 * sin_phi);
    let k_gso = 1.1 / (1.0 + 0.16 * sin_phi) / 1.075;
    // each unit seen from the 110 kV bus for a fault outside it
    let outside_a = a.unit_outside();
    let outside_b = (generator_b * ratio_b * ratio_b + trafo_b) * k_so;

    let asked = compile_short_circuit(&net, &options(true)).unwrap();
    assert_eq!(
        asked.variants_of(&[0, 1, 2, 3]),
        [
            Variant::Outside,
            Variant::AtGenerator(2),
            Variant::AtGenerator(3)
        ]
    );
    let table = three_phase(&net, &options(true), &[1, 2, 3]);
    let ikss = table.column("ikss_ka").unwrap();
    // at the 110 kV bus: the feeder's side and both units, each with its factor
    let z = parallel(parallel(a.grid, outside_a), outside_b);
    let by_hand = 1.1 * 110.0 / (sqrt3 * z.norm());
    assert!(close(ikss[0], by_hand), "{} {by_hand}", ikss[0]);
    // at the bus of the first generator: its unit inside (K_G,S, the
    // transformer without a factor), the second unit outside (K_SO)
    let behind = (a.trafo_hv + parallel(a.grid, outside_b)) / (a.ratio * a.ratio);
    let z = parallel(a.generator * a.k_gs, behind);
    let by_hand = 1.1 * U_RG / (sqrt3 * z.norm());
    assert!(close(ikss[1], by_hand), "{} {by_hand}", ikss[1]);
    // at the bus of the second: the other way round, with the voltage of
    // its generator, 10.5 kV at a bus of 10 kV
    let behind = (trafo_b + parallel(a.grid, outside_a)) / (ratio_b * ratio_b);
    let z = parallel(generator_b * k_gso, behind);
    let by_hand = 1.1 * 10.5 / (sqrt3 * z.norm());
    assert!(close(ikss[2], by_hand), "{} {by_hand}", ikss[2]);
}

#[test]
fn the_peak_current_of_a_unit_by_method_c_by_hand() {
    // Method C: the impedance at the fault with every reactance at the
    // equivalent frequency of 20 Hz (0.4 of it at 50 Hz), R/X of that
    // times 0.4, kappa = 1.02 + 0.98 exp(-3 R/X). The generator has its
    // fictitious resistance there, 0.05 X"d for 150 MVA above 1 kV, and
    // that impedance has the factor the generator has in the network of
    // the fault: K_S outside the unit, K_G,S at the generator's bus.
    let net = station(WITH_TAP_CHANGER);
    let expected = hand(WITH_TAP_CHANGER, true);
    let slow = |z: Complex64| Complex64::new(z.re, 0.4 * z.im);
    let x_g = expected.generator.im;
    let generator = Complex64::new(0.05 * x_g, 0.4 * x_g);
    let (trafo, grid) = (slow(expected.trafo_hv), slow(expected.grid));
    let t2 = expected.ratio * expected.ratio;
    let kappa = |z: Complex64| 1.02 + 0.98 * (-3.0 * z.re / z.im * 0.4).exp();
    let at_high_voltage = kappa(parallel((generator * t2 + trafo) * expected.k_s, grid));
    let at_generator = kappa(parallel(generator * expected.k_gs, (trafo + grid) / t2));
    let table = three_phase_with(
        &net,
        &options(true),
        &[1, 2],
        &Currents {
            method: PeakMethod::EquivalentFrequency,
            peak: true,
            thermal_s: None,
        },
    );
    let (ikss, ip) = (
        table.column("ikss_ka").unwrap(),
        table.column("ip_ka").unwrap(),
    );
    let sqrt2 = 2.0_f64.sqrt();
    assert!(
        close(
            ip[0],
            at_high_voltage * sqrt2 * expected.at_high_voltage_bus()
        ),
        "{} {at_high_voltage}",
        ip[0] / (sqrt2 * ikss[0])
    );
    assert!(
        close(ip[1], at_generator * sqrt2 * expected.at_generator()),
        "{} {at_generator}",
        ip[1] / (sqrt2 * ikss[1])
    );
    // with the factor of the other network on the fictitious resistance,
    // or with none, the factor of the peak current would differ
    let wrong = kappa(parallel(generator * expected.k_s, (trafo + grid) / t2));
    assert!((wrong / at_generator - 1.0).abs() > 1e-4);
}

#[test]
fn a_generator_that_is_no_unit_at_another_bus_has_the_voltage_of_its_own_bus() {
    // 2 km of line from the bus of the unit's generator to a bus 3 of
    // 20 kV, and there a generator that names no transformer: 30 MVA,
    // 20.5 kV, x"d 0.2, cos(phi) 0.8, 0.01 ohm. For a fault at the bus of
    // the unit's generator the voltage of the fault is that of the unit's
    // generator, and K_G of a generator at that bus has it. The generator
    // at bus 3 is not at that bus: in that network too its K_G has the
    // nominal voltage of its own bus, 20 kV.
    let sqrt3 = 3.0_f64.sqrt();
    let mut net = with_a_generator_that_is_no_unit(station(WITH_TAP_CHANGER), 20.5);
    net.buses = filled(Bus {
        index: vec![0, 1, 2, 3],
        vn_kv: vec![110.0, 110.0, 20.0, 20.0],
        ..Bus::default()
    });
    net.lines = filled(Line {
        index: vec![0, 1],
        from_bus: vec![0, 2],
        to_bus: vec![1, 3],
        length_km: vec![12.0, 2.0],
        r_ohm_per_km: vec![0.1, 0.1],
        x_ohm_per_km: vec![0.4, 0.3],
        c_nf_per_km: vec![0.0, 0.0],
        endtemp_degree: vec![80.0, 80.0],
        ..Line::default()
    });
    net.gens.bus[1] = 3;
    for maximum in [true, false] {
        let expected = hand(WITH_TAP_CHANGER, maximum);
        // the line at the temperature it reaches, for the lowest currents
        let warm = if maximum { 1.0 } else { 1.24 };
        let line = Complex64::new(2.0 * 0.1 * warm, 2.0 * 0.3);
        let generator = Complex64::new(0.01, 0.2 * 20.5 * 20.5 / 30.0);
        let k_g = 20.0 / 20.5 * 1.1 / (1.0 + 0.2 * 0.6);
        // At bus 2, in the network of that bus: the unit as for a fault at
        // its generator, beside line and generator.
        let z = parallel(expected.z_at_generator(), line + generator * k_g);
        let by_hand = expected.c * U_RG / (sqrt3 * z.norm());
        // At bus 3, outside the unit: K_S on its generator and transformer.
        let behind =
            (expected.trafo_hv * expected.k_s + expected.grid) / (expected.ratio * expected.ratio);
        let z3 = parallel(
            generator * k_g,
            line + parallel(expected.generator * expected.k_s, behind),
        );
        let at_bus_3 = expected.c * 20.0 / (sqrt3 * z3.norm());
        let table = three_phase(&net, &options(maximum), &[2, 3]);
        let ikss = table.column("ikss_ka").unwrap();
        assert!(close(ikss[0], by_hand), "{} {by_hand}", ikss[0]);
        assert!(close(ikss[1], at_bus_3), "{} {at_bus_3}", ikss[1]);
        // with the voltage of the unit's generator in its K_G the current
        // at bus 2 would be smaller by 0.3 %
        let wrong = generator * (U_RG / 20.5 * 1.1 / (1.0 + 0.2 * 0.6));
        let wrong = parallel(expected.z_at_generator(), line + wrong);
        assert!((z.norm() / wrong.norm() - 1.0 + 3.0e-3).abs() < 2e-4);
    }
    // The numbers themselves, highest currents: K_G = 20 / 20.5 * 1.1 / 1.12
    // = 0.958188 on 0.0100 + 2.8017j ohm, with the line 0.2096 + 3.2845j
    // ohm beside the 0.00946 + 0.26913j ohm of the unit:
    // 1.1 * 21 kV / (sqrt(3) * 0.24893 ohm) = 53.576 kA at bus 2;
    // 1.1 * 20 kV / (sqrt(3) * 0.67128 ohm) = 18.922 kA at bus 3.
    let table = three_phase(&net, &options(true), &[2, 3]);
    let ikss = table.column("ikss_ka").unwrap();
    assert!((ikss[0] - 53.575931).abs() < 1e-6 && (ikss[1] - 18.921590).abs() < 1e-6);
}

#[test]
fn the_peak_current_at_a_units_bus_with_a_generator_that_is_no_unit_by_hand() {
    // Method C at the bus of the unit's generator, where a second
    // generator sits that names no transformer: 30 MVA, 20.5 kV, x"d 0.2.
    // For the peak current it has its fictitious resistance, 0.07 X"d
    // below 100 MVA, and that impedance has the factor the generator has
    // in the network of the fault: K_G with the voltage of the fault,
    // 21 / 20.5 * 1.1 / 1.12 = 1.006098.
    let net = with_a_generator_that_is_no_unit(station(WITH_TAP_CHANGER), 20.5);
    let expected = hand(WITH_TAP_CHANGER, true);
    let slow = |z: Complex64| Complex64::new(z.re, 0.4 * z.im);
    let kappa = |z: Complex64| 1.02 + 0.98 * (-3.0 * z.re / z.im * 0.4).exp();
    let x_g = expected.generator.im;
    let x_other = 0.2 * 20.5 * 20.5 / 30.0;
    let k_g = U_RG / 20.5 * 1.1 / (1.0 + 0.2 * 0.6);
    let fictitious = Complex64::new(0.05 * x_g, 0.4 * x_g) * expected.k_gs;
    let of_the_other = Complex64::new(0.07 * x_other, 0.4 * x_other);
    let behind =
        (slow(expected.trafo_hv) + slow(expected.grid)) / (expected.ratio * expected.ratio);
    let at_fault = |other: Complex64| kappa(parallel(parallel(fictitious, other), behind));
    let factor = at_fault(of_the_other * k_g);
    // the initial current, as in the test of that generator above
    let generator = Complex64::new(0.01, x_other);
    let z = parallel(expected.z_at_generator(), generator * k_g);
    let initial = 1.1 * U_RG / (3.0_f64.sqrt() * z.norm());
    let table = three_phase_with(
        &net,
        &options(true),
        &[2],
        &Currents {
            method: PeakMethod::EquivalentFrequency,
            peak: true,
            thermal_s: None,
        },
    );
    let (ikss, ip) = (
        table.column("ikss_ka").unwrap()[0],
        table.column("ip_ka").unwrap()[0],
    );
    assert!(close(ikss, initial), "{ikss} {initial}");
    let found = ip / (2.0_f64.sqrt() * ikss);
    assert!(
        close(ip, factor * 2.0_f64.sqrt() * initial),
        "{found} {factor}"
    );
    // Z_c = 0.015808 + 0.098313j ohm: R/X = 0.064319, kappa = 1.828028,
    // 1.828028 * sqrt(2) * 54.254481 kA = 140.260 kA
    assert!((factor - 1.828028).abs() < 1e-6 && (ip - 140.259841).abs() < 1e-5);
    // What tells the factors of that impedance apart: with K_G of the
    // nominal voltage of the bus (20 / 20.5 * 1.1 / 1.12) kappa is smaller
    // by 3.3e-5, without a factor by 4.0e-6; with the resistance of the
    // generator in place of the fictitious one it is larger by 0.8 %.
    let nominal = at_fault(of_the_other * (20.0 / 20.5 * 1.1 / (1.0 + 0.2 * 0.6)));
    assert!((nominal / factor - 1.0 + 3.26e-5).abs() < 1e-6);
    assert!((at_fault(of_the_other) / factor - 1.0 + 3.98e-6).abs() < 1e-7);
    let real = at_fault(Complex64::new(0.01, 0.4 * x_other) * k_g);
    assert!((real / factor - 1.0 - 7.9e-3).abs() < 1e-4);
}

#[test]
fn a_line_to_earth_fault_with_the_neutral_of_a_generator_through_a_small_reactance() {
    // The neutral of the unit's generator earthed through 2 ohm of
    // reactance, its own zero-sequence impedance 0.02 + 0.2j ohm, and 2 km
    // of line from its bus to a bus 3. The zero-sequence impedance of the
    // generator has the factor the generator has in the network of the
    // fault, what is at its neutral has none. What tells the factors
    // apart: at the generator's bus the current without a factor is larger
    // by 7.3e-4; at bus 3 with K_G,S = 1.024 in place of K_S = 0.996 it is
    // smaller by 5.5e-4, and without a factor by 7.8e-5.
    let sqrt3 = 3.0_f64.sqrt();
    let mut net = station(WITH_TAP_CHANGER);
    net.buses = filled(Bus {
        index: vec![0, 1, 2, 3],
        vn_kv: vec![110.0, 110.0, 20.0, 20.0],
        ..Bus::default()
    });
    net.lines = filled(Line {
        index: vec![0, 1],
        from_bus: vec![0, 2],
        to_bus: vec![1, 3],
        length_km: vec![12.0, 2.0],
        r_ohm_per_km: vec![0.1, 0.1],
        x_ohm_per_km: vec![0.4, 0.3],
        c_nf_per_km: vec![0.0, 0.0],
        r0_ohm_per_km: vec![0.3, 0.4],
        x0_ohm_per_km: vec![1.2, 1.2],
        c0_nf_per_km: vec![0.0, 0.0],
        endtemp_degree: vec![80.0, 80.0],
        ..Line::default()
    });
    net.earthings = filled(Earthing {
        index: vec![0],
        element_type: vec![Some("gen".into())],
        element: vec![0],
        r0_ohm: vec![0.02],
        x0_ohm: vec![0.2],
        xn_ohm: vec![2.0],
        ..Earthing::default()
    });
    let expected = hand(WITH_TAP_CHANGER, true);
    let own = Complex64::new(0.02, 0.2);
    let neutral = Complex64::new(0.0, 3.0 * 2.0);
    let current = |options: &ShortCircuitOptions, bus: i64, kv: f64| {
        let seq = compile_sequence(&net, options).unwrap();
        let rows = seq.rows_of(&[bus]);
        assert_eq!(rows.len(), 1);
        let fault =
            &solve_unbalanced::<DefaultLu>(&seq.problem(), FaultKind::LineToEarth, &rows, false)
                .unwrap()[0];
        fault.initial_current() * SN / (sqrt3 * kv)
    };

    // At the generator's bus, in the network of that bus: K_G,S on the
    // generator, also in the zero sequence; the voltage of the generator.
    let at_generator = ShortCircuitOptions {
        variant: Variant::AtGenerator(2),
        ..options(true)
    };
    let z1 = expected.z_at_generator();
    let z0 = own * expected.k_gs + neutral;
    let by_hand = sqrt3 * 1.1 * U_RG / (z1 * 2.0 + z0).norm();
    let found = current(&at_generator, 2, 20.0);
    assert!(close(found, by_hand), "{found} {by_hand}");
    // 1.1 * 21 kV * sqrt(3) / 6.7433 ohm = 5.9334 kA
    assert!((found - 5.9334).abs() < 1e-4, "{found}");
    let without_factor = sqrt3 * 1.1 * U_RG / (z1 * 2.0 + own + neutral).norm();
    assert!((without_factor / by_hand - 1.0 - 7.3e-4).abs() < 2e-5);

    // At bus 3, 2 km away, the fault is outside the unit: K_S on generator
    // and transformer, also on the generator's zero-sequence impedance.
    // The delta of the transformer keeps the rest of the network out of
    // the zero sequence.
    let line = Complex64::new(2.0 * 0.1, 2.0 * 0.3);
    let line0 = Complex64::new(2.0 * 0.4, 2.0 * 1.2);
    let behind =
        (expected.trafo_hv * expected.k_s + expected.grid) / (expected.ratio * expected.ratio);
    let z1 = line + parallel(expected.generator * expected.k_s, behind);
    let z0 = line0 + own * expected.k_s + neutral;
    let by_hand = sqrt3 * 1.1 * 20.0 / (z1 * 2.0 + z0).norm();
    let found = current(&options(true), 3, 20.0);
    assert!(close(found, by_hand), "{found} {by_hand}");
    let with_the_other = line0 + own * expected.k_gs + neutral;
    let with_the_other = sqrt3 * 1.1 * 20.0 / (z1 * 2.0 + with_the_other).norm();
    assert!((with_the_other / by_hand - 1.0 + 5.5e-4).abs() < 2e-5);
    let without_factor = sqrt3 * 1.1 * 20.0 / (z1 * 2.0 + line0 + own + neutral).norm();
    assert!((without_factor / by_hand - 1.0 + 7.8e-5).abs() < 2e-6);

    // A generator that is no unit at the same bus, its neutral earthed the
    // same way and that of the unit's generator isolated: in the network
    // of the bus it has K_G with the voltage of the fault, in the zero
    // sequence too.
    let mut net = with_a_generator_that_is_no_unit(net, 20.5);
    net.earthings.element[0] = 1;
    let seq = compile_sequence(&net, &at_generator).unwrap();
    let fault = &solve_unbalanced::<DefaultLu>(&seq.problem(), FaultKind::LineToEarth, &[2], false)
        .unwrap()[0];
    let found = fault.initial_current() * SN / (sqrt3 * 20.0);
    let generator = Complex64::new(0.01, 0.2 * 20.5 * 20.5 / 30.0);
    let k_g = U_RG / 20.5 * 1.1 / (1.0 + 0.2 * 0.6);
    let z1 = parallel(expected.z_at_generator(), generator * k_g);
    let z0 = own * k_g + neutral;
    let by_hand = sqrt3 * 1.1 * U_RG / (z1 * 2.0 + z0).norm();
    assert!(close(found, by_hand), "{found} {by_hand}");
}

/// What `compile_short_circuit` says to a network it refuses.
fn refusal(net: &Network) -> String {
    compile_short_circuit(net, &options(true))
        .unwrap_err()
        .to_string()
}

#[test]
fn a_unit_whose_data_do_not_fit_together_is_refused_by_name() {
    // the transformer that the generator names does not exist
    let mut net = station(WITH_TAP_CHANGER);
    net.gens.power_station_trafo[0] = 7.0;
    assert_eq!(
        refusal(&net),
        "gen[0].power_station_trafo names a transformer that does not exist"
    );
    net.gens.power_station_trafo[0] = 0.5;
    assert_eq!(
        refusal(&net),
        "gen[0].power_station_trafo names a transformer that does not exist"
    );
    // a generator out of service names nothing
    net.gens.in_service[0] = false;
    assert!(compile_short_circuit(&net, &options(true)).is_ok());

    // the transformer is not marked: it would have K_T and K_S
    let mut net = station(WITH_TAP_CHANGER);
    net.trafos.power_station_unit[0] = false;
    assert!(
        refusal(&net).starts_with(
            "gen[0].power_station_trafo names a transformer whose power_station_unit is not set"
        ),
        "{}",
        refusal(&net)
    );

    // two generators in service name one transformer
    let mut net = station(WITH_TAP_CHANGER);
    net.gens = filled(Gen {
        index: vec![0, 4],
        bus: vec![2, 2],
        p_mw: vec![100.0, 100.0],
        vm_pu: vec![1.0, 1.0],
        vn_kv: vec![U_RG, U_RG],
        sn_mva: vec![150.0, 150.0],
        xdss_pu: vec![0.14, 0.14],
        rdss_ohm: vec![0.002, 0.002],
        cos_phi: vec![0.85, 0.85],
        power_station_trafo: vec![0.0, 0.0],
        ..Gen::default()
    });
    assert_eq!(
        refusal(&net),
        "gen[4].power_station_trafo names a transformer that another generator in service names already"
    );
    net.gens.in_service[0] = false;
    assert!(compile_short_circuit(&net, &options(true)).is_ok());

    // the generator is not at the low-voltage side of its transformer
    let mut net = station(WITH_TAP_CHANGER);
    net.gens.bus[0] = 1;
    assert_eq!(
        refusal(&net),
        "gen[0].power_station_trafo names a transformer whose low-voltage side is not at the bus of the generator"
    );

    // values that are no off-load tap, no range of regulation, no power factor
    for bad in [100.0, -250.0, f64::INFINITY] {
        let mut net = station(WITHOUT_TAP_CHANGER);
        net.trafos.pt_percent[0] = bad;
        assert!(
            refusal(&net)
                .starts_with("trafo[0].pt_percent has to be the position of an off-load tap"),
            "{}",
            refusal(&net)
        );
        // with an on-load tap changer the column is not read
        net.trafos.oltc[0] = true;
        assert!(compile_short_circuit(&net, &options(true)).is_ok());
    }
    let mut net = station(WITHOUT_TAP_CHANGER);
    net.gens.pg_percent[0] = -100.0;
    assert!(
        refusal(&net).starts_with("gen[0].pg_percent has to be a range of the voltage regulation"),
        "{}",
        refusal(&net)
    );
    let mut net = station(WITH_TAP_CHANGER);
    net.gens.cos_phi[0] = 1.2;
    assert_eq!(refusal(&net), "gen[0].cos_phi has to be between 0 and 1");
    net.gens.cos_phi[0] = f64::NAN;
    assert_eq!(refusal(&net), "gen[0].cos_phi has no usable value");
    // the transformer's own values, which the factor is made of
    let mut net = station(WITH_TAP_CHANGER);
    net.trafos.vn_lv_kv[0] = f64::NAN;
    assert_eq!(
        compile_short_circuit(&net, &options(true)).unwrap_err(),
        CompileError::MissingValue {
            element: ElementRef::new(Kind::Trafo, 0),
            column: "vn_lv_kv"
        }
    );
    // The resistive part of its impedance above the impedance: x_T of the
    // factor would be the root of a negative number. Said of the
    // transformer, also where it is out of service and nothing else reads
    // the two values.
    for in_service in [true, false] {
        let mut net = station(WITH_TAP_CHANGER);
        net.trafos.vkr_percent[0] = 17.0;
        net.trafos.in_service[0] = in_service;
        assert_eq!(
            refusal(&net),
            "trafo[0].vkr_percent exceeds vk_percent: the resistive part of an impedance cannot exceed the impedance"
        );
    }
    // Rated voltages with which the factor is nothing: K_S has the square
    // of U_nQ / U_rG, which is zero here.
    let mut net = station(WITH_TAP_CHANGER);
    net.gens.vn_kv[0] = 1e200;
    assert_eq!(
        refusal(&net),
        "gen[0].power_station_trafo names a transformer with which the correction factor of the power station unit is not usable: check the rated voltages of both"
    );
    for unit in [WITH_TAP_CHANGER, WITHOUT_TAP_CHANGER] {
        // A factor that is a number above zero and leaves the transformer
        // an impedance whose reciprocal is none: said here and by name,
        // not by the solver when it finds the admittance matrix unusable.
        let mut net = station(unit);
        net.gens.xdss_pu[0] = 1e300;
        let expected = "gen[0].power_station_trafo names a transformer that has no usable impedance with the correction factor of the power station unit: check the rated values of both";
        assert_eq!(refusal(&net), expected);
        assert_eq!(
            compile_sequence(&net, &options(true))
                .map(|_| ())
                .unwrap_err()
                .to_string(),
            expected
        );
        // In the network for a fault at the generator's bus the
        // transformer has no factor, and the network compiles.
        let at_generator = ShortCircuitOptions {
            variant: Variant::AtGenerator(2),
            ..options(true)
        };
        assert!(compile_short_circuit(&net, &at_generator).is_ok());
    }
    // The same where the admittance with the factor is still a number and
    // the impedance at the equivalent frequency of method C is none. For a
    // large x"d the factor K is about 1.9 / x"d and the transformer has
    // 0.118 K p.u.; the reciprocal of a complex number divides by the
    // square of its magnitude. From x"d = 3.01e153 (2.91e153 for the unit
    // without a tap changer of these tests, whose factor has p_G and p_T)
    // the admittance is above 1.34e154 p.u., the root of the largest
    // number there is: the impedance that the matrix for the equivalent
    // frequency takes back from it is none. From 1.4e161 the square of the
    // impedance is zero and the admittance itself is not finite. Whichever
    // comes first, the unit is named; below, the network compiles.
    let unusable = "gen[0].power_station_trafo names a transformer that has no usable impedance with the correction factor of the power station unit: check the rated values of both";
    let refused_in_every_sequence = |net: &Network| {
        assert_eq!(refusal(net), unusable);
        assert_eq!(
            compile_sequence(net, &options(true))
                .map(|_| ())
                .unwrap_err()
                .to_string(),
            unusable
        );
    };
    for unit in [WITH_TAP_CHANGER, WITHOUT_TAP_CHANGER] {
        for xdss in [3.2e153, 1e154, 1e158, 1e161, 1e162] {
            let mut net = station(unit);
            net.gens.xdss_pu[0] = xdss;
            refused_in_every_sequence(&net);
        }
        let mut net = station(unit);
        net.gens.xdss_pu[0] = 2.5e153;
        assert!(compile_sequence(&net, &options(true)).is_ok());
    }
    // without a tap changer K_SO has 1 / (1 + p_G)
    let mut net = station(WITHOUT_TAP_CHANGER);
    net.gens.pg_percent[0] = 1e160;
    refused_in_every_sequence(&net);
    // with one K_S has the squares of the rated voltages: (1 / 1e80)^2
    let mut net = station(WITH_TAP_CHANGER);
    net.trafos.vn_hv_kv[0] = 1e80;
    refused_in_every_sequence(&net);
    let mut net = station(WITH_TAP_CHANGER);
    net.gens.vn_kv[0] = 1e78;
    refused_in_every_sequence(&net);
    // An impedance that the factor makes zero outright: K_SO has the rated
    // voltage of the low-voltage winding, and so has the impedance, twice.
    // The transformer has an impedance in its own columns, so it is the
    // unit that is named, not the transformer as one without impedance.
    let mut net = station(WITHOUT_TAP_CHANGER);
    net.trafos.vn_lv_kv[0] = 1e-120;
    refused_in_every_sequence(&net);
    // a transformer without impedance of its own is said to be that
    let mut net = station(WITH_TAP_CHANGER);
    net.trafos.vk_percent[0] = 0.0;
    net.trafos.vkr_percent[0] = 0.0;
    assert_eq!(refusal(&net), "trafo[0] has no series impedance");
    // The zero sequence has the factor too. With 1e-150 % in the zero
    // sequence, nothing at the neutral, and K_SO = 9e-21 of p_G = 1e22 %,
    // the positive sequence is usable (0.118 K p.u.) and the zero-sequence
    // impedance, 7e-153 K p.u., has no reciprocal: the unit is named for a
    // fault that needs the zero sequence, and three-phase faults are
    // calculated. With a tap changer p_G is not read, and nothing is
    // refused.
    let mut net = station(WITHOUT_TAP_CHANGER);
    net.gens.pg_percent[0] = 1e22;
    net.trafos.vk0_percent[0] = 1e-150;
    net.trafos.vkr0_percent[0] = 0.0;
    net.trafos.xn_ohm[0] = 0.0;
    assert!(compile_short_circuit(&net, &options(true)).is_ok());
    assert_eq!(
        compile_sequence(&net, &options(true))
            .map(|_| ())
            .unwrap_err()
            .to_string(),
        unusable
    );
    net.trafos.oltc[0] = true;
    assert!(compile_sequence(&net, &options(true)).is_ok());
    // In the network of a fault at the generator's bus the transformer has
    // no factor. One of 1e-200 MVA has no usable impedance there (2e201
    // p.u.), while x"d = 1e100 gives it one outside, K_S being 2e-100: the
    // refusal says which network it is about.
    let mut net = station(WITH_TAP_CHANGER);
    net.trafos.sn_mva[0] = 1e-200;
    net.gens.xdss_pu[0] = 1e100;
    assert!(compile_short_circuit(&net, &options(true)).is_ok());
    let at_generator = ShortCircuitOptions {
        variant: Variant::AtGenerator(2),
        ..options(true)
    };
    assert_eq!(
        compile_short_circuit(&net, &at_generator)
            .unwrap_err()
            .to_string(),
        "gen[0].power_station_trafo names a transformer that has no usable impedance in the network of a fault at the generator's bus, where it has no correction factor: check its rated values"
    );
    // The admittances of the two-port can be what says it. A high-voltage
    // winding rated 1e-152 kV gives the transformer a ratio of about
    // 1e-154, and the admittance at its high-voltage side is the series
    // admittance over the square of the ratio: not finite, while the
    // series impedance is a number with a reciprocal. Without a tap
    // changer K_SO has the ratio of the rated voltages, and the network
    // for faults outside the unit compiles; in the network of a fault at
    // the generator's bus no factor stands against the ratio, and the
    // unit is named for that admittance alone. The zero sequence of the
    // network outside has the factor and the ratio, and names the unit
    // for it.
    let mut net = station(WITHOUT_TAP_CHANGER);
    net.trafos.vn_hv_kv[0] = 1e-152;
    assert!(compile_short_circuit(&net, &options(true)).is_ok());
    assert_eq!(
        compile_sequence(&net, &options(true))
            .map(|_| ())
            .unwrap_err()
            .to_string(),
        unusable
    );
    assert_eq!(
        compile_short_circuit(&net, &at_generator)
            .unwrap_err()
            .to_string(),
        "gen[0].power_station_trafo names a transformer that has no usable impedance in the network of a fault at the generator's bus, where it has no correction factor: check its rated values"
    );
}

/// [`two_stations`] with labels that are not the positions of the rows:
/// the transformers are 5 and 9, the generators 7 and 3. Generator 7 names
/// transformer 5 and is at bus 2, generator 3 names transformer 9 and is
/// at bus 3.
fn two_stations_with_labels() -> Network {
    let mut net = two_stations();
    net.trafos.index = vec![5, 9];
    net.gens.index = vec![7, 3];
    net.gens.power_station_trafo = vec![5.0, 9.0];
    net
}

#[test]
fn a_refusal_names_the_unit_it_is_about_by_its_labels() {
    // Every refusal of a unit, once for each of two units: what is said
    // has the label of that unit's generator or transformer, which is not
    // its position in the table and not the label of the other unit.
    assert!(compile_sequence(&two_stations_with_labels(), &options(true)).is_ok());
    // position of the unit, label of its generator, of its transformer, bus of its generator
    for (u, generator, trafo, bus) in [(0, 7, 5, 2), (1, 3, 9, 3)] {
        let refused = |change: &dyn Fn(&mut Network)| {
            let mut net = two_stations_with_labels();
            change(&mut net);
            refusal(&net)
        };
        let of_the_generator =
            |problem: &str| format!("gen[{generator}].power_station_trafo {problem}");
        let unusable = of_the_generator(
            "names a transformer that has no usable impedance with the correction factor of the power station unit: check the rated values of both",
        );
        // no usable impedance with the factor, at the power frequency
        // (1e300), at the equivalent frequency only (1e154), and zero
        // outright
        for xdss in [1e300, 1e158, 1e154] {
            assert_eq!(refused(&|net| net.gens.xdss_pu[u] = xdss), unusable);
        }
        assert_eq!(
            refused(&|net| {
                net.trafos.oltc[u] = false;
                net.trafos.vn_lv_kv[u] = 1e-120;
            }),
            unusable
        );
        // in the zero sequence only
        let mut net = two_stations_with_labels();
        net.trafos.oltc[u] = false;
        net.trafos.pt_percent[u] = f64::NAN;
        net.gens.pg_percent[u] = 1e22;
        net.trafos.vector_group[u] = Some("YNd".into());
        net.trafos.vk0_percent[u] = 1e-150;
        net.trafos.vkr0_percent[u] = 0.0;
        net.trafos.xn_ohm[u] = 0.0;
        assert!(compile_short_circuit(&net, &options(true)).is_ok());
        assert_eq!(
            compile_sequence(&net, &options(true))
                .map(|_| ())
                .unwrap_err()
                .to_string(),
            unusable
        );
        // in the network of a fault at the generator's bus
        let mut net = two_stations_with_labels();
        net.trafos.oltc[u] = true;
        net.trafos.sn_mva[u] = 1e-200;
        net.gens.xdss_pu[u] = 1e100;
        assert!(compile_short_circuit(&net, &options(true)).is_ok());
        let at_generator = ShortCircuitOptions {
            variant: Variant::AtGenerator(bus),
            ..options(true)
        };
        assert_eq!(
            compile_short_circuit(&net, &at_generator)
                .unwrap_err()
                .to_string(),
            of_the_generator(
                "names a transformer that has no usable impedance in the network of a fault at the generator's bus, where it has no correction factor: check its rated values"
            )
        );
        // and the network of the other generator's bus, where this
        // transformer has its factor, compiles
        let at_the_other = ShortCircuitOptions {
            variant: Variant::AtGenerator(5 - bus),
            ..options(true)
        };
        assert!(compile_short_circuit(&net, &at_the_other).is_ok());

        // a factor that is no number above zero: K_S has (U_nQ / U_rG)^2
        assert_eq!(
            refused(&|net| {
                net.trafos.oltc[u] = true;
                net.gens.vn_kv[u] = 1e200;
            }),
            of_the_generator(
                "names a transformer with which the correction factor of the power station unit is not usable: check the rated voltages of both"
            )
        );
        // The transformer that is named. A position is no label here: no
        // transformer is labelled 0 or 1.
        assert_eq!(
            refused(&|net| net.gens.power_station_trafo[u] = u as f64),
            of_the_generator("names a transformer that does not exist")
        );
        assert_eq!(
            refused(&|net| net.trafos.power_station_unit[u] = false),
            of_the_generator(
                "names a transformer whose power_station_unit is not set: it would have the factor of a network transformer and that of the unit"
            )
        );
        assert_eq!(
            refused(&|net| net.gens.bus[u] = 1),
            of_the_generator(
                "names a transformer whose low-voltage side is not at the bus of the generator"
            )
        );
        // A third generator, labelled 4, at the same bus names the same
        // transformer: it is the one that comes later in the table that is
        // refused, by its label.
        assert_eq!(
            refused(&|net| {
                let first = net.gens.clone();
                net.gens = filled(Gen {
                    index: vec![7, 3, 4],
                    bus: vec![2, 3, bus],
                    p_mw: vec![100.0, 60.0, 10.0],
                    vm_pu: vec![1.0; 3],
                    vn_kv: vec![first.vn_kv[0], first.vn_kv[1], first.vn_kv[u]],
                    sn_mva: vec![150.0, 100.0, 30.0],
                    xdss_pu: vec![0.14, 0.16, 0.2],
                    rdss_ohm: vec![0.002, 0.005, 0.01],
                    cos_phi: vec![0.85, 0.9, 0.8],
                    pg_percent: vec![0.0, 7.5, 0.0],
                    power_station_trafo: vec![5.0, 9.0, trafo as f64],
                    ..Gen::default()
                });
            }),
            "gen[4].power_station_trafo names a transformer that another generator in service names already"
        );
        // the values of the generator
        assert_eq!(
            refused(&|net| net.gens.cos_phi[u] = 1.2),
            format!("gen[{generator}].cos_phi has to be between 0 and 1")
        );
        assert_eq!(
            refused(&|net| net.gens.pg_percent[u] = -100.0),
            format!(
                "gen[{generator}].pg_percent has to be a range of the voltage regulation, above -100"
            )
        );
        assert_eq!(
            refused(&|net| net.gens.xdss_pu[u] = f64::NAN),
            format!("gen[{generator}].xdss_pu has no usable value")
        );
        assert_eq!(
            refused(&|net| net.gens.vn_kv[u] = -21.0),
            format!("gen[{generator}].vn_kv has to be positive")
        );
        // the values of the transformer
        assert_eq!(
            refused(&|net| {
                net.trafos.oltc[u] = false;
                net.trafos.pt_percent[u] = 100.0;
            }),
            format!(
                "trafo[{trafo}].pt_percent has to be the position of an off-load tap in percent of the rated voltage, between -100 and 100"
            )
        );
        assert_eq!(
            refused(&|net| net.trafos.vkr_percent[u] = 17.0),
            format!(
                "trafo[{trafo}].vkr_percent exceeds vk_percent: the resistive part of an impedance cannot exceed the impedance"
            )
        );
        assert_eq!(
            refused(&|net| net.trafos.vn_lv_kv[u] = f64::NAN),
            format!("trafo[{trafo}].vn_lv_kv has no usable value")
        );
        assert_eq!(
            refused(&|net| net.trafos.vn_hv_kv[u] = 0.0),
            format!("trafo[{trafo}].vn_hv_kv has to be positive")
        );
        assert_eq!(
            refused(&|net| net.trafos.vk_percent[u] = f64::NAN),
            format!("trafo[{trafo}].vk_percent has no usable value")
        );
    }
    // Generators of units at one bus with different rated voltages: the
    // one that comes later in the table is named, by its label.
    let mut net = two_stations_with_labels();
    net.trafos.lv_bus[1] = 2;
    net.gens.bus[1] = 2;
    assert_eq!(
        refusal(&net),
        "gen[3].vn_kv differs from that of another generator of a power station unit at the same bus: the voltage at a fault there has to be one"
    );
    net.gens.index = vec![3, 7];
    net.gens.power_station_trafo = vec![5.0, 9.0];
    assert!(refusal(&net).starts_with("gen[7].vn_kv differs from that of another generator"));
}

#[test]
fn generators_of_units_at_one_bus_have_one_rated_voltage() {
    let mut net = station(WITH_TAP_CHANGER);
    net.trafos = filled(Trafo {
        index: vec![0, 1],
        hv_bus: vec![1, 1],
        lv_bus: vec![2, 2],
        sn_mva: vec![150.0, 150.0],
        vn_hv_kv: vec![115.0, 115.0],
        vn_lv_kv: vec![21.0, 21.0],
        vk_percent: vec![16.0, 16.0],
        vkr_percent: vec![0.5, 0.5],
        pfe_kw: vec![0.0, 0.0],
        i0_percent: vec![0.0, 0.0],
        power_station_unit: vec![true, true],
        oltc: vec![true, true],
        ..Trafo::default()
    });
    net.gens = filled(Gen {
        index: vec![0, 1],
        bus: vec![2, 2],
        p_mw: vec![100.0, 100.0],
        vm_pu: vec![1.0, 1.0],
        vn_kv: vec![U_RG, 20.0],
        sn_mva: vec![150.0, 150.0],
        xdss_pu: vec![0.14, 0.14],
        rdss_ohm: vec![0.002, 0.002],
        cos_phi: vec![0.85, 0.85],
        power_station_trafo: vec![0.0, 1.0],
        ..Gen::default()
    });
    assert!(
        refusal(&net).starts_with(
            "gen[1].vn_kv differs from that of another generator of a power station unit at the same bus"
        ),
        "{}",
        refusal(&net)
    );
}

#[test]
fn what_is_left_of_a_unit_that_is_not_complete() {
    let complete = compile_short_circuit(&station(WITH_TAP_CHANGER), &options(true)).unwrap();
    // an entry of the diagonal of the admittance matrix
    let y_of = |compiled: &perunit::compile::short_circuit::ShortCircuit, row: usize| {
        let matrix = &compiled.problem.ybus;
        matrix.values()[matrix.position(row, row).unwrap()]
    };
    let expected = hand(WITH_TAP_CHANGER, true);
    let base_hv = 110.0 * 110.0 / SN;
    let base_lv = 20.0 * 20.0 / SN;

    // The generator out of service, or naming no transformer: the
    // transformer that is marked has no factor at all, neither that of a
    // unit nor K_T. Bus 1 then sees line and transformer only.
    for change in [0, 1] {
        let mut net = station(WITH_TAP_CHANGER);
        if change == 0 {
            net.gens.in_service[0] = false;
        } else {
            net.gens.power_station_trafo[0] = f64::NAN;
        }
        let compiled = compile_short_circuit(&net, &options(true)).unwrap();
        assert_eq!(compiled.variants_of(&[0, 1, 2]), [Variant::Outside]);
        let at_bus_1 = (expected.line.inv() + expected.trafo_hv.inv()) * base_hv;
        assert!((y_of(&compiled, 1) - at_bus_1).norm() < 1e-12 * at_bus_1.norm());
    }

    // The transformer out of service: the generator keeps the factor of
    // its unit for a fault elsewhere, and its bus keeps a network of its
    // own, in which the generator has K_G,S.
    let mut net = station(WITH_TAP_CHANGER);
    net.trafos.in_service[0] = false;
    let outside = compile_short_circuit(&net, &options(true)).unwrap();
    assert_eq!(outside.variants_of(&[2]), [Variant::AtGenerator(2)]);
    let generator = (expected.generator * expected.k_s).inv() * base_lv;
    assert!((y_of(&outside, 2) - generator).norm() < 1e-12 * generator.norm());
    let inside = compile_short_circuit(
        &net,
        &ShortCircuitOptions {
            variant: Variant::AtGenerator(2),
            ..options(true)
        },
    )
    .unwrap();
    let generator = (expected.generator * expected.k_gs).inv() * base_lv;
    assert!((y_of(&inside, 2) - generator).norm() < 1e-12 * generator.norm());
    assert!(y_of(&complete, 2).norm() > y_of(&outside, 2).norm());
}

#[test]
fn a_network_without_units_is_one_network() {
    // the same station, the generator directly connected and the
    // transformer a network transformer: K_G and K_T
    let mut net = station(WITH_TAP_CHANGER);
    net.gens.power_station_trafo[0] = f64::NAN;
    net.trafos.power_station_unit[0] = false;
    let outside = compile_short_circuit(&net, &options(true)).unwrap();
    assert_eq!(outside.variants_of(&[0, 1, 2]), [Variant::Outside]);
    assert_eq!(outside.rows_of(&[0, 1, 2]), [0, 1, 2]);
    for bus in [0, 1, 2, 9] {
        let asked = compile_short_circuit(
            &net,
            &ShortCircuitOptions {
                variant: Variant::AtGenerator(bus),
                ..options(true)
            },
        )
        .unwrap();
        assert_eq!(asked.variant, Variant::Outside);
        assert_eq!(asked.problem, outside.problem);
        assert_eq!(asked.options, outside.options);
    }
    // K_T = 0.95 * 1.1 / (1 + 0.6 x_T) on the transformer,
    // K_G = 20 / 21 * 1.1 / (1 + 0.14 sin(phi)) on the generator
    let expected = hand(WITH_TAP_CHANGER, true);
    let x_t = (0.16_f64 * 0.16 - 0.005 * 0.005).sqrt();
    let k_t = 0.95 * 1.1 / (1.0 + 0.6 * x_t);
    let k_g = 20.0 / U_RG * expected.k_gs;
    let behind = (expected.trafo_hv * k_t + expected.grid) / (expected.ratio * expected.ratio);
    let z = parallel(expected.generator * k_g, behind);
    let by_hand = 1.1 * 20.0 / (3.0_f64.sqrt() * z.norm());
    let table = three_phase(&net, &options(true), &[2]);
    let found = table.column("ikss_ka").unwrap()[0];
    assert!(close(found, by_hand), "{found} {by_hand}");
}

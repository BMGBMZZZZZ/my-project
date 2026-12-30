//! The model layer of perunit: what a network *is*.
//!
//! A [`Network`] is a set of component tables with the same columns, units and
//! row labels as pandapower's, so that a row here can always be traced back to
//! `net.line.loc[42]` (see [`ElementRef`]). The fields of a network are named
//! in the plural (`net.lines`, `net.gens`); [`Table::NAME`] is the name of the
//! pandapower table.
//!
//! Contract:
//!
//! * plain data in engineering units (kV, MW, Mvar, ohm per km, percent), no
//!   per-unit values and no topology processing;
//! * no dependency on any other perunit crate, and none outside `std`;
//! * struct-of-arrays tables, one typed vector per column (ADR-0004).
//!
//! A table lists every column that perunit reads, and nothing else. All but
//! two have pandapower's names; `earthing` (ADR-0010) and `converter`
//! (ADR-0011) are perunit's own.
//!
//! ```
//! use perunit_model::{ElementRef, Kind, Network, Table};
//!
//! let mut net = Network::default();
//! net.buses.index = vec![0, 1];
//! net.buses.name = vec![Some("grid".into()), None];
//! net.buses.vn_kv = vec![110.0, 110.0];
//! net.buses.in_service = vec![true, true];
//! assert_eq!(net.buses.len(), 2);
//! assert!(net.validate().is_ok());
//! assert_eq!(ElementRef::new(Kind::Bus, 1).to_string(), "bus[1]");
//! ```

#[macro_use]
mod table;

pub use table::{Column, ColumnError, ColumnKind, ColumnSpec, Fill, Table, TableError};

use std::fmt;

/// The kinds of component a [`Network`] has a table for.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Kind {
    /// A bus (`net.bus`).
    Bus,
    /// A line (`net.line`).
    Line,
    /// A two-winding transformer (`net.trafo`).
    Trafo,
    /// A load (`net.load`).
    Load,
    /// A static generator (`net.sgen`).
    Sgen,
    /// A voltage-controlling generator (`net.gen`).
    Gen,
    /// An external grid (`net.ext_grid`).
    ExtGrid,
    /// A shunt (`net.shunt`).
    Shunt,
    /// A switch (`net.switch`).
    Switch,
    /// A three-winding transformer (`net.trafo3w`).
    Trafo3w,
    /// An impedance (`net.impedance`).
    Impedance,
    /// A ward equivalent (`net.ward`).
    Ward,
    /// An extended ward equivalent (`net.xward`).
    Xward,
    /// A storage (`net.storage`).
    Storage,
    /// A motor (`net.motor`).
    Motor,
    /// A DC line (`net.dcline`).
    Dcline,
    /// An earthing transformer at a bus or the neutral earthing of a
    /// generator (`net.earthing`): a table of perunit's own, not one of
    /// pandapower's (ADR-0010).
    Earthing,
    /// What a converter does in a fault (`net.converter`): a table of
    /// perunit's own (ADR-0011).
    Converter,
}

impl Kind {
    /// Every kind, in the order pandapower lists its tables; perunit's own
    /// tables come last.
    pub const ALL: [Kind; 18] = [
        Kind::Bus,
        Kind::Load,
        Kind::Sgen,
        Kind::Gen,
        Kind::Shunt,
        Kind::ExtGrid,
        Kind::Line,
        Kind::Trafo,
        Kind::Switch,
        Kind::Trafo3w,
        Kind::Impedance,
        Kind::Ward,
        Kind::Xward,
        Kind::Storage,
        Kind::Motor,
        Kind::Dcline,
        Kind::Earthing,
        Kind::Converter,
    ];

    /// The name of the pandapower table.
    pub const fn table_name(self) -> &'static str {
        match self {
            Kind::Bus => "bus",
            Kind::Line => "line",
            Kind::Trafo => "trafo",
            Kind::Load => "load",
            Kind::Sgen => "sgen",
            Kind::Gen => "gen",
            Kind::ExtGrid => "ext_grid",
            Kind::Shunt => "shunt",
            Kind::Switch => "switch",
            Kind::Trafo3w => "trafo3w",
            Kind::Impedance => "impedance",
            Kind::Ward => "ward",
            Kind::Xward => "xward",
            Kind::Storage => "storage",
            Kind::Motor => "motor",
            Kind::Dcline => "dcline",
            Kind::Earthing => "earthing",
            Kind::Converter => "converter",
        }
    }
}

impl fmt::Display for Kind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.table_name())
    }
}

/// One row of one table, named the way a pandapower user would name it:
/// `line[42]` is `net.line.loc[42]`.
///
/// The index is the row label of the table, not the position of the row.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct ElementRef {
    /// The table.
    pub kind: Kind,
    /// The row label in that table.
    pub index: i64,
}

impl ElementRef {
    /// The row `index` of the table of `kind`.
    pub const fn new(kind: Kind, index: i64) -> Self {
        Self { kind, index }
    }
}

impl fmt::Display for ElementRef {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}[{}]", self.kind, self.index)
    }
}

table! {
    /// Buses (`net.bus`).
    Bus, "bus", {
        /// Name, if the bus has one.
        name: Text = Fill::NoText,
        /// Nominal voltage in kV.
        vn_kv: Float = Fill::Required,
        /// Whether the bus is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Lines (`net.line`): pi sections given per kilometre.
    Line, "line", {
        /// Name, if the line has one.
        name: Text = Fill::NoText,
        /// Row label of the bus at the from end.
        from_bus: Int = Fill::Required,
        /// Row label of the bus at the to end.
        to_bus: Int = Fill::Required,
        /// Length in km.
        length_km: Float = Fill::Required,
        /// Series resistance in ohm per km.
        r_ohm_per_km: Float = Fill::Required,
        /// Series reactance in ohm per km.
        x_ohm_per_km: Float = Fill::Required,
        /// Capacitance to earth in nF per km.
        c_nf_per_km: Float = Fill::Required,
        /// Dielectric conductance in microsiemens per km.
        g_us_per_km: Float = Fill::Float(0.0),
        /// Thermal current rating in kA; NaN if unknown.
        max_i_ka: Float = Fill::Float(f64::NAN),
        /// Derating factor applied to `max_i_ka`.
        df: Float = Fill::Float(1.0),
        /// Number of parallel systems.
        parallel: Int = Fill::Int(1),
        /// Short circuit: conductor temperature at the end of the fault in
        /// degrees Celsius, for the lowest currents.
        endtemp_degree: Float = Fill::Float(f64::NAN),
        /// Zero sequence: series resistance in ohm per km; NaN if not given.
        r0_ohm_per_km: Float = Fill::Float(f64::NAN),
        /// Zero sequence: series reactance in ohm per km; NaN if not given.
        x0_ohm_per_km: Float = Fill::Float(f64::NAN),
        /// Zero sequence: capacitance to earth in nF per km; NaN if not given.
        c0_nf_per_km: Float = Fill::Float(f64::NAN),
        /// Zero sequence: dielectric conductance in microsiemens per km.
        g0_us_per_km: Float = Fill::Float(0.0),
        /// Whether the line is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Two-winding transformers (`net.trafo`).
    Trafo, "trafo", {
        /// Name, if the transformer has one.
        name: Text = Fill::NoText,
        /// Row label of the bus on the high-voltage side.
        hv_bus: Int = Fill::Required,
        /// Row label of the bus on the low-voltage side.
        lv_bus: Int = Fill::Required,
        /// Rated apparent power in MVA.
        sn_mva: Float = Fill::Required,
        /// Rated voltage of the high-voltage winding in kV.
        vn_hv_kv: Float = Fill::Required,
        /// Rated voltage of the low-voltage winding in kV.
        vn_lv_kv: Float = Fill::Required,
        /// Short-circuit voltage in percent.
        vk_percent: Float = Fill::Required,
        /// Resistive part of the short-circuit voltage in percent.
        vkr_percent: Float = Fill::Required,
        /// Iron losses in kW.
        pfe_kw: Float = Fill::Required,
        /// No-load current in percent of the rated current.
        i0_percent: Float = Fill::Required,
        /// Phase shift of the vector group in degrees.
        shift_degree: Float = Fill::Float(0.0),
        /// Side of the tap changer: `"hv"` or `"lv"`; none without one.
        tap_side: Text = Fill::NoText,
        /// Tap position at which the ratio is the rated one; NaN without a tap changer.
        tap_neutral: Float = Fill::Float(f64::NAN),
        /// Lowest tap position; NaN if not given.
        tap_min: Float = Fill::Float(f64::NAN),
        /// Highest tap position; NaN if not given.
        tap_max: Float = Fill::Float(f64::NAN),
        /// Change of the voltage magnitude per tap step in percent; NaN if not given.
        tap_step_percent: Float = Fill::Float(f64::NAN),
        /// Change of the voltage angle per tap step in degrees; NaN if not given.
        tap_step_degree: Float = Fill::Float(f64::NAN),
        /// Current tap position; NaN without a tap changer.
        tap_pos: Float = Fill::Float(f64::NAN),
        /// Kind of tap changer: `"Ratio"`, `"Symmetrical"` or `"Ideal"`; none without one.
        tap_changer_type: Text = Fill::NoText,
        /// Number of parallel transformers.
        parallel: Int = Fill::Int(1),
        /// Derating factor applied to `sn_mva`.
        df: Float = Fill::Float(1.0),
        /// Share of the short-circuit resistance on the high-voltage side of
        /// the magnetising branch.
        leakage_resistance_ratio_hv: Float = Fill::Float(0.5),
        /// Share of the short-circuit reactance on the high-voltage side of
        /// the magnetising branch.
        leakage_reactance_ratio_hv: Float = Fill::Float(0.5),
        /// Whether impedance and ratio come from a characteristic table per tap position.
        tap_dependency_table: Bool = Fill::Bool(false),
        /// Tap position of a second tap changer; NaN without one.
        tap2_pos: Float = Fill::Float(f64::NAN),
        /// Neutral position of a second tap changer; NaN without one.
        tap2_neutral: Float = Fill::Float(f64::NAN),
        /// Lowest position of a second tap changer; NaN if not given.
        tap2_min: Float = Fill::Float(f64::NAN),
        /// Highest position of a second tap changer; NaN if not given.
        tap2_max: Float = Fill::Float(f64::NAN),
        /// Side of the second tap changer: `"hv"` or `"lv"`; none without one.
        tap2_side: Text = Fill::NoText,
        /// Change of the voltage magnitude per step of the second tap changer in percent.
        tap2_step_percent: Float = Fill::Float(f64::NAN),
        /// Change of the voltage angle per step of the second tap changer in degrees.
        tap2_step_degree: Float = Fill::Float(f64::NAN),
        /// Kind of the second tap changer; none without one.
        tap2_changer_type: Text = Fill::NoText,
        /// Which characteristic of `trafo_characteristic_table` applies, if
        /// `tap_dependency_table` says one does; NaN for none.
        id_characteristic_table: Float = Fill::Float(f64::NAN),
        /// Short circuit: whether the transformer forms a power station
        /// unit with a generator.
        power_station_unit: Bool = Fill::Bool(false),
        /// Short circuit, of the transformer of a power station unit: whether
        /// it has an on-load tap changer.
        oltc: Bool = Fill::Bool(false),
        /// Short circuit, of the transformer of a power station unit without
        /// an on-load tap changer: the range of its off-load one in percent
        /// if one of the taps is in permanent use; NaN if none is.
        pt_percent: Float = Fill::Float(f64::NAN),
        /// Zero sequence: the vector group without its clock number
        /// (`"Dyn"`, `"YNd"`, `"YNyn"`, ...); a neutral named `N` or `n` is
        /// earthed. None if not given.
        vector_group: Text = Fill::NoText,
        /// Zero sequence: short-circuit voltage in percent; NaN if not given.
        vk0_percent: Float = Fill::Float(f64::NAN),
        /// Zero sequence: resistive part of the short-circuit voltage in
        /// percent; NaN if not given.
        vkr0_percent: Float = Fill::Float(f64::NAN),
        /// Zero sequence: magnetising impedance in percent of the
        /// short-circuit impedance; NaN if not given.
        mag0_percent: Float = Fill::Float(f64::NAN),
        /// Zero sequence: R/X of the magnetising impedance; NaN if not given.
        mag0_rx: Float = Fill::Float(f64::NAN),
        /// Zero sequence: share of the short-circuit impedance on the
        /// high-voltage side of the magnetising branch; NaN if not given.
        si0_hv_partial: Float = Fill::Float(f64::NAN),
        /// Zero sequence: reactance between an earthed neutral and earth in
        /// ohm; NaN for a neutral earthed directly.
        xn_ohm: Float = Fill::Float(f64::NAN),
        /// Zero sequence: resistance between an earthed neutral and earth
        /// in ohm; NaN for a neutral earthed directly.
        rn_ohm: Float = Fill::Float(f64::NAN),
        /// Whether the transformer is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Loads (`net.load`): consumption counts as positive.
    Load, "load", {
        /// Name, if the load has one.
        name: Text = Fill::NoText,
        /// Row label of the bus the load is connected to.
        bus: Int = Fill::Required,
        /// Active power in MW.
        p_mw: Float = Fill::Required,
        /// Reactive power in Mvar.
        q_mvar: Float = Fill::Required,
        /// Share of the active power that behaves as a constant impedance, in percent.
        const_z_p_percent: Float = Fill::Float(0.0),
        /// Share of the reactive power that behaves as a constant impedance, in percent.
        const_z_q_percent: Float = Fill::Float(0.0),
        /// Share of the active power that behaves as a constant current, in percent.
        const_i_p_percent: Float = Fill::Float(0.0),
        /// Share of the reactive power that behaves as a constant current, in percent.
        const_i_q_percent: Float = Fill::Float(0.0),
        /// Factor applied to both powers.
        scaling: Float = Fill::Float(1.0),
        /// Whether the load is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Static generators (`net.sgen`): feed-in counts as positive.
    Sgen, "sgen", {
        /// Name, if the generator has one.
        name: Text = Fill::NoText,
        /// Row label of the bus the generator is connected to.
        bus: Int = Fill::Required,
        /// Active power in MW.
        p_mw: Float = Fill::Required,
        /// Reactive power in Mvar.
        q_mvar: Float = Fill::Required,
        /// Lower reactive power limit in Mvar; NaN if not given.
        min_q_mvar: Float = Fill::Float(f64::NAN),
        /// Upper reactive power limit in Mvar; NaN if not given.
        max_q_mvar: Float = Fill::Float(f64::NAN),
        /// Rated apparent power in MVA; needed for short circuit.
        sn_mva: Float = Fill::Float(f64::NAN),
        /// Short circuit: the kind of machine. `"current_source"` (or none
        /// given) for a full-size converter, `"async"` for an asynchronous
        /// generator, `"async_doubly_fed"` for a doubly-fed one.
        generator_type: Text = Fill::NoText,
        /// Short circuit, full-size converter: its current into a fault as
        /// a multiple of its rated current.
        k: Float = Fill::Float(f64::NAN),
        /// Short circuit: whether the generator feeds a fault as a current
        /// source.
        current_source: Bool = Fill::Bool(true),
        /// Short circuit, asynchronous machines: R/X of the machine.
        rx: Float = Fill::Float(f64::NAN),
        /// Short circuit, asynchronous generator: locked-rotor current as a
        /// multiple of the rated current.
        lrc_pu: Float = Fill::Float(f64::NAN),
        /// Short circuit, doubly-fed generator: highest instantaneous
        /// short-circuit current in kA.
        max_ik_ka: Float = Fill::Float(f64::NAN),
        /// Short circuit, doubly-fed generator: its factor for the peak
        /// current.
        kappa: Float = Fill::Float(f64::NAN),
        /// Short circuit, full-size converter: angle of its current in
        /// degrees; NaN for the angle of the impedance it feeds into.
        current_angle_degree: Float = Fill::Float(f64::NAN),
        /// Factor applied to both powers.
        scaling: Float = Fill::Float(1.0),
        /// Whether the generator is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Voltage-controlling generators (`net.gen`).
    Gen, "gen", {
        /// Name, if the generator has one.
        name: Text = Fill::NoText,
        /// Row label of the bus the generator is connected to.
        bus: Int = Fill::Required,
        /// Active power in MW.
        p_mw: Float = Fill::Required,
        /// Voltage setpoint in per unit of the bus's nominal voltage.
        vm_pu: Float = Fill::Required,
        /// Lower reactive power limit in Mvar; NaN if not given.
        min_q_mvar: Float = Fill::Float(f64::NAN),
        /// Upper reactive power limit in Mvar; NaN if not given.
        max_q_mvar: Float = Fill::Float(f64::NAN),
        /// Short circuit: rated voltage of the generator in kV.
        vn_kv: Float = Fill::Float(f64::NAN),
        /// Short circuit: rated apparent power in MVA.
        sn_mva: Float = Fill::Float(f64::NAN),
        /// Short circuit: subtransient reactance in per unit of the
        /// generator's own base.
        xdss_pu: Float = Fill::Float(f64::NAN),
        /// Short circuit: subtransient resistance in ohm.
        rdss_ohm: Float = Fill::Float(f64::NAN),
        /// Short circuit: rated power factor.
        cos_phi: Float = Fill::Float(f64::NAN),
        /// Short circuit: range of the voltage regulation in percent.
        pg_percent: Float = Fill::Float(f64::NAN),
        /// Short circuit: row label of the transformer the generator forms
        /// a power station unit with; NaN for none.
        power_station_trafo: Float = Fill::Float(f64::NAN),
        /// Weight with which a slack generator shares the slack power of its bus.
        slack_weight: Float = Fill::Float(0.0),
        /// Factor applied to the active power.
        scaling: Float = Fill::Float(1.0),
        /// Whether the generator is a reference for the voltage angle.
        slack: Bool = Fill::Bool(false),
        /// Whether the generator is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// External grids (`net.ext_grid`): reference buses.
    ExtGrid, "ext_grid", {
        /// Name, if the external grid has one.
        name: Text = Fill::NoText,
        /// Row label of the bus the external grid is connected to.
        bus: Int = Fill::Required,
        /// Voltage setpoint in per unit of the bus's nominal voltage.
        vm_pu: Float = Fill::Required,
        /// Voltage angle in degrees.
        va_degree: Float = Fill::Float(0.0),
        /// Short circuit: highest short-circuit power of the feeder in MVA.
        s_sc_max_mva: Float = Fill::Float(f64::NAN),
        /// Short circuit: lowest short-circuit power of the feeder in MVA.
        s_sc_min_mva: Float = Fill::Float(f64::NAN),
        /// Short circuit: R/X of the feeder for the highest currents.
        rx_max: Float = Fill::Float(f64::NAN),
        /// Short circuit: R/X of the feeder for the lowest currents.
        rx_min: Float = Fill::Float(f64::NAN),
        /// Zero sequence: X0/X1 of the feeder for the highest currents; NaN
        /// if not given.
        x0x_max: Float = Fill::Float(f64::NAN),
        /// Zero sequence: R0/X0 of the feeder for the highest currents; NaN
        /// if not given.
        r0x0_max: Float = Fill::Float(f64::NAN),
        /// Zero sequence: X0/X1 of the feeder for the lowest currents; NaN
        /// if not given.
        x0x_min: Float = Fill::Float(f64::NAN),
        /// Zero sequence: R0/X0 of the feeder for the lowest currents; NaN
        /// if not given.
        r0x0_min: Float = Fill::Float(f64::NAN),
        /// Weight with which the external grid shares the slack power of its bus.
        slack_weight: Float = Fill::Float(1.0),
        /// Whether the external grid is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Shunts (`net.shunt`): consumption counts as positive.
    Shunt, "shunt", {
        /// Name, if the shunt has one.
        name: Text = Fill::NoText,
        /// Row label of the bus the shunt is connected to.
        bus: Int = Fill::Required,
        /// Active power per step at `vn_kv`, in MW.
        p_mw: Float = Fill::Float(0.0),
        /// Reactive power per step at `vn_kv`, in Mvar; positive for an inductor.
        q_mvar: Float = Fill::Required,
        /// Voltage the powers refer to, in kV; NaN for the nominal voltage of the bus.
        vn_kv: Float = Fill::Float(f64::NAN),
        /// Number of steps switched in; pandapower allows fractions.
        step: Float = Fill::Float(1.0),
        /// Whether the powers per step come from a characteristic table.
        step_dependency_table: Bool = Fill::Bool(false),
        /// Which characteristic of `shunt_characteristic_table` applies, if
        /// `step_dependency_table` says one does; NaN for none.
        id_characteristic_table: Float = Fill::Float(f64::NAN),
        /// Whether the shunt is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Switches (`net.switch`): between two buses, or between a bus and one
    /// end of a line or a transformer.
    Switch, "switch", {
        /// Name, if the switch has one.
        name: Text = Fill::NoText,
        /// Row label of the bus the switch is at.
        bus: Int = Fill::Required,
        /// Row label of what is behind the switch: a bus, a line or a
        /// transformer, as `et` says.
        element: Int = Fill::Required,
        /// What `element` refers to: `"b"` a bus, `"l"` a line, `"t"` a
        /// two-winding transformer, `"t3"` a three-winding transformer.
        et: Text = Fill::NoText,
        /// Whether the switch is closed.
        closed: Bool = Fill::Bool(true),
        /// Resistance of the closed switch in ohm; 0 for an ideal switch.
        z_ohm: Float = Fill::Float(0.0),
        /// Rated current in kA; NaN if not given.
        in_ka: Float = Fill::Float(f64::NAN),
    }
}

table! {
    /// Three-winding transformers (`net.trafo3w`).
    Trafo3w, "trafo3w", {
        /// Name, if the transformer has one.
        name: Text = Fill::NoText,
        /// Row label of the bus on the high-voltage side.
        hv_bus: Int = Fill::Required,
        /// Row label of the bus on the medium-voltage side.
        mv_bus: Int = Fill::Required,
        /// Row label of the bus on the low-voltage side.
        lv_bus: Int = Fill::Required,
        /// Rated apparent power of the high-voltage winding in MVA.
        sn_hv_mva: Float = Fill::Required,
        /// Rated apparent power of the medium-voltage winding in MVA.
        sn_mv_mva: Float = Fill::Required,
        /// Rated apparent power of the low-voltage winding in MVA.
        sn_lv_mva: Float = Fill::Required,
        /// Rated voltage of the high-voltage winding in kV.
        vn_hv_kv: Float = Fill::Required,
        /// Rated voltage of the medium-voltage winding in kV.
        vn_mv_kv: Float = Fill::Required,
        /// Rated voltage of the low-voltage winding in kV.
        vn_lv_kv: Float = Fill::Required,
        /// Short-circuit voltage between high and medium voltage in percent.
        vk_hv_percent: Float = Fill::Required,
        /// Short-circuit voltage between medium and low voltage in percent.
        vk_mv_percent: Float = Fill::Required,
        /// Short-circuit voltage between high and low voltage in percent.
        vk_lv_percent: Float = Fill::Required,
        /// Resistive part of `vk_hv_percent`.
        vkr_hv_percent: Float = Fill::Required,
        /// Resistive part of `vk_mv_percent`.
        vkr_mv_percent: Float = Fill::Required,
        /// Resistive part of `vk_lv_percent`.
        vkr_lv_percent: Float = Fill::Required,
        /// Iron losses in kW.
        pfe_kw: Float = Fill::Required,
        /// No-load current in percent of the rated current.
        i0_percent: Float = Fill::Required,
        /// Phase shift of the medium-voltage side in degrees.
        shift_mv_degree: Float = Fill::Float(0.0),
        /// Phase shift of the low-voltage side in degrees.
        shift_lv_degree: Float = Fill::Float(0.0),
        /// Vector group, high voltage first and with or without clock
        /// numbers, such as `"YNynd"`; an `n` for a neutral that is
        /// earthed. Read for unbalanced faults only.
        vector_group: Text = Fill::NoText,
        /// Zero sequence: short-circuit voltage between high and medium
        /// voltage in percent, of the smaller rated power of the two.
        vk0_hv_percent: Float = Fill::Float(f64::NAN),
        /// Zero sequence: short-circuit voltage between medium and low
        /// voltage in percent.
        vk0_mv_percent: Float = Fill::Float(f64::NAN),
        /// Zero sequence: short-circuit voltage between high and low voltage
        /// in percent.
        vk0_lv_percent: Float = Fill::Float(f64::NAN),
        /// Zero sequence: resistive part of `vk0_hv_percent`.
        vkr0_hv_percent: Float = Fill::Float(f64::NAN),
        /// Zero sequence: resistive part of `vk0_mv_percent`.
        vkr0_mv_percent: Float = Fill::Float(f64::NAN),
        /// Zero sequence: resistive part of `vk0_lv_percent`.
        vkr0_lv_percent: Float = Fill::Float(f64::NAN),
        /// Side of the tap changer: `"hv"`, `"mv"` or `"lv"`; none without one.
        tap_side: Text = Fill::NoText,
        /// Tap position at which the ratio is the rated one; NaN without a tap changer.
        tap_neutral: Float = Fill::Float(f64::NAN),
        /// Lowest tap position; NaN if not given.
        tap_min: Float = Fill::Float(f64::NAN),
        /// Highest tap position; NaN if not given.
        tap_max: Float = Fill::Float(f64::NAN),
        /// Change of the voltage magnitude per tap step in percent; NaN if not given.
        tap_step_percent: Float = Fill::Float(f64::NAN),
        /// Change of the voltage angle per tap step in degrees; NaN if not given.
        tap_step_degree: Float = Fill::Float(f64::NAN),
        /// Current tap position; NaN without a tap changer.
        tap_pos: Float = Fill::Float(f64::NAN),
        /// Whether the tap changer sits at the star point instead of the terminal.
        tap_at_star_point: Bool = Fill::Bool(false),
        /// Kind of tap changer: `"Ratio"`, `"Symmetrical"` or `"Ideal"`; none without one.
        tap_changer_type: Text = Fill::NoText,
        /// Whether impedances and ratio come from a characteristic table per tap position.
        tap_dependency_table: Bool = Fill::Bool(false),
        /// The winding that carries the magnetising branch; the high-voltage one if not given.
        loss_side: Text = Fill::NoText,
        /// Which characteristic of `trafo_characteristic_table` applies, if
        /// `tap_dependency_table` says one does; NaN for none.
        id_characteristic_table: Float = Fill::Float(f64::NAN),
        /// Whether the transformer is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Impedances (`net.impedance`): a branch given in per unit of its own
    /// rated power, which may differ in the two directions.
    Impedance, "impedance", {
        /// Name, if the impedance has one.
        name: Text = Fill::NoText,
        /// Row label of the bus at the from-side.
        from_bus: Int = Fill::Required,
        /// Row label of the bus at the to-side.
        to_bus: Int = Fill::Required,
        /// Resistance from the from-side to the to-side, per unit of `sn_mva`.
        rft_pu: Float = Fill::Required,
        /// Reactance from the from-side to the to-side, per unit of `sn_mva`.
        xft_pu: Float = Fill::Required,
        /// Resistance from the to-side to the from-side, per unit of `sn_mva`.
        rtf_pu: Float = Fill::Required,
        /// Reactance from the to-side to the from-side, per unit of `sn_mva`.
        xtf_pu: Float = Fill::Required,
        /// Conductance to earth at the from-side, per unit of `sn_mva`.
        gf_pu: Float = Fill::Float(0.0),
        /// Susceptance to earth at the from-side, per unit of `sn_mva`.
        bf_pu: Float = Fill::Float(0.0),
        /// Conductance to earth at the to-side, per unit of `sn_mva`.
        gt_pu: Float = Fill::Float(0.0),
        /// Susceptance to earth at the to-side, per unit of `sn_mva`.
        bt_pu: Float = Fill::Float(0.0),
        /// Zero sequence: resistance from the from-side to the to-side, per
        /// unit of `sn_mva`.
        rft0_pu: Float = Fill::Float(f64::NAN),
        /// Zero sequence: reactance from the from-side to the to-side.
        xft0_pu: Float = Fill::Float(f64::NAN),
        /// Zero sequence: resistance from the to-side to the from-side.
        rtf0_pu: Float = Fill::Float(f64::NAN),
        /// Zero sequence: reactance from the to-side to the from-side.
        xtf0_pu: Float = Fill::Float(f64::NAN),
        /// Zero sequence: conductance to earth at the from-side; NaN for none.
        gf0_pu: Float = Fill::Float(f64::NAN),
        /// Zero sequence: susceptance to earth at the from-side; NaN for none.
        bf0_pu: Float = Fill::Float(f64::NAN),
        /// Zero sequence: conductance to earth at the to-side; NaN for none.
        gt0_pu: Float = Fill::Float(f64::NAN),
        /// Zero sequence: susceptance to earth at the to-side; NaN for none.
        bt0_pu: Float = Fill::Float(f64::NAN),
        /// Rated apparent power the per-unit values refer to, in MVA.
        sn_mva: Float = Fill::Required,
        /// Whether the impedance is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Ward equivalents (`net.ward`): a constant power and a constant
    /// impedance at one bus.
    Ward, "ward", {
        /// Name, if the ward has one.
        name: Text = Fill::NoText,
        /// Row label of the bus.
        bus: Int = Fill::Required,
        /// Constant active power in MW; consumption counts as positive.
        ps_mw: Float = Fill::Required,
        /// Constant reactive power in Mvar.
        qs_mvar: Float = Fill::Required,
        /// Active power of the constant impedance at 1 p.u., in MW.
        pz_mw: Float = Fill::Required,
        /// Reactive power of the constant impedance at 1 p.u., in Mvar.
        qz_mvar: Float = Fill::Required,
        /// Whether the ward is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Extended ward equivalents (`net.xward`): a ward and a voltage source
    /// behind an impedance.
    Xward, "xward", {
        /// Name, if the extended ward has one.
        name: Text = Fill::NoText,
        /// Row label of the bus.
        bus: Int = Fill::Required,
        /// Constant active power in MW; consumption counts as positive.
        ps_mw: Float = Fill::Required,
        /// Constant reactive power in Mvar.
        qs_mvar: Float = Fill::Required,
        /// Active power of the constant impedance at 1 p.u., in MW.
        pz_mw: Float = Fill::Required,
        /// Reactive power of the constant impedance at 1 p.u., in Mvar.
        qz_mvar: Float = Fill::Required,
        /// Resistance between the bus and the voltage source in ohm.
        r_ohm: Float = Fill::Required,
        /// Reactance between the bus and the voltage source in ohm.
        x_ohm: Float = Fill::Required,
        /// Voltage of the source in per unit.
        vm_pu: Float = Fill::Required,
        /// Whether the extended ward is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Storages (`net.storage`): charging counts as positive, like a load.
    Storage, "storage", {
        /// Name, if the storage has one.
        name: Text = Fill::NoText,
        /// Row label of the bus.
        bus: Int = Fill::Required,
        /// Active power in MW; positive while charging.
        p_mw: Float = Fill::Required,
        /// Reactive power in Mvar.
        q_mvar: Float = Fill::Float(0.0),
        /// Factor applied to both powers.
        scaling: Float = Fill::Float(1.0),
        /// Short circuit: rated apparent power in MVA.
        sn_mva: Float = Fill::Float(f64::NAN),
        /// Whether the storage is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// Motors (`net.motor`): in a power flow, a load given by its mechanical
    /// power, efficiency and power factor.
    Motor, "motor", {
        /// Name, if the motor has one.
        name: Text = Fill::NoText,
        /// Row label of the bus.
        bus: Int = Fill::Required,
        /// Rated mechanical power in MW.
        pn_mech_mw: Float = Fill::Required,
        /// Power factor at the operating point.
        cos_phi: Float = Fill::Required,
        /// Efficiency at the operating point in percent.
        efficiency_percent: Float = Fill::Float(100.0),
        /// Loading in percent of the rated mechanical power.
        loading_percent: Float = Fill::Float(100.0),
        /// Short circuit: rated voltage in kV.
        vn_kv: Float = Fill::Float(f64::NAN),
        /// Short circuit: locked-rotor current as a multiple of the rated
        /// current.
        lrc_pu: Float = Fill::Float(f64::NAN),
        /// Short circuit: rated efficiency in percent.
        efficiency_n_percent: Float = Fill::Float(f64::NAN),
        /// Short circuit: rated power factor.
        cos_phi_n: Float = Fill::Float(f64::NAN),
        /// Short circuit: R/X of the motor.
        rx: Float = Fill::Float(f64::NAN),
        /// Breaking current: the number of its pairs of poles; NaN for one,
        /// with which its current decays the slowest. pandapower has no such
        /// column.
        pole_pairs: Float = Fill::Float(f64::NAN),
        /// Factor applied to the power.
        scaling: Float = Fill::Float(1.0),
        /// Whether the motor is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// DC lines (`net.dcline`): a transfer of active power between two
    /// buses, each of which holds its voltage.
    Dcline, "dcline", {
        /// Name, if the DC line has one.
        name: Text = Fill::NoText,
        /// Row label of the bus the power is taken from.
        from_bus: Int = Fill::Required,
        /// Row label of the bus the power is fed into.
        to_bus: Int = Fill::Required,
        /// Active power taken at the from-side in MW; negative for the other direction.
        p_mw: Float = Fill::Required,
        /// Losses in percent of the transferred power.
        loss_percent: Float = Fill::Required,
        /// Losses in MW that do not depend on the power.
        loss_mw: Float = Fill::Required,
        /// Voltage setpoint at the from-side in per unit.
        vm_from_pu: Float = Fill::Required,
        /// Voltage setpoint at the to-side in per unit.
        vm_to_pu: Float = Fill::Required,
        /// Lower reactive power limit at the from-side in Mvar; NaN if not given.
        min_q_from_mvar: Float = Fill::Float(f64::NAN),
        /// Upper reactive power limit at the from-side in Mvar; NaN if not given.
        max_q_from_mvar: Float = Fill::Float(f64::NAN),
        /// Lower reactive power limit at the to-side in Mvar; NaN if not given.
        min_q_to_mvar: Float = Fill::Float(f64::NAN),
        /// Upper reactive power limit at the to-side in Mvar; NaN if not given.
        max_q_to_mvar: Float = Fill::Float(f64::NAN),
        /// Whether the DC line is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// What transformers with `tap_dependency_table` are at each tap
    /// position (`net.trafo_characteristic_table`): one row per
    /// characteristic and step.
    TrafoCharacteristic, "trafo_characteristic_table", {
        /// The characteristic the row belongs to.
        id_characteristic: Float = Fill::Required,
        /// The tap position the row describes.
        step: Float = Fill::Required,
        /// The factor on the rated voltage of the tapped winding. A row
        /// that is used has to have one.
        voltage_ratio: Float = Fill::Float(f64::NAN),
        /// The angle the tap changer adds, in degrees. A row that is used
        /// has to have one.
        angle_deg: Float = Fill::Float(f64::NAN),
        /// Short-circuit voltage of a two-winding transformer in percent.
        vk_percent: Float = Fill::Float(f64::NAN),
        /// Its resistive part.
        vkr_percent: Float = Fill::Float(f64::NAN),
        /// Short-circuit voltage between high and medium voltage in percent.
        vk_hv_percent: Float = Fill::Float(f64::NAN),
        /// Its resistive part.
        vkr_hv_percent: Float = Fill::Float(f64::NAN),
        /// Short-circuit voltage between medium and low voltage in percent.
        vk_mv_percent: Float = Fill::Float(f64::NAN),
        /// Its resistive part.
        vkr_mv_percent: Float = Fill::Float(f64::NAN),
        /// Short-circuit voltage between high and low voltage in percent.
        vk_lv_percent: Float = Fill::Float(f64::NAN),
        /// Its resistive part.
        vkr_lv_percent: Float = Fill::Float(f64::NAN),
    }
}

table! {
    /// What shunts with `step_dependency_table` take at each step
    /// (`net.shunt_characteristic_table`): one row per characteristic and
    /// step.
    ShuntCharacteristic, "shunt_characteristic_table", {
        /// The characteristic the row belongs to.
        id_characteristic: Float = Fill::Required,
        /// The step the row describes.
        step: Float = Fill::Required,
        /// Reactive power at that step and at `vn_kv`, in Mvar. A row that
        /// is used has to have one.
        q_mvar: Float = Fill::Float(f64::NAN),
        /// Active power at that step and at `vn_kv`, in MW.
        p_mw: Float = Fill::Float(0.0),
    }
}

table! {
    /// Connections to earth that pandapower has no table or no column for
    /// (`net.earthing`, ADR-0010): an earthing transformer at a bus, the
    /// earthing of a generator's neutral, or that of a neutral of a
    /// three-winding transformer. A row is a path for zero-sequence current,
    /// `Z0 + 3 ZN` per phase, and nothing else: it takes no part in a power
    /// flow or in a three-phase fault.
    ///
    /// The neutral of a two-winding transformer is not earthed here but by
    /// its `vector_group`, `xn_ohm` and `rn_ohm`, as in pandapower. A
    /// generator without a row has an isolated neutral. A neutral of a
    /// three-winding transformer without a row is what the vector group
    /// says: earthed directly where it has an `n`.
    Earthing, "earthing", {
        /// Name, if it has one.
        name: Text = Fill::NoText,
        /// What `element` refers to: `"bus"` for an earthing transformer
        /// connected to that bus, `"gen"` for the neutral of that
        /// generator, `"trafo3w"` for a neutral of that three-winding
        /// transformer.
        element_type: Text = Fill::NoText,
        /// Row label of the bus, the generator or the transformer.
        element: Int = Fill::Required,
        /// Which neutral of a three-winding transformer: `"hv"`, `"mv"` or
        /// `"lv"`; no text for anything else.
        side: Text = Fill::NoText,
        /// Nominal voltage in kV of the bus it is at, to notice that
        /// `element` names another bus after a renumbering; NaN if that is
        /// not to be checked.
        vn_kv: Float = Fill::Float(f64::NAN),
        /// Zero-sequence resistance per phase in ohm, of the earthing
        /// transformer or of the generator itself; zero for a neutral of a
        /// three-winding transformer, whose own is in its table.
        r0_ohm: Float = Fill::Float(0.0),
        /// Zero-sequence reactance per phase in ohm, likewise. It has to be
        /// given for a bus and for a generator: NaN is an error there.
        x0_ohm: Float = Fill::Float(f64::NAN),
        /// Resistance between the neutral and earth in ohm.
        rn_ohm: Float = Fill::Float(0.0),
        /// Reactance between the neutral and earth in ohm.
        xn_ohm: Float = Fill::Float(0.0),
        /// Whether its disconnector is closed: the switching state, which
        /// an interlock may change with the mode of operation. An open one
        /// isolates the neutral.
        closed: Bool = Fill::Bool(true),
        /// Whether it is in service.
        in_service: Bool = Fill::Bool(true),
    }
}

table! {
    /// What converters do in a fault that is calculated from an operating
    /// point (`net.converter`, ADR-0011): one row for every static
    /// generator, storage, generator or external grid that is one. The
    /// power flow does not read it: there the element is what its own table
    /// says.
    ///
    /// Per-unit values are on the rated power of the converter and the
    /// nominal voltage of its bus.
    Converter, "converter", {
        /// Name, if it has one.
        name: Text = Fill::NoText,
        /// The table `element` is in: `"sgen"`, `"storage"`, `"gen"` or
        /// `"ext_grid"`.
        element_type: Text = Fill::NoText,
        /// Row label of the element.
        element: Int = Fill::Required,
        /// `"grid_forming"`: it holds the voltage it had before the fault
        /// behind an impedance, up to the limit of its current.
        /// `"grid_following"`: it feeds in a current that follows the
        /// voltage at its bus.
        control: Text = Fill::NoText,
        /// Rated apparent power in MVA; NaN for that of the element.
        sn_mva: Float = Fill::Float(f64::NAN),
        /// The largest current of a line during a fault as a multiple of
        /// the rated current.
        k: Float = Fill::Float(f64::NAN),
        /// Grid-forming: resistance behind which it holds its voltage, per
        /// unit.
        r1_pu: Float = Fill::Float(0.0),
        /// Grid-forming: reactance behind which it holds its voltage, per
        /// unit, that of the control and of the filter together.
        x1_pu: Float = Fill::Float(f64::NAN),
        /// Reactance it shows to the negative sequence, per unit; NaN for a
        /// control that lets no negative-sequence current flow.
        x2_pu: Float = Fill::Float(f64::NAN),
        /// Grid-following: reactive current it adds per unit of voltage
        /// below `vm_support_pu`, per unit of its rated current.
        k_factor: Float = Fill::Float(f64::NAN),
        /// Grid-following: the voltage below which it adds reactive
        /// current, per unit; NaN for the voltage before the fault.
        vm_support_pu: Float = Fill::Float(0.9),
        /// Grid-following: the voltage that the angle of its current refers
        /// to: `"prefault"` for that before the fault, or `"terminal"` for
        /// that during the fault; `"prefault"` where nothing is given.
        angle_reference: Text = Fill::NoText,
        /// The positive-sequence voltage at its bus below which it feeds in
        /// nothing any more, per unit; zero for never.
        vm_block_pu: Float = Fill::Float(0.0),
        /// Whether the row counts.
        in_service: Bool = Fill::Bool(true),
    }
}

/// A network: its component tables and the two numbers that belong to it as
/// a whole.
#[derive(Debug, Clone, PartialEq)]
pub struct Network {
    /// Name of the network, if it has one.
    pub name: Option<String>,
    /// Nominal frequency in Hz.
    pub f_hz: f64,
    /// Reference apparent power for per-unit values, in MVA.
    pub sn_mva: f64,
    /// Buses.
    pub buses: Bus,
    /// Lines.
    pub lines: Line,
    /// Two-winding transformers.
    pub trafos: Trafo,
    /// Loads.
    pub loads: Load,
    /// Static generators.
    pub sgens: Sgen,
    /// Voltage-controlling generators.
    pub gens: Gen,
    /// External grids.
    pub ext_grids: ExtGrid,
    /// Shunts.
    pub shunts: Shunt,
    /// Switches.
    pub switches: Switch,
    /// Three-winding transformers.
    pub trafo3ws: Trafo3w,
    /// Impedances.
    pub impedances: Impedance,
    /// Ward equivalents.
    pub wards: Ward,
    /// Extended ward equivalents.
    pub xwards: Xward,
    /// Storages.
    pub storages: Storage,
    /// Motors.
    pub motors: Motor,
    /// DC lines.
    pub dclines: Dcline,
    /// Earthing transformers and earthed neutrals of generators.
    pub earthings: Earthing,
    /// What converters do in a fault.
    pub converters: Converter,
    /// Characteristics of transformers by tap position.
    pub trafo_characteristics: TrafoCharacteristic,
    /// Characteristics of shunts by step.
    pub shunt_characteristics: ShuntCharacteristic,
}

impl Default for Network {
    /// An empty network with pandapower's defaults: 50 Hz, 1 MVA.
    fn default() -> Self {
        Self {
            name: None,
            f_hz: 50.0,
            sn_mva: 1.0,
            buses: Bus::default(),
            lines: Line::default(),
            trafos: Trafo::default(),
            loads: Load::default(),
            sgens: Sgen::default(),
            gens: Gen::default(),
            ext_grids: ExtGrid::default(),
            shunts: Shunt::default(),
            switches: Switch::default(),
            trafo3ws: Trafo3w::default(),
            impedances: Impedance::default(),
            wards: Ward::default(),
            xwards: Xward::default(),
            storages: Storage::default(),
            motors: Motor::default(),
            dclines: Dcline::default(),
            earthings: Earthing::default(),
            converters: Converter::default(),
            trafo_characteristics: TrafoCharacteristic::default(),
            shunt_characteristics: ShuntCharacteristic::default(),
        }
    }
}

impl Network {
    /// Checks that every table is well formed: columns as long as the index,
    /// row labels unique. Whether the rows make sense together (a line whose
    /// bus does not exist) is for the compile layer to say.
    pub fn validate(&self) -> Result<(), TableError> {
        self.buses.validate()?;
        self.lines.validate()?;
        self.trafos.validate()?;
        self.loads.validate()?;
        self.sgens.validate()?;
        self.gens.validate()?;
        self.ext_grids.validate()?;
        self.shunts.validate()?;
        self.switches.validate()?;
        self.trafo3ws.validate()?;
        self.impedances.validate()?;
        self.wards.validate()?;
        self.xwards.validate()?;
        self.storages.validate()?;
        self.motors.validate()?;
        self.dclines.validate()?;
        self.earthings.validate()?;
        self.converters.validate()
    }

    /// Number of rows of the table of `kind`.
    pub fn len(&self, kind: Kind) -> usize {
        match kind {
            Kind::Bus => self.buses.len(),
            Kind::Line => self.lines.len(),
            Kind::Trafo => self.trafos.len(),
            Kind::Load => self.loads.len(),
            Kind::Sgen => self.sgens.len(),
            Kind::Gen => self.gens.len(),
            Kind::ExtGrid => self.ext_grids.len(),
            Kind::Shunt => self.shunts.len(),
            Kind::Switch => self.switches.len(),
            Kind::Trafo3w => self.trafo3ws.len(),
            Kind::Impedance => self.impedances.len(),
            Kind::Ward => self.wards.len(),
            Kind::Xward => self.xwards.len(),
            Kind::Storage => self.storages.len(),
            Kind::Motor => self.motors.len(),
            Kind::Dcline => self.dclines.len(),
            Kind::Earthing => self.earthings.len(),
            Kind::Converter => self.converters.len(),
        }
    }

    /// Whether the network has no rows at all.
    pub fn is_empty(&self) -> bool {
        Kind::ALL.iter().all(|&kind| self.len(kind) == 0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn two_buses() -> Bus {
        Bus {
            index: vec![0, 7],
            name: vec![None, Some("b".into())],
            vn_kv: vec![20.0, 0.4],
            in_service: vec![true, false],
        }
    }

    #[test]
    fn a_table_knows_its_name_and_columns() {
        assert_eq!(Bus::NAME, "bus");
        let names: Vec<_> = Line::COLUMNS.iter().map(|c| c.name).collect();
        assert_eq!(&names[1..4], ["from_bus", "to_bus", "length_km"]);
        assert_eq!(Line::COLUMNS[1].kind, ColumnKind::Int);
        assert_eq!(Line::COLUMNS[1].fill, Fill::Required);
        assert_eq!(
            Line::COLUMNS
                .iter()
                .find(|c| c.name == "parallel")
                .unwrap()
                .fill,
            Fill::Int(1)
        );
    }

    #[test]
    fn every_kind_has_the_table_of_its_name() {
        let names = [
            Bus::NAME,
            Load::NAME,
            Sgen::NAME,
            Gen::NAME,
            Shunt::NAME,
            ExtGrid::NAME,
            Line::NAME,
            Trafo::NAME,
            Switch::NAME,
            Trafo3w::NAME,
            Impedance::NAME,
            Ward::NAME,
            Xward::NAME,
            Storage::NAME,
            Motor::NAME,
            Dcline::NAME,
            Earthing::NAME,
            Converter::NAME,
        ];
        let kinds: Vec<_> = Kind::ALL.iter().map(|k| k.table_name()).collect();
        assert_eq!(kinds, names);
    }

    #[test]
    fn columns_go_in_and_come_out_by_name() {
        let mut bus = Bus::default();
        bus.set_index(vec![3, 4]);
        bus.set_column("vn_kv", Column::Float(vec![110.0, 20.0]))
            .unwrap();
        assert_eq!(bus.vn_kv, [110.0, 20.0]);
        assert_eq!(bus.column("vn_kv"), Some(Column::Float(vec![110.0, 20.0])));
        assert_eq!(bus.column("no_such_column"), None);
    }

    #[test]
    fn a_column_of_the_wrong_kind_or_name_is_refused() {
        let mut bus = Bus::default();
        let wrong_kind = bus.set_column("vn_kv", Column::Int(vec![1])).unwrap_err();
        assert_eq!(
            wrong_kind,
            ColumnError::WrongKind {
                table: "bus",
                column: "vn_kv".into(),
                expected: ColumnKind::Float
            }
        );
        let unknown = bus
            .set_column("vn_mv", Column::Float(vec![1.0]))
            .unwrap_err();
        assert_eq!(
            unknown,
            ColumnError::Unknown {
                table: "bus",
                column: "vn_mv".into()
            }
        );
        assert_eq!(unknown.to_string(), "table bus has no column vn_mv");
    }

    #[test]
    fn a_well_formed_table_validates() {
        assert_eq!(two_buses().validate(), Ok(()));
        assert_eq!(Bus::default().validate(), Ok(()));
    }

    #[test]
    fn a_column_of_another_length_is_named() {
        let mut bus = two_buses();
        bus.vn_kv.pop();
        assert_eq!(
            bus.validate(),
            Err(TableError::Length {
                table: "bus",
                column: "vn_kv",
                rows: 2,
                found: 1
            })
        );
    }

    #[test]
    fn a_repeated_row_label_is_named() {
        let mut bus = two_buses();
        bus.index = vec![7, 7];
        let error = bus.validate().unwrap_err();
        assert_eq!(
            error,
            TableError::DuplicateIndex {
                table: "bus",
                index: 7
            }
        );
        assert_eq!(
            error.to_string(),
            "table bus has the row label 7 more than once"
        );
    }

    #[test]
    fn a_network_validates_all_its_tables() {
        let mut net = Network::default();
        assert!(net.is_empty());
        net.buses = two_buses();
        net.loads.index = vec![0];
        assert_eq!(net.len(Kind::Bus), 2);
        assert!(!net.is_empty());
        assert_eq!(
            net.validate(),
            Err(TableError::Length {
                table: "load",
                column: "name",
                rows: 1,
                found: 0
            })
        );
    }

    #[test]
    fn an_element_reads_like_pandapower() {
        assert_eq!(ElementRef::new(Kind::ExtGrid, 0).to_string(), "ext_grid[0]");
        assert_eq!(ElementRef::new(Kind::Line, 42).to_string(), "line[42]");
    }
}

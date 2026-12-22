//! The connections to earth of `net.earthing` (ADR-0010): which of them are
//! in effect, at which bus, and with what impedance.
//!
//! A row is a path for zero-sequence current and nothing else. Neither
//! [`compile`](crate::compile) nor
//! [`compile_short_circuit`](crate::short_circuit::compile_short_circuit)
//! reads the table: a power flow and a three-phase fault are the same with
//! it and without it.
//!
//! The rules for an earthing transformer at a bus and for the neutral of a
//! generator ([`earth_paths`]):
//!
//! * a row is in effect if it is in service, its disconnector is closed,
//!   and what it is connected to is in service;
//! * it carries `Z0 + 3 ZN` per phase: its own zero-sequence impedance and
//!   three times what lies between its neutral and earth;
//! * that impedance must not be zero: a bus bolted to earth is a fault, not
//!   a way of earthing;
//! * a generator has at most one row in effect, and none means that its
//!   neutral is isolated; a bus may have several earthing transformers,
//!   which is for whoever judges the state of the network to object to.
//!
//! The rules for the neutral of a winding of a three-winding transformer
//! (ADR-0010, amendment 1; [`winding_neutrals`]):
//!
//! * the row is no path of its own: it says what lies between the neutral
//!   of the winding `side` and earth, `ZN`, which the zero-sequence branch
//!   of that winding then has three times in series, or, with its
//!   disconnector open, that the neutral is isolated;
//! * a row out of service is as if it were not there, and a winding without
//!   a row is earthed as the vector group says;
//! * the transformer's own impedance is in its `vk0_.._percent` columns, so
//!   `r0_ohm` and `x0_ohm` have to be zero or empty;
//! * a winding has at most one row in service. That the winding is an
//!   earthed star is checked where the vector group is read.

use std::collections::HashMap;

use perunit_model::{ElementRef, Kind, Network};
use perunit_numeric::Complex64;

use crate::CompileError;

/// A connection to earth that is in effect.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EarthPath {
    /// The row of `net.earthing`.
    pub element: ElementRef,
    /// The generator whose neutral it earths, if it is one.
    pub generator: Option<ElementRef>,
    /// Row label of the bus the zero-sequence current leaves the network at.
    pub bus: i64,
    /// Its own zero-sequence impedance `Z0` per phase in ohm.
    pub z0_ohm: Complex64,
    /// What lies between its neutral and earth, `ZN`, in ohm.
    pub zn_ohm: Complex64,
}

impl EarthPath {
    /// `Z0 + 3 ZN` in ohm, at the nominal voltage of its bus.
    pub fn z_ohm(&self) -> Complex64 {
        self.z0_ohm + self.zn_ohm * 3.0
    }
}

/// What a row of `net.earthing` says about the neutral of a winding of a
/// three-winding transformer.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct WindingNeutral {
    /// The row of `net.earthing`.
    pub element: ElementRef,
    /// The three-winding transformer.
    pub trafo3w: ElementRef,
    /// The winding: 0 for high, 1 for medium, 2 for low voltage.
    pub winding: usize,
    /// What lies between the neutral and earth, `ZN`, in ohm at the voltage
    /// of the winding; `None` if the disconnector is open, which leaves the
    /// neutral isolated.
    pub zn_ohm: Option<Complex64>,
}

/// The names of the windings in the column `side`.
pub(crate) const SIDES: [&str; 3] = ["hv", "mv", "lv"];

/// The rows of `net.earthing` in service that describe the neutral of a
/// winding of a three-winding transformer, in the order of the table. The
/// transformer may be out of service; whether the winding is an earthed
/// star is for whoever reads the vector group to check.
///
/// # Errors
///
/// A transformer that does not exist or a `side` that is none of `"hv"`,
/// `"mv"`, `"lv"`, whether the row is in service or not; for a row in
/// service, `r0_ohm` or `x0_ohm` that is not zero, a winding another row in
/// service describes already, and, with the disconnector closed, an
/// impedance that is not finite or a negative resistance.
pub fn winding_neutrals(net: &Network) -> Result<Vec<WindingNeutral>, CompileError> {
    let t = &net.earthings;
    let trafo3ws: std::collections::HashSet<i64> = net.trafo3ws.index.iter().copied().collect();
    let mut described: HashMap<(i64, usize), ElementRef> = HashMap::new();
    let mut neutrals = Vec::new();
    for i in 0..t.index.len() {
        if t.element_type[i].as_deref() != Some("trafo3w") {
            continue;
        }
        let element = ElementRef::new(Kind::Earthing, t.index[i]);
        if !trafo3ws.contains(&t.element[i]) {
            return Err(CompileError::BadValue {
                element,
                column: "element",
                problem: "names a three-winding transformer that does not exist",
            });
        }
        let side = t.side[i].as_deref().unwrap_or("");
        let Some(winding) = SIDES.iter().position(|name| *name == side) else {
            return Err(CompileError::BadValue {
                element,
                column: "side",
                problem: "has to be \"hv\", \"mv\" or \"lv\" for a three-winding transformer",
            });
        };
        if !t.in_service[i] {
            continue;
        }
        for (column, value) in [("r0_ohm", t.r0_ohm[i]), ("x0_ohm", t.x0_ohm[i])] {
            if !(value == 0.0 || value.is_nan()) {
                return Err(CompileError::BadValue {
                    element,
                    column,
                    problem: "has to be zero or empty for a winding of a three-winding transformer, whose own impedance is in its vk0 columns",
                });
            }
        }
        if described.insert((t.element[i], winding), element).is_some() {
            return Err(CompileError::BadValue {
                element,
                column: "side",
                problem: "names a winding that another row in service describes already",
            });
        }
        let zn_ohm = if t.closed[i] {
            for (column, value, signed) in [
                ("rn_ohm", t.rn_ohm[i], false),
                ("xn_ohm", t.xn_ohm[i], true),
            ] {
                if !value.is_finite() {
                    return Err(CompileError::MissingValue { element, column });
                }
                if !signed && value < 0.0 {
                    return Err(CompileError::BadValue {
                        element,
                        column,
                        problem: "has to be zero or positive",
                    });
                }
            }
            Some(Complex64::new(t.rn_ohm[i], t.xn_ohm[i]))
        } else {
            None
        };
        neutrals.push(WindingNeutral {
            element,
            trafo3w: ElementRef::new(Kind::Trafo3w, t.element[i]),
            winding,
            zn_ohm,
        });
    }
    Ok(neutrals)
}

/// The connections to earth of `net.earthing` that are in effect, in the
/// order of the table: earthing transformers and neutrals of generators.
/// The rows of windings of three-winding transformers are no paths of
/// their own; see [`winding_neutrals`].
///
/// # Errors
///
/// A row that names none of `"bus"`, `"gen"` and `"trafo3w"`, a bus or a
/// generator that does not exist, or a `side` at a bus or a generator,
/// whether the row is in effect or not; for a row in effect, an impedance
/// that is not finite, a negative resistance, no impedance at all, or a
/// generator that another row earths already.
pub fn earth_paths(net: &Network) -> Result<Vec<EarthPath>, CompileError> {
    let t = &net.earthings;
    let position = |index: &[i64]| -> HashMap<i64, usize> {
        index
            .iter()
            .enumerate()
            .map(|(i, &label)| (label, i))
            .collect()
    };
    let buses = position(&net.buses.index);
    let gens = position(&net.gens.index);
    let mut earthed: HashMap<i64, ElementRef> = HashMap::new();
    let mut paths = Vec::new();
    for i in 0..t.index.len() {
        let element = ElementRef::new(Kind::Earthing, t.index[i]);
        let (generator, bus, connected) = match t.element_type[i].as_deref() {
            Some("bus") => (None, t.element[i], true),
            Some("gen") => {
                let Some(&g) = gens.get(&t.element[i]) else {
                    return Err(CompileError::BadValue {
                        element,
                        column: "element",
                        problem: "names a generator that does not exist",
                    });
                };
                (
                    Some(ElementRef::new(Kind::Gen, t.element[i])),
                    net.gens.bus[g],
                    net.gens.in_service[g],
                )
            }
            Some("trafo3w") => continue,
            _ => {
                return Err(CompileError::BadValue {
                    element,
                    column: "element_type",
                    problem: "has to be \"bus\", \"gen\" or \"trafo3w\"",
                });
            }
        };
        if t.side[i].as_deref().is_some_and(|side| !side.is_empty()) {
            return Err(CompileError::BadValue {
                element,
                column: "side",
                problem: "has to be empty for a bus or a generator: it names a winding of a three-winding transformer",
            });
        }
        let Some(&b) = buses.get(&bus) else {
            return Err(CompileError::MissingBus {
                element: generator.unwrap_or(element),
                column: if generator.is_some() {
                    "bus"
                } else {
                    "element"
                },
                bus,
            });
        };
        if !(t.in_service[i] && t.closed[i] && connected && net.buses.in_service[b]) {
            continue;
        }
        for (column, value, signed) in [
            ("r0_ohm", t.r0_ohm[i], false),
            ("x0_ohm", t.x0_ohm[i], true),
            ("rn_ohm", t.rn_ohm[i], false),
            ("xn_ohm", t.xn_ohm[i], true),
        ] {
            if !value.is_finite() {
                return Err(CompileError::MissingValue { element, column });
            }
            if !signed && value < 0.0 {
                return Err(CompileError::BadValue {
                    element,
                    column,
                    problem: "has to be zero or positive",
                });
            }
        }
        let z0_ohm = Complex64::new(t.r0_ohm[i], t.x0_ohm[i]);
        let zn_ohm = Complex64::new(t.rn_ohm[i], t.xn_ohm[i]);
        if z0_ohm + zn_ohm * 3.0 == Complex64::ZERO {
            return Err(CompileError::ZeroImpedance { element });
        }
        if let Some(generator) = generator
            && earthed.insert(generator.index, element).is_some()
        {
            return Err(CompileError::BadValue {
                element,
                column: "element",
                problem: "names a generator whose neutral another row in effect earths already",
            });
        }
        paths.push(EarthPath {
            element,
            generator,
            bus,
            z0_ohm,
            zn_ohm,
        });
    }
    Ok(paths)
}

#[cfg(test)]
mod tests {
    use super::*;
    use perunit_model::{Bus, Earthing, Gen, Table, Trafo3w};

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

    /// Two 35 kV bus sections with an earthing transformer each, the first
    /// with its disconnector open, and a 10 kV bus with a generator.
    fn station() -> Network {
        Network {
            buses: filled(Bus {
                index: vec![1, 2, 3],
                vn_kv: vec![35.0, 35.0, 10.5],
                ..Bus::default()
            }),
            gens: filled(Gen {
                index: vec![4],
                bus: vec![3],
                p_mw: vec![1.0],
                vm_pu: vec![1.0],
                ..Gen::default()
            }),
            earthings: filled(Earthing {
                index: vec![10, 11],
                element_type: vec![Some("bus".into()), Some("bus".into())],
                element: vec![1, 2],
                r0_ohm: vec![0.5, 0.5],
                x0_ohm: vec![6.0, 6.0],
                rn_ohm: vec![50.5, 50.5],
                closed: vec![false, true],
                ..Earthing::default()
            }),
            ..Network::default()
        }
    }

    #[test]
    fn a_path_is_z0_and_three_times_the_neutral_impedance() {
        let net = station();
        assert_eq!(net.validate(), Ok(()));
        let paths = earth_paths(&net).unwrap();
        assert_eq!(paths.len(), 1);
        assert_eq!(paths[0].element.to_string(), "earthing[11]");
        assert_eq!((paths[0].bus, paths[0].generator), (2, None));
        assert_eq!(paths[0].z_ohm(), Complex64::new(0.5 + 3.0 * 50.5, 6.0));
    }

    #[test]
    fn what_is_open_or_out_of_service_is_no_path() {
        let mut net = station();
        net.earthings.closed = vec![true, true];
        assert_eq!(earth_paths(&net).unwrap().len(), 2);
        net.earthings.in_service[0] = false;
        net.buses.in_service[1] = false;
        assert!(earth_paths(&net).unwrap().is_empty());
        // nothing in the table: nothing is earthed through it
        net.earthings = Earthing::default();
        assert!(earth_paths(&net).unwrap().is_empty());
    }

    #[test]
    fn a_generator_is_earthed_by_its_row_and_by_one_only() {
        let mut net = station();
        net.earthings = filled(Earthing {
            index: vec![0],
            element_type: vec![Some("gen".into())],
            element: vec![4],
            x0_ohm: vec![0.8],
            rn_ohm: vec![15.0],
            ..Earthing::default()
        });
        let paths = earth_paths(&net).unwrap();
        assert_eq!(paths[0].bus, 3);
        assert_eq!(paths[0].generator.unwrap().to_string(), "gen[4]");
        assert_eq!(paths[0].z_ohm(), Complex64::new(45.0, 0.8));

        net.gens.in_service[0] = false;
        assert!(earth_paths(&net).unwrap().is_empty());
        net.gens.in_service[0] = true;

        net.earthings = filled(Earthing {
            index: vec![0, 1],
            element_type: vec![Some("gen".into()), Some("gen".into())],
            element: vec![4, 4],
            rn_ohm: vec![15.0, 15.0],
            ..Earthing::default()
        });
        assert_eq!(
            earth_paths(&net).unwrap_err().to_string(),
            CompileError::BadValue {
                element: ElementRef::new(Kind::Earthing, 1),
                column: "element",
                problem: "names a generator whose neutral another row in effect earths already",
            }
            .to_string()
        );
        // with one of the two open, the other earths it
        net.earthings.closed[0] = false;
        assert_eq!(earth_paths(&net).unwrap().len(), 1);
    }

    #[test]
    fn rows_that_say_nothing_usable_are_named() {
        let mut net = station();
        net.earthings.element_type[0] = Some("trafo".into());
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::BadValue { element, column: "element_type", .. })
                if element == ElementRef::new(Kind::Earthing, 10)
        ));
        // also for a row that is not in effect: the first one is open
        let mut net = station();
        net.earthings.element[0] = 99;
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::MissingBus {
                bus: 99,
                column: "element",
                ..
            })
        ));
        let mut net = station();
        net.earthings.element_type[1] = Some("gen".into());
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::BadValue {
                column: "element",
                ..
            })
        ));

        let mut net = station();
        net.earthings.rn_ohm[1] = -1.0;
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::BadValue {
                column: "rn_ohm",
                ..
            })
        ));
        net.earthings.rn_ohm[1] = f64::NAN;
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::MissingValue {
                column: "rn_ohm",
                ..
            })
        ));
        (
            net.earthings.rn_ohm[1],
            net.earthings.r0_ohm[1],
            net.earthings.x0_ohm[1],
        ) = (0.0, 0.0, 0.0);
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::ZeroImpedance { element })
                if element == ElementRef::new(Kind::Earthing, 11)
        ));
        // a side belongs to a three-winding transformer only
        let mut net = station();
        net.earthings.side[1] = Some("hv".into());
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::BadValue { element, column: "side", .. })
                if element == ElementRef::new(Kind::Earthing, 11)
        ));
        net.earthings.side[1] = Some(String::new());
        assert_eq!(earth_paths(&net).unwrap().len(), 1);
    }

    /// [`station`] with a three-winding transformer and two rows for its
    /// neutrals: 20 ohm at the high-voltage winding, and a disconnector,
    /// open, at the medium-voltage winding.
    fn with_windings() -> Network {
        let mut net = station();
        net.trafo3ws = filled(Trafo3w {
            index: vec![7],
            hv_bus: vec![1],
            mv_bus: vec![2],
            lv_bus: vec![3],
            sn_hv_mva: vec![40.0],
            sn_mv_mva: vec![40.0],
            sn_lv_mva: vec![10.0],
            vn_hv_kv: vec![35.0],
            vn_mv_kv: vec![35.0],
            vn_lv_kv: vec![10.5],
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
        net.earthings = filled(Earthing {
            index: vec![10, 11, 12],
            element_type: vec![
                Some("bus".into()),
                Some("trafo3w".into()),
                Some("trafo3w".into()),
            ],
            element: vec![1, 7, 7],
            side: vec![None, Some("hv".into()), Some("mv".into())],
            x0_ohm: vec![6.0, 0.0, f64::NAN],
            rn_ohm: vec![50.5, 20.0, f64::NAN],
            xn_ohm: vec![0.0, 1.5, 0.0],
            closed: vec![true, true, false],
            ..Earthing::default()
        });
        net
    }

    #[test]
    fn a_row_of_a_winding_is_its_neutral_impedance_or_its_open_neutral() {
        let net = with_windings();
        let neutrals = winding_neutrals(&net).unwrap();
        assert_eq!(neutrals.len(), 2);
        assert_eq!(neutrals[0].element.to_string(), "earthing[11]");
        assert_eq!(neutrals[0].trafo3w.to_string(), "trafo3w[7]");
        assert_eq!(
            (neutrals[0].winding, neutrals[0].zn_ohm),
            (0, Some(Complex64::new(20.0, 1.5)))
        );
        // open: no impedance is read, the neutral is isolated
        assert_eq!((neutrals[1].winding, neutrals[1].zn_ohm), (1, None));
        // such rows are no paths of their own
        let paths = earth_paths(&net).unwrap();
        assert_eq!(paths.len(), 1);
        assert_eq!(paths[0].element.to_string(), "earthing[10]");
        // out of service: as if the row were not there
        let mut net = with_windings();
        net.earthings.in_service[1] = false;
        let neutrals = winding_neutrals(&net).unwrap();
        assert_eq!(neutrals.len(), 1);
        assert_eq!(neutrals[0].winding, 1);
        // nothing in the table, or none of this kind: nothing is said
        assert!(winding_neutrals(&station()).unwrap().is_empty());
    }

    #[test]
    fn rows_of_windings_that_say_nothing_usable_are_named() {
        let refused = |change: &dyn Fn(&mut Network)| {
            let mut net = with_windings();
            change(&mut net);
            match winding_neutrals(&net) {
                Err(CompileError::BadValue {
                    element, column, ..
                }) => Some((element.to_string(), column)),
                Err(CompileError::MissingValue { element, column }) => {
                    Some((element.to_string(), column))
                }
                Err(other) => panic!("{other}"),
                Ok(_) => None,
            }
        };
        let named = |row: &str, column: &'static str| Some((row.to_owned(), column));
        assert_eq!(refused(&|_| {}), None);
        // a transformer that does not exist, also for a row out of service
        assert_eq!(
            refused(&|net| {
                net.earthings.element[1] = 8;
                net.earthings.in_service[1] = false;
            }),
            named("earthing[11]", "element")
        );
        // a side that is none, or missing
        assert_eq!(
            refused(&|net| net.earthings.side[2] = Some("tv".into())),
            named("earthing[12]", "side")
        );
        assert_eq!(
            refused(&|net| net.earthings.side[1] = None),
            named("earthing[11]", "side")
        );
        // the transformer's own impedance is not here
        assert_eq!(
            refused(&|net| net.earthings.x0_ohm[1] = 0.5),
            named("earthing[11]", "x0_ohm")
        );
        assert_eq!(
            refused(&|net| net.earthings.r0_ohm[2] = 0.1),
            named("earthing[12]", "r0_ohm")
        );
        // a second row for the same winding, open or closed
        assert_eq!(
            refused(&|net| net.earthings.side[2] = Some("hv".into())),
            named("earthing[12]", "side")
        );
        assert_eq!(
            refused(&|net| {
                net.earthings.side[2] = Some("hv".into());
                net.earthings.in_service[2] = false;
            }),
            None
        );
        // the impedance of a closed row
        assert_eq!(
            refused(&|net| net.earthings.rn_ohm[1] = -1.0),
            named("earthing[11]", "rn_ohm")
        );
        assert_eq!(
            refused(&|net| net.earthings.xn_ohm[1] = f64::NAN),
            named("earthing[11]", "xn_ohm")
        );
        // a neutral bolted to earth is what the vector group says already
        assert_eq!(
            refused(&|net| (net.earthings.rn_ohm[1], net.earthings.xn_ohm[1]) = (0.0, 0.0)),
            None
        );
    }
}

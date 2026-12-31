//! The connections to earth of `net.earthing` (ADR-0010): which of them are
//! in effect, at which bus, and with what impedance.
//!
//! A row is a path for zero-sequence current and nothing else. Neither
//! [`compile`](crate::compile) nor
//! [`compile_short_circuit`](crate::short_circuit::compile_short_circuit)
//! reads the table: a power flow and a three-phase fault are the same with
//! it and without it.
//!
//! The rules:
//!
//! * a row is in effect if it is in service, its disconnector is closed,
//!   and what it is connected to is in service;
//! * it carries `Z0 + 3 ZN` per phase: its own zero-sequence impedance and
//!   three times what lies between its neutral and earth;
//! * that impedance must not be zero: a bus bolted to earth is a fault, not
//!   a way of earthing;
//! * a generator has at most one row in effect, and none means that its
//!   neutral is isolated; a bus may have several earthing transformers,
//!   which is for whoever judges the state of the network to object to;
//! * a neutral of a three-winding transformer ([`Neutrals`]) has at most
//!   one row in effect as well. Its row says what lies between it and
//!   earth, which may be nothing at all; if it has rows and none is in
//!   effect it is isolated; and if it has no row the vector group speaks;
//! * a row in effect whose values cannot be used matters where the
//!   zero-sequence current of a fault gets to it, and only there, like any
//!   other missing zero-sequence data ([`Unusable`]).

use std::collections::HashMap;

use perunit_model::{ElementRef, Kind, Network};
use perunit_numeric::Complex64;

use crate::CompileError;

/// The columns that make up `Z0 + 3 ZN`, in words.
pub(crate) const IMPEDANCES: &str = "r0_ohm, x0_ohm, rn_ohm and xn_ohm";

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

/// What `net.earthing` says of a neutral of a three-winding transformer.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Neutral {
    /// The row that is in effect; one of them if none is.
    pub element: ElementRef,
    /// What lies between the neutral and earth in ohm; `None` if no row is
    /// in effect, and the neutral is isolated.
    pub zn_ohm: Option<Complex64>,
}

/// The neutrals of three-winding transformers that `net.earthing` has rows
/// for, by the row label of the transformer and its side: 0 for high, 1 for
/// medium, 2 for low voltage.
pub type Neutrals = HashMap<(i64, usize), Neutral>;

/// What a row of `net.earthing` is connected to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Place {
    /// The bus with this row label.
    Bus(i64),
    /// The neutral of the generator with this row label.
    Generator(i64),
    /// A neutral of the three-winding transformer with this row label, by
    /// side as in [`Neutrals`].
    Trafo3w(i64, usize),
}

/// A row of `net.earthing` in effect whose values cannot be used.
#[derive(Debug, Clone, PartialEq)]
pub struct Unusable {
    /// The row.
    pub element: ElementRef,
    /// What it is connected to.
    pub place: Place,
    /// What is wrong with it.
    pub error: CompileError,
}

/// What `net.earthing` says.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Earthings {
    /// The connections to earth at a bus that are in effect, in the order of
    /// the table: earthing transformers and neutrals of generators.
    pub paths: Vec<EarthPath>,
    /// What lies between the neutrals of three-winding transformers and
    /// earth.
    pub neutrals: Neutrals,
    /// The rows in effect whose values cannot be used.
    pub unusable: Vec<Unusable>,
}

impl EarthPath {
    /// `Z0 + 3 ZN` in ohm, at the nominal voltage of its bus.
    pub fn z_ohm(&self) -> Complex64 {
        self.z0_ohm + self.zn_ohm * 3.0
    }
}

/// Reads `net.earthing`.
///
/// A row in effect with an impedance that is not finite, a negative
/// resistance, no impedance at all (but for a neutral of a three-winding
/// transformer, which has none of its own), or a neutral that another row
/// earths already is among the [`Earthings::unusable`].
///
/// # Errors
///
/// A row that is not known to belong anywhere, whether it is in effect or
/// not: it names neither `"bus"` nor `"gen"` nor `"trafo3w"`, a bus, a
/// generator or a transformer that does not exist, a side where there is none
/// or none where there is one, or a `vn_kv` that is not that of its bus.
pub fn read(net: &Network) -> Result<Earthings, CompileError> {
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
    let trafo3ws = position(&net.trafo3ws.index);
    let mut earthed: HashMap<i64, ElementRef> = HashMap::new();
    let mut out = Earthings::default();
    for i in 0..t.index.len() {
        let element = ElementRef::new(Kind::Earthing, t.index[i]);
        let bad = |column, problem| CompileError::BadValue {
            element,
            column,
            problem,
        };
        let mut neutral = None;
        if t.element_type[i].as_deref() != Some("trafo3w") && t.side[i].is_some() {
            return Err(bad(
                "side",
                "is for a neutral of a three-winding transformer only (element_type \"trafo3w\")",
            ));
        }
        let (generator, bus, connected) = match t.element_type[i].as_deref() {
            Some("bus") => (None, t.element[i], true),
            Some("trafo3w") => {
                let Some(&w) = trafo3ws.get(&t.element[i]) else {
                    return Err(bad(
                        "element",
                        "names a three-winding transformer that does not exist",
                    ));
                };
                let t3 = &net.trafo3ws;
                let (side, bus) = match t.side[i].as_deref() {
                    Some("hv") => (0, t3.hv_bus[w]),
                    Some("mv") => (1, t3.mv_bus[w]),
                    Some("lv") => (2, t3.lv_bus[w]),
                    _ => {
                        return Err(bad(
                            "side",
                            "has to be \"hv\", \"mv\" or \"lv\": which neutral of the transformer",
                        ));
                    }
                };
                neutral = Some((t.element[i], side));
                (None, bus, t3.in_service[w])
            }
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
            _ => {
                return Err(CompileError::BadValue {
                    element,
                    column: "element_type",
                    problem: "has to be \"bus\", \"gen\" or \"trafo3w\"",
                });
            }
        };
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
        let vn_kv = net.buses.vn_kv[b];
        if (t.vn_kv[i] - vn_kv).abs() > 1e-6 * vn_kv {
            return Err(CompileError::BadValue {
                element,
                column: "vn_kv",
                problem: "is not the nominal voltage of its bus: if the buses have been renumbered, element still names the old one",
            });
        }
        if let Some(neutral) = neutral {
            // a row says that something can be between the neutral and earth;
            // if none of them is in effect nothing is
            out.neutrals.entry(neutral).or_insert(Neutral {
                element,
                zn_ohm: None,
            });
        }
        // a neutral does not ask for the bus its winding is at
        let connected = connected && (neutral.is_some() || net.buses.in_service[b]);
        if !(t.in_service[i] && t.closed[i] && connected) {
            continue;
        }
        let place = match (neutral, generator) {
            (Some((label, side)), _) => Place::Trafo3w(label, side),
            (_, Some(generator)) => Place::Generator(generator.index),
            _ => Place::Bus(bus),
        };
        let mut unusable = |error| {
            out.unusable.push(Unusable {
                element,
                place,
                error,
            });
        };
        let [z0_ohm, zn_ohm] = match impedances(t, i, element, neutral.is_some()) {
            Ok(impedances) => impedances,
            Err(error) => {
                unusable(error);
                continue;
            }
        };
        if let Some(neutral) = neutral {
            if z0_ohm != Complex64::ZERO {
                unusable(bad(
                    if t.r0_ohm[i] == 0.0 {
                        "x0_ohm"
                    } else {
                        "r0_ohm"
                    },
                    "has to be zero for a neutral of a three-winding transformer: the impedances of its windings are in net.trafo3w, and this row is for what lies between the neutral and earth (rn_ohm, xn_ohm)",
                ));
                continue;
            }
            let here = out.neutrals.get_mut(&neutral).expect("entered above");
            if here.zn_ohm.is_some() {
                unusable(bad(
                    "element",
                    "names a neutral that another row in effect earths already",
                ));
                continue;
            }
            *here = Neutral {
                element,
                zn_ohm: Some(zn_ohm),
            };
            continue;
        }
        if z0_ohm + zn_ohm * 3.0 == Complex64::ZERO {
            unusable(CompileError::NoZeroSequenceImpedance {
                element,
                columns: IMPEDANCES,
            });
            continue;
        }
        if let Some(generator) = generator
            && earthed.insert(generator.index, element).is_some()
        {
            unusable(bad(
                "element",
                "names a generator whose neutral another row in effect earths already",
            ));
            continue;
        }
        out.paths.push(EarthPath {
            element,
            generator,
            bus,
            z0_ohm,
            zn_ohm,
        });
    }
    Ok(out)
}

/// `Z0` and `ZN` of the row at position `i` in ohm. The first is nothing for
/// a neutral of a three-winding transformer, whose windings have theirs in
/// `net.trafo3w`.
fn impedances(
    t: &perunit_model::Earthing,
    i: usize,
    element: ElementRef,
    of_a_neutral: bool,
) -> Result<[Complex64; 2], CompileError> {
    let x0_ohm = match t.x0_ohm[i] {
        x0_ohm if x0_ohm.is_nan() && of_a_neutral => 0.0,
        x0_ohm => x0_ohm,
    };
    for (column, value, signed) in [
        ("r0_ohm", t.r0_ohm[i], false),
        ("x0_ohm", x0_ohm, true),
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
    Ok([
        Complex64::new(t.r0_ohm[i], x0_ohm),
        Complex64::new(t.rn_ohm[i], t.xn_ohm[i]),
    ])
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

    /// What the table says, or the first thing that is wrong with it.
    fn all_of(net: &Network) -> Result<Earthings, CompileError> {
        let read = read(net)?;
        match read.unusable.first() {
            Some(row) => Err(row.error.clone()),
            None => Ok(read),
        }
    }

    fn earth_paths(net: &Network) -> Result<Vec<EarthPath>, CompileError> {
        all_of(net).map(|read| read.paths)
    }

    fn neutrals(net: &Network) -> Result<Neutrals, CompileError> {
        all_of(net).map(|read| read.neutrals)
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
        // a reactance that is not given is not one of zero
        let given = std::mem::take(&mut net.earthings.x0_ohm);
        net.earthings = filled(net.earthings);
        let missing = earth_paths(&net).unwrap_err().to_string();
        assert_eq!(missing, "earthing[0].x0_ohm has no usable value");
        net.earthings.x0_ohm = given;

        net.gens.in_service[0] = false;
        assert!(earth_paths(&net).unwrap().is_empty());
        net.gens.in_service[0] = true;

        net.earthings = filled(Earthing {
            index: vec![0, 1],
            element_type: vec![Some("gen".into()), Some("gen".into())],
            element: vec![4, 4],
            x0_ohm: vec![0.8, 0.8],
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

    /// A 35/10/10 kV transformer between the buses of [`station`], with a
    /// row for the neutral of its high-voltage and one for that of its
    /// medium-voltage winding.
    fn with_neutrals() -> Network {
        let mut net = station();
        net.trafo3ws = filled(Trafo3w {
            index: vec![6],
            hv_bus: vec![1],
            mv_bus: vec![3],
            lv_bus: vec![3],
            sn_hv_mva: vec![40.0],
            sn_mv_mva: vec![40.0],
            sn_lv_mva: vec![10.0],
            vn_hv_kv: vec![35.0],
            vn_mv_kv: vec![10.5],
            vn_lv_kv: vec![10.5],
            vk_hv_percent: vec![10.0],
            vk_mv_percent: vec![10.0],
            vk_lv_percent: vec![10.0],
            vkr_hv_percent: vec![0.3],
            vkr_mv_percent: vec![0.3],
            vkr_lv_percent: vec![0.3],
            pfe_kw: vec![0.0],
            i0_percent: vec![0.0],
            ..Trafo3w::default()
        });
        net.earthings = filled(Earthing {
            index: vec![20, 21],
            element_type: vec![Some("trafo3w".into()); 2],
            element: vec![6, 6],
            side: vec![Some("hv".into()), Some("mv".into())],
            rn_ohm: vec![0.0, 15.0],
            xn_ohm: vec![7.0, 0.0],
            ..Earthing::default()
        });
        net
    }

    #[test]
    fn a_neutral_of_three_windings_is_earthed_as_its_row_says() {
        let mut net = with_neutrals();
        let Earthings {
            paths,
            neutrals: of,
            unusable,
        } = read(&net).unwrap();
        // it is no path at a bus
        assert!(paths.is_empty() && unusable.is_empty());
        assert_eq!(of.len(), 2);
        assert_eq!(of[&(6, 0)].zn_ohm, Some(Complex64::new(0.0, 7.0)));
        assert_eq!(of[&(6, 1)].zn_ohm, Some(Complex64::new(15.0, 0.0)));
        assert_eq!(of[&(6, 1)].element.to_string(), "earthing[21]");
        // earthed directly is a state like any other
        net.earthings.rn_ohm[1] = 0.0;
        let zero = Some(Complex64::ZERO);
        assert_eq!(neutrals(&net).unwrap()[&(6, 1)].zn_ohm, zero);
        // an open disconnector isolates it, and so does a row out of service
        net.earthings.closed[0] = false;
        net.earthings.in_service[1] = false;
        let of = neutrals(&net).unwrap();
        assert_eq!((of[&(6, 0)].zn_ohm, of[&(6, 1)].zn_ohm), (None, None));
        // of two rows for one neutral the one in effect counts
        net.earthings.side[0] = Some("mv".into());
        net.earthings.closed[0] = true;
        let of = neutrals(&net).unwrap();
        assert_eq!(of.len(), 1);
        assert_eq!(of[&(6, 1)].element.to_string(), "earthing[20]");
        assert_eq!(of[&(6, 1)].zn_ohm, Some(Complex64::new(0.0, 7.0)));
        net.earthings.in_service[1] = true;
        assert!(matches!(
            neutrals(&net),
            Err(CompileError::BadValue { element, column: "element", .. })
                if element == ElementRef::new(Kind::Earthing, 21)
        ));
        // a dead bus does not isolate the neutral of the winding at it
        net.earthings.side[0] = Some("hv".into());
        net.buses.in_service[0] = false;
        assert!(neutrals(&net).unwrap()[&(6, 0)].zn_ohm.is_some());
    }

    #[test]
    fn a_row_that_names_no_neutral_is_an_error() {
        let refused = |change: &dyn Fn(&mut Earthing), expected: &str| {
            let mut net = with_neutrals();
            change(&mut net.earthings);
            match all_of(&net) {
                Err(CompileError::BadValue { column, .. }) => assert_eq!(column, expected),
                other => panic!("{other:?}"),
            }
        };
        refused(&|t| t.side[0] = None, "side");
        refused(&|t| t.side[0] = Some("HV".into()), "side");
        refused(&|t| t.element[0] = 5, "element");
        refused(&|t| t.vn_kv[0] = 10.5, "vn_kv");
        refused(&|t| t.r0_ohm[1] = 0.1, "r0_ohm");
        refused(&|t| t.x0_ohm[1] = 0.1, "x0_ohm");
        refused(&|t| t.rn_ohm[1] = -0.1, "rn_ohm");
        // a side where there is only one neutral, or none
        refused(
            &|t| {
                t.element_type[0] = Some("gen".into());
                t.element[0] = 4;
            },
            "side",
        );
    }

    #[test]
    fn a_row_without_a_value_leaves_the_others_as_they_are() {
        let mut net = station();
        net.earthings.closed[0] = true;
        net.earthings.x0_ohm[0] = f64::NAN;
        let of = read(&net).unwrap();
        assert_eq!(of.paths.len(), 1);
        assert_eq!(of.paths[0].element.to_string(), "earthing[11]");
        let [row] = &of.unusable[..] else { panic!() };
        assert_eq!(
            (row.element.to_string(), row.place),
            ("earthing[10]".to_owned(), Place::Bus(1))
        );
        assert_eq!(
            row.error.to_string(),
            "earthing[10].x0_ohm has no usable value"
        );

        // of a neutral and a generator as well, and of the second of two rows
        let mut net = with_neutrals();
        net.earthings.rn_ohm[1] = f64::INFINITY;
        let of = read(&net).unwrap();
        assert_eq!(of.unusable[0].place, Place::Trafo3w(6, 1));
        assert_eq!(of.neutrals[&(6, 0)].zn_ohm, Some(Complex64::new(0.0, 7.0)));
        let mut net = station();
        net.earthings.element_type = vec![Some("gen".into()); 2];
        net.earthings.element = vec![4, 4];
        net.earthings.vn_kv = vec![10.5; 2];
        net.earthings.closed = vec![true; 2];
        let of = read(&net).unwrap();
        assert_eq!((of.paths.len(), of.unusable.len()), (1, 1));
        assert_eq!(of.unusable[0].place, Place::Generator(4));
    }

    #[test]
    fn rows_that_say_nothing_usable_are_named() {
        let mut net = station();
        net.earthings.element_type[0] = Some("line".into());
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
            Err(CompileError::NoZeroSequenceImpedance { element, .. })
                if element == ElementRef::new(Kind::Earthing, 11)
        ));
    }
}

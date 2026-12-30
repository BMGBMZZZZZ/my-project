//! The peak and the heat of a current whose d.c. component is not a single
//! exponential.
//!
//! The standard's factors `kappa` and `m` are made for one resistance and one
//! inductance. What one source has of a fault in a network has a d.c.
//! component of several exponentials: part of it can stay when the rest is
//! gone, and it can grow at first. Here its whole course is solved for, its
//! peak and its heat are read from that, and the factors are the standard's
//! for the loop of one resistance and one inductance that has the same peak,
//! or makes the same heat. The peak and the heat of that loop are found by the
//! same procedure, so that a source alone has the factors of its own `R/X`.
//! No loop has a peak or a heat of a d.c. component that is larger than the
//! alternating current for long; they are the factors themselves then, above
//! two.

use std::f64::consts::{FRAC_PI_4, PI, TAU};

use perunit_numeric::Complex64;

use crate::short_circuit::{Currents, Factors, kappa, thermal_m};

/// The d.c. component of a current at a number of instants, from what the
/// current is at a number of complex frequencies.
///
/// They are points of a hyperbola around the negative real axis, on which the
/// time constants of a network of resistances and inductances are: if `F` is
/// the Laplace transform of a sum of decaying exponentials, the sum itself is
/// `sum w exp(s angle) F(s)` over the points and the conjugate ones, for a
/// whole stretch of time with the same points (J. A. C. Weideman and
/// L. N. Trefethen, Parabolic and hyperbolic contours for computing the
/// Bromwich integral, Mathematics of Computation 76, 2007, 1341-1356,
/// doi:10.1090/S0025-5718-07-01945-X). No exponential is off by more than
/// 2e-4 at any instant.
///
/// For a single instant [`decay_frequencies`](crate::decay::decay_frequencies)
/// does with four points what this does with about twenty for many.
struct Course {
    /// The points above the real axis, in parts of `2 pi f`.
    points: Vec<Complex64>,
    /// For every instant what every point counts, `w exp(s angle)`.
    weights: Vec<Vec<Complex64>>,
}

impl Course {
    /// For the instants at which the network has turned by these angles, in
    /// ascending order.
    fn at(angles: &[f64]) -> Self {
        let (from, to) = (angles[0], angles[angles.len() - 1]);
        let stretch = to / from;
        let count = (5.0 + 2.3 * stretch.ln()).floor();
        // The best of the angles that the hyperbola can have, and the distance
        // between the points that goes with it.
        let distance = |phi: f64| {
            let to_the_ends = (PI - 2.0 * phi) * stretch + 4.0 * phi - PI;
            (to_the_ends / ((4.0 * phi - PI) * phi.sin())).acosh() / count
        };
        let (mut phi, mut best) = (0.0, 0.0);
        for k in 1..1000 {
            let other = FRAC_PI_4 * (1.0 + f64::from(k) / 1000.0);
            let rate = (PI - 2.0 * other) / distance(other);
            if rate > best {
                (phi, best) = (other, rate);
            }
        }
        let h = distance(phi);
        let scale = (4.0 * phi - PI) * PI / (h * to);
        let (sin, cos) = phi.sin_cos();
        let (points, weights): (Vec<_>, Vec<_>) = (0..count as u32)
            .map(|k| {
                let u = (f64::from(k) + 0.5) * h;
                let s = Complex64::new(1.0 - sin * u.cosh(), cos * u.sinh());
                let w = Complex64::new(cos * u.cosh(), sin * u.sinh());
                (s * scale, w * (h * scale / TAU))
            })
            .unzip();
        let at = |&angle: &f64| -> Vec<Complex64> {
            let terms = points.iter().zip(&weights);
            terms
                .map(|(s, w): (&Complex64, &Complex64)| w * (s * angle).exp())
                .collect()
        };
        Self {
            weights: angles.iter().map(at).collect(),
            points,
        }
    }

    /// The component at every instant from its transform at every point and at
    /// the conjugate one.
    fn of(&self, transform: &[[Complex64; 2]]) -> Vec<Complex64> {
        let at = |weights: &Vec<Complex64>| {
            let terms = transform.iter().zip(weights);
            terms
                .map(|([above, below], w)| w * above + w.conj() * below)
                .sum()
        };
        self.weights.iter().map(at).collect()
    }

    /// That of a loop of one resistance and one inductance, as a share of its
    /// alternating current: `-exp(-ratio angle)`, from its transform
    /// `-1 / (s + ratio)` as that of any other current.
    fn of_a_loop(&self, ratio: f64) -> Vec<Complex64> {
        let transform: Vec<_> = self.points.iter().map(|s| -(s + ratio).inv()).collect();
        let at = |weights: &Vec<Complex64>| {
            let terms = transform.iter().zip(weights);
            Complex64::from(2.0 * terms.map(|(there, w)| (there * w).re).sum::<f64>())
        };
        self.weights.iter().map(at).collect()
    }
}

/// Into how many parts a turn of the network is divided to find a peak.
const PARTS: u32 = 32;

/// How often the first eighth of the first turn is halved, and into how many
/// parts every half: the current of a source behind a cable of much resistance
/// can have its peak long before that of the fault, when the inductances still
/// share the fault out.
const HALVES: (u32, u32) = (5, 3);

/// The angles at which the peak of a current is looked for: within the first
/// turn, from 1/256 of it on, and once in each of the next nine, when an
/// alternating current has the direction that its d.c. component had in the
/// beginning.
fn of_a_peak() -> (Vec<f64>, Vec<f64>) {
    let (halves, parts) = HALVES;
    let halved = |k| -f64::from(k) / f64::from(parts);
    let early = (1..=halves * parts)
        .rev()
        .map(|k| TAU / 8.0 * halved(k).exp2());
    let first = (PARTS / 8..=PARTS).map(|k| TAU * f64::from(k) / f64::from(PARTS));
    let later = (1..10).map(|n| PI * f64::from(2 * n + 1));
    (early.chain(first).collect(), later.collect())
}

/// Five instants in parts of the duration of a fault, with weights: the mean
/// of every `exp(-y t)` that decays, over the duration, is
/// `sum weight exp(-y instant)`, nowhere off by more than 2.8e-4.
const HEAT: [(f64, f64); 5] = [
    (0.001_440_28, 0.004_563_92),
    (0.015_565_67, 0.029_561_83),
    (0.081_612_08, 0.119_498_26),
    (0.303_792_83, 0.352_391_82),
    (0.772_074_54, 0.493_984_17),
];

/// The largest `R/X` that a loop is taken to have: above it the d.c.
/// component adds less than two ten-thousandths to the factor of the peak.
const LARGEST_RATIO: f64 = 3.0;

/// Finds the loops whose currents have the peak and the heat of others.
pub(crate) struct OneLoop {
    /// For the peak, if it is asked for: the course of the d.c. component at
    /// the instants of [`of_a_peak`], and the angles of those within the first
    /// turn with the alternating current there.
    peak: Option<(Course, Vec<(f64, Complex64)>)>,
    /// For the heat, if it is asked for: that at the instants of [`HEAT`], and
    /// the angle by which the network turns during the fault.
    heat: Option<(Course, f64)>,
    currents: Currents,
    f_hz: f64,
}

impl OneLoop {
    /// For what is asked for of the peak and of the thermal current.
    pub(crate) fn of(currents: &Currents, f_hz: f64) -> Self {
        let peak = currents.peak.then(|| {
            let (first, later) = of_a_peak();
            let there = |&angle: &f64| (angle, Complex64::from_polar(1.0, angle));
            let alternating = first.iter().map(there).collect();
            (Course::at(&[first, later].concat()), alternating)
        });
        let heat = currents.thermal_s.map(|duration_s| {
            // beyond these ends nothing has decayed, or everything
            let turned = (TAU * f_hz * duration_s).clamp(1e-3, 1e9);
            (
                Course::at(&HEAT.map(|(instant, _)| instant * turned)),
                turned,
            )
        });
        Self {
            peak,
            heat,
            currents: *currents,
            f_hz,
        }
    }

    /// The points at which [`factors`](Self::factors) wants a current, in
    /// parts of `2 pi f`.
    pub(crate) fn points(&self) -> impl Iterator<Item = Complex64> {
        let of_peak = self.peak.iter().flat_map(|(course, _)| &course.points);
        let of_heat = self.heat.iter().flat_map(|(course, _)| &course.points);
        of_peak.chain(of_heat).copied()
    }

    /// The same as multiples of the frequency of the network, and with `both`
    /// the conjugate ones after them.
    pub(crate) fn frequencies(&self, both: bool) -> Vec<Complex64> {
        let above = self.points().map(|s| s / Complex64::I);
        let below = self.points().map(|s| s.conj() / Complex64::I);
        above.chain(below.filter(|_| both)).collect()
    }

    /// The factors of the peak and of the heat of a current that is `now`, not
    /// zero, at the frequency of the network. `there` gives for every one of
    /// the [`points`](Self::points) what it is there and at the conjugate one.
    ///
    /// What is no alternating current of it has the transform
    /// `F(s) = (I(s) - I(j)) / (s - j)`; see [`decay`](crate::decay).
    pub(crate) fn factors(
        &self,
        now: Complex64,
        there: impl Fn(usize) -> [Complex64; 2],
    ) -> Factors {
        let transform = |(k, s): (usize, Complex64)| {
            let [above, below] = there(k);
            let of = |there: Complex64, s: Complex64| (there / now - 1.0) / (s - Complex64::I);
            [of(above, s), of(below, s.conj())]
        };
        let transform: Vec<_> = self.points().enumerate().map(transform).collect();
        let of_peak = self
            .peak
            .as_ref()
            .map_or(0, |(course, _)| course.points.len());
        let (of_peak, of_heat) = transform.split_at(of_peak);
        let peak = self.peak.as_ref().map(|(course, alternating)| {
            let peak = |left: Vec<Complex64>| highest_peak(alternating, &left);
            let (highest, value) = (peak(course.of_a_loop(0.0)), peak(course.of(of_peak)));
            if value >= highest || value.is_nan() {
                return 2.0 * value / highest;
            }
            let off = |ratio| ((peak(course.of_a_loop(ratio)) - 1.0) / (value - 1.0)).ln();
            kappa(zero_of_a_falling(off, LARGEST_RATIO))
        });
        let m = self.heat.as_ref().map(|(course, turned)| {
            let heat = |left: Vec<Complex64>| mean_square(&left);
            let (highest, value) = (heat(course.of_a_loop(0.0)), heat(course.of(of_heat)));
            if value >= highest || value.is_nan() {
                return 2.0 * value / highest;
            }
            // the logarithms of both change much alike
            let ratio = |x: f64| x.exp_m1() / (2.0 * turned);
            let off = |x| (heat(course.of_a_loop(ratio(x))) / value).ln();
            let ratio = ratio(zero_of_a_falling(
                off,
                (2.0 * turned * LARGEST_RATIO).ln_1p(),
            ));
            let duration_s = self.currents.thermal_s.expect("the heat is asked for");
            thermal_m(kappa(ratio), self.f_hz, duration_s)
        });
        Factors {
            peak: peak.unwrap_or(f64::NAN),
            m,
        }
    }
}

/// The highest peak of a current within ten turns, for the worst moment for
/// the fault to begin, in terms of the peak of its alternating part, which is
/// `alternating` at these angles within the first turn: from its d.c.
/// component at the instants of [`of_a_peak`].
fn highest_peak(alternating: &[(f64, Complex64)], left: &[Complex64]) -> f64 {
    let (first, later) = left.split_at(alternating.len());
    let square = alternating
        .iter()
        .zip(first)
        .map(|((_, ac), dc)| (ac + dc).norm_sqr());
    let square: Vec<f64> = square.collect();
    let highest = (1..square.len() - 1)
        .max_by(|&a, &b| square[a].total_cmp(&square[b]))
        .expect("there are more than two");
    // the top of the parabola through it and its neighbours
    let rise = |k: usize| (square[k + 1] - square[k]) / (alternating[k + 1].0 - alternating[k].0);
    let [before, after] = [highest - 1, highest].map(rise);
    let [first, here, last] = [highest - 1, highest, highest + 1].map(|k| alternating[k].0);
    let bend = (before - after) / (last - first);
    let above = match bend > 0.0 {
        true => (before - bend * (here - first)).powi(2) / (4.0 * bend),
        false => 0.0,
    };
    let later = later.iter().map(|dc| 1.0 + dc.norm());
    later.fold((square[highest] + above).sqrt(), f64::max)
}

/// The mean square of a d.c. component from its values at the instants of
/// [`HEAT`].
fn mean_square(left: &[Complex64]) -> f64 {
    let instants = left.iter().zip(HEAT);
    instants
        .map(|(dc, (_, weight))| weight * dc.norm_sqr())
        .sum()
}

/// Where a function that falls, and is above zero at zero, is zero. Infinity
/// if that is beyond `end`, or if there it has no value any more.
fn zero_of_a_falling(function: impl Fn(f64) -> f64, end: f64) -> f64 {
    let (mut above, mut below) = ((0.0, function(0.0)), (end, function(end)));
    if below.1.is_nan() || below.1 >= 0.0 {
        return f64::INFINITY;
    }
    // Between the two, by the straight line through them. Where one of them
    // stays, half its value counts the next time (the Illinois algorithm).
    let mut stayed = [false; 2];
    let mut x = 0.0;
    for _ in 0..100 {
        x = (above.0 * below.1 - below.0 * above.1) / (below.1 - above.1);
        let value = function(x);
        if value.abs() < 1e-13 || below.0 - above.0 < 1e-13 * end {
            break;
        }
        if value > 0.0 {
            above = (x, value);
            below.1 *= if stayed[1] { 0.5 } else { 1.0 };
            stayed = [false, true];
        } else {
            below = (x, value);
            above.1 *= if stayed[0] { 0.5 } else { 1.0 };
            stayed = [true, false];
        }
    }
    x
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::short_circuit::PeakMethod;

    fn asked_for(peak: bool, thermal_s: Option<f64>) -> Currents {
        Currents {
            method: PeakMethod::EquivalentFrequency,
            peak,
            thermal_s,
            breaking: None,
        }
    }

    #[test]
    fn a_hyperbola_gives_every_exponential_within_its_window() {
        let of_a_peak = (TAU / 256.0, 2432.0);
        for (from, stretch) in [
            (0.3, 3.0),
            (0.785, 50.0),
            (0.02, 536.1),
            (1e6, 536.1),
            of_a_peak,
        ] {
            let angles: Vec<f64> = (0..=40)
                .map(|k| from * f64::powf(stretch, f64::from(k) / 40.0))
                .collect();
            let course = Course::at(&angles);
            assert!(course.points.len() <= 22);
            let ratios = (-160..=80).map(|k| 10.0_f64.powf(f64::from(k) / 10.0) / from);
            for ratio in ratios.chain([0.0]) {
                for (angle, found) in angles.iter().zip(course.of_a_loop(ratio)) {
                    let expected = -(-ratio * angle).exp();
                    assert!(
                        (found - expected).norm() < 2e-4,
                        "{ratio}, {angle}: {found}"
                    );
                }
            }
        }
    }

    #[test]
    fn five_instants_give_the_mean_of_every_exponential() {
        let mut worst = 0.0;
        for k in -3000..6000 {
            let y = 10.0_f64.powf(f64::from(k) / 1000.0);
            let term = |&(t, weight): &(f64, f64)| weight * (-y * t).exp();
            let mean = -(-y).exp_m1() / y;
            worst = f64::max(worst, (HEAT.iter().map(term).sum::<f64>() - mean).abs());
        }
        assert!((2.7e-4..2.9e-4).contains(&worst), "{worst}");
        let all: f64 = HEAT.iter().map(|&(_, weight)| weight).sum();
        assert!((all - 1.0).abs() < 1e-7);
    }

    #[test]
    fn a_loop_alone_has_the_factors_of_the_standard() {
        for f_hz in [50.0, 60.0] {
            for duration in [0.001, 0.02, 0.1, 1.0, 5.0] {
                let one_loop = OneLoop::of(&asked_for(true, Some(duration)), f_hz);
                for ratio in [0.0, 1e-9, 1e-4, 0.001, 0.01, 0.1, 0.5, 1.0, 2.5, 5.0, 1e9] {
                    // whatever the size and the angle of its current
                    let admittance = |s: Complex64| Complex64::new(3.0, -4.0) / (s + ratio);
                    let there: Vec<_> = one_loop.points().collect();
                    let there = |k: usize| [there[k], there[k].conj()].map(admittance);
                    let factors = one_loop.factors(admittance(Complex64::I), there);
                    let expected = kappa(ratio);
                    let m = thermal_m(expected, f_hz, duration);
                    // where there is next to no resistance, or next to no
                    // d.c. component, only as far as the hyperbola goes
                    let is_plain = (0.001..=2.5).contains(&ratio) && duration >= 0.02;
                    let close = |a: f64, b: f64| (a - b).abs() < if is_plain { 1e-9 } else { 1e-3 };
                    assert!(close(factors.peak, expected), "{ratio}: {factors:?}");
                    let found = factors.m.unwrap();
                    assert!(close(found, m), "{ratio}, {duration}: {found} {m}");
                }
            }
        }
        // and what is not asked for has none, and costs nothing: every point
        // is a factorization
        let asked = [asked_for(true, None), asked_for(false, Some(1.0))];
        let points = asked.map(|currents| OneLoop::of(&currents, 50.0).points().count());
        assert_eq!(points, [22, 19]);
        let [peak, heat] = asked.map(|currents| {
            OneLoop::of(&currents, 50.0).factors(Complex64::ONE, |_| [1.0.into(); 2])
        });
        assert!(peak.m.is_none() && !peak.peak.is_nan());
        assert!(heat.m.is_some() && heat.peak.is_nan());
        // what is no number stays none
        let one_loop = OneLoop::of(&asked_for(true, Some(1.0)), 50.0);
        let lost = one_loop.factors(Complex64::ONE, |_| [f64::NAN.into(); 2]);
        assert!(lost.peak.is_nan() && lost.m.unwrap().is_nan());
        // nor does the one depend on the other
        let currents = [
            asked_for(true, None),
            asked_for(true, Some(0.1)),
            asked_for(true, Some(9.0)),
        ];
        let peaks = currents.map(|currents| {
            let one_loop = OneLoop::of(&currents, 50.0);
            let points: Vec<_> = one_loop.points().collect();
            let of = |s: Complex64| 0.7 / (s + 0.1) + 0.3 / (s + 1.0);
            let there = |k: usize| [points[k], points[k].conj()].map(of);
            one_loop.factors(of(Complex64::I), there).peak
        });
        assert!(peaks.iter().all(|peak| *peak == peaks[0]), "{peaks:?}");
    }

    #[test]
    fn two_loops_have_the_peak_and_the_heat_of_their_sum() {
        // R/X and share of the alternating current of each. In the second
        // pair they are nearly opposite, and the d.c. component of the first
        // is alone after a while; in the third it grows to a later peak, and
        // with the last the current has its peak within a thirtieth of a turn.
        for pair in [
            [(0.05, 0.7), (1.0, 0.3)],
            [(0.02, 3.0), (0.6, -2.0)],
            [(0.003, 1.4), (0.04, -0.4)],
            [(4.0, -3.0), (10.0, 4.0)],
        ] {
            let duration = 0.2;
            let left = |angle: f64| -> f64 {
                pair.iter()
                    .map(|&(ratio, share)| -share * f64::exp(-ratio * angle))
                    .sum()
            };
            let one_loop = OneLoop::of(&asked_for(true, Some(duration)), 50.0);
            // shares of the current now, which is 1
            let of = |s: Complex64| -> Complex64 {
                let loops = pair.iter();
                loops
                    .map(|&(ratio, share)| share * (Complex64::I + ratio) / (s + ratio))
                    .sum()
            };
            let points: Vec<_> = one_loop.points().collect();
            let factors = one_loop.factors(1.0.into(), |k| [points[k], points[k].conj()].map(of));
            // the same from the exponentials themselves
            let steps = 400_000;
            let angles = (1..=steps).map(|k| 20.0 * PI * f64::from(k) / f64::from(steps));
            let peak = angles
                .map(|angle| (Complex64::from_polar(1.0, angle) + left(angle)).norm())
                .fold(0.0, f64::max);
            let mean = |angle: f64| {
                let pairs = pair.iter().flat_map(|a| pair.iter().map(move |b| (a, b)));
                pairs
                    .map(|(a, b)| {
                        let y = (a.0 + b.0) * angle;
                        a.1 * b.1 * -(-y).exp_m1() / y
                    })
                    .sum::<f64>()
            };
            let heat = mean(TAU * 50.0 * duration);
            let of_the_loop = |ratio: f64| {
                (100..=20_000)
                    .map(|k| TAU * f64::from(k) / 20_000.0)
                    .map(|angle| Complex64::from_polar(1.0, angle) - (-ratio * angle).exp())
                    .map(|current| current.norm())
                    .fold(0.0, f64::max)
            };
            let same_peak = zero_of_a_falling(|ratio| of_the_loop(ratio) - peak, 3.0);
            let expected = if peak >= 2.0 { peak } else { kappa(same_peak) };
            assert!(
                (factors.peak / expected - 1.0).abs() < 2e-3,
                "{factors:?} {expected}"
            );
            let same_heat = |y: f64| if y > 0.0 { -(-y).exp_m1() / y } else { 1.0 } - heat;
            let ratio = zero_of_a_falling(same_heat, 1e3) / (2.0 * TAU * 50.0 * duration);
            let expected = if heat >= 1.0 {
                2.0 * heat
            } else {
                thermal_m(kappa(ratio), 50.0, duration)
            };
            let m = factors.m.unwrap();
            let close = (m - expected).abs() < 1.5e-3 * expected.max(1.0);
            assert!(close, "{m} {expected}");
        }
    }
}

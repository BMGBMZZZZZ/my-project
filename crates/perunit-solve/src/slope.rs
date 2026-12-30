//! Numbers that carry their slopes along: what a control law gives for the
//! voltages at a source, and how that changes with them, from one formula.

use std::ops::{Add, Mul, Neg, Sub};

use perunit_numeric::Complex64;

/// A real number and its slopes, for `N = 4` those against the real and the
/// imaginary part of the positive- and of the negative-sequence voltage. With
/// `N = 0` it is the number alone, for where no slope is asked for.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Real<const N: usize> {
    pub(crate) x: f64,
    pub(crate) d: [f64; N],
}

/// The same of a complex number.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Phasor<const N: usize> {
    pub(crate) re: Real<N>,
    pub(crate) im: Real<N>,
}

impl<const N: usize> Real<N> {
    pub(crate) fn constant(x: f64) -> Self {
        Self { x, d: [0.0; N] }
    }

    /// `x`, and `slope` times the slopes.
    fn through(self, x: f64, slope: f64) -> Self {
        Self {
            x,
            d: self.d.map(|d| d * slope),
        }
    }

    /// The root; at zero, where it has no finite slope, with none.
    pub(crate) fn sqrt(self) -> Self {
        let root = self.x.max(0.0).sqrt();
        self.through(root, if root > 0.0 { 0.5 / root } else { 0.0 })
    }

    pub(crate) fn recip(self) -> Self {
        let inverse = self.x.recip();
        self.through(inverse, -inverse * inverse)
    }
}

impl<const N: usize> Phasor<N> {
    pub(crate) fn constant(z: Complex64) -> Self {
        Self {
            re: Real::constant(z.re),
            im: Real::constant(z.im),
        }
    }

    /// The voltage of a sequence, 0 the positive and 1 the negative one.
    pub(crate) fn voltage(v: Complex64, sequence: usize) -> Self {
        let mut out = Self::constant(v);
        if N > 0 {
            out.re.d[2 * sequence] = 1.0;
            out.im.d[2 * sequence + 1] = 1.0;
        }
        out
    }

    pub(crate) fn value(self) -> Complex64 {
        Complex64::new(self.re.x, self.im.x)
    }

    pub(crate) fn norm_sqr(self) -> Real<N> {
        self.re * self.re + self.im * self.im
    }

    pub(crate) fn norm(self) -> Real<N> {
        self.norm_sqr().sqrt()
    }

    /// The part of `other` in the direction of `self`, times its magnitude.
    pub(crate) fn dot(self, other: Self) -> Real<N> {
        self.re * other.re + self.im * other.im
    }
}

impl<const N: usize> Add for Real<N> {
    type Output = Self;
    fn add(self, other: Self) -> Self {
        Self {
            x: self.x + other.x,
            d: std::array::from_fn(|k| self.d[k] + other.d[k]),
        }
    }
}

impl<const N: usize> Sub for Real<N> {
    type Output = Self;
    fn sub(self, other: Self) -> Self {
        self + -other
    }
}

impl<const N: usize> Neg for Real<N> {
    type Output = Self;
    fn neg(self) -> Self {
        self.through(-self.x, -1.0)
    }
}

impl<const N: usize> Mul for Real<N> {
    type Output = Self;
    fn mul(self, other: Self) -> Self {
        let mut product = self.through(0.0, other.x) + other.through(0.0, self.x);
        product.x = self.x * other.x;
        product
    }
}

impl<const N: usize> Mul<f64> for Real<N> {
    type Output = Self;
    fn mul(self, factor: f64) -> Self {
        self.through(self.x * factor, factor)
    }
}

impl<const N: usize> Add for Phasor<N> {
    type Output = Self;
    fn add(self, other: Self) -> Self {
        Self {
            re: self.re + other.re,
            im: self.im + other.im,
        }
    }
}

impl<const N: usize> Sub for Phasor<N> {
    type Output = Self;
    fn sub(self, other: Self) -> Self {
        Self {
            re: self.re - other.re,
            im: self.im - other.im,
        }
    }
}

impl<const N: usize> Mul<Real<N>> for Phasor<N> {
    type Output = Self;
    fn mul(self, factor: Real<N>) -> Self {
        Self {
            re: self.re * factor,
            im: self.im * factor,
        }
    }
}

impl<const N: usize> Mul<Complex64> for Phasor<N> {
    type Output = Self;
    fn mul(self, z: Complex64) -> Self {
        Self {
            re: self.re * z.re - self.im * z.im,
            im: self.re * z.im + self.im * z.re,
        }
    }
}

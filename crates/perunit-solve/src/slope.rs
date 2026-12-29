//! Numbers that carry their slopes along: what a control law gives for the
//! voltages at a source, and how that changes with them, from one formula.

use std::ops::{Add, Mul, Neg, Sub};

use perunit_numeric::Complex64;

/// A real number and its slopes against the real and the imaginary part of
/// the positive- and of the negative-sequence voltage.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Real {
    pub(crate) x: f64,
    pub(crate) d: [f64; 4],
}

/// The same of a complex number.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Phasor {
    pub(crate) re: Real,
    pub(crate) im: Real,
}

impl Real {
    pub(crate) fn constant(x: f64) -> Self {
        Self { x, d: [0.0; 4] }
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

    pub(crate) fn abs(self) -> Self {
        self.through(self.x.abs(), 1.0_f64.copysign(self.x))
    }
}

impl Phasor {
    pub(crate) fn constant(z: Complex64) -> Self {
        Self {
            re: Real::constant(z.re),
            im: Real::constant(z.im),
        }
    }

    /// The voltage of a sequence, 0 the positive and 1 the negative one.
    pub(crate) fn voltage(v: Complex64, sequence: usize) -> Self {
        let mut out = Self::constant(v);
        out.re.d[2 * sequence] = 1.0;
        out.im.d[2 * sequence + 1] = 1.0;
        out
    }

    pub(crate) fn value(self) -> Complex64 {
        Complex64::new(self.re.x, self.im.x)
    }

    pub(crate) fn norm_sqr(self) -> Real {
        self.re * self.re + self.im * self.im
    }

    pub(crate) fn norm(self) -> Real {
        self.norm_sqr().sqrt()
    }

    /// The part of `other` in the direction of `self`, times its magnitude.
    pub(crate) fn dot(self, other: Self) -> Real {
        self.re * other.re + self.im * other.im
    }
}

impl Add for Real {
    type Output = Self;
    fn add(self, other: Self) -> Self {
        Self {
            x: self.x + other.x,
            d: std::array::from_fn(|k| self.d[k] + other.d[k]),
        }
    }
}

impl Sub for Real {
    type Output = Self;
    fn sub(self, other: Self) -> Self {
        self + -other
    }
}

impl Neg for Real {
    type Output = Self;
    fn neg(self) -> Self {
        self.through(-self.x, -1.0)
    }
}

impl Mul for Real {
    type Output = Self;
    fn mul(self, other: Self) -> Self {
        let mut product = self.through(0.0, other.x) + other.through(0.0, self.x);
        product.x = self.x * other.x;
        product
    }
}

impl Mul<f64> for Real {
    type Output = Self;
    fn mul(self, factor: f64) -> Self {
        self.through(self.x * factor, factor)
    }
}

impl Add for Phasor {
    type Output = Self;
    fn add(self, other: Self) -> Self {
        Self {
            re: self.re + other.re,
            im: self.im + other.im,
        }
    }
}

impl Sub for Phasor {
    type Output = Self;
    fn sub(self, other: Self) -> Self {
        Self {
            re: self.re - other.re,
            im: self.im - other.im,
        }
    }
}

impl Mul<Real> for Phasor {
    type Output = Self;
    fn mul(self, factor: Real) -> Self {
        Self {
            re: self.re * factor,
            im: self.im * factor,
        }
    }
}

impl Mul<Complex64> for Phasor {
    type Output = Self;
    fn mul(self, z: Complex64) -> Self {
        Self {
            re: self.re * z.re - self.im * z.im,
            im: self.re * z.im + self.im * z.re,
        }
    }
}

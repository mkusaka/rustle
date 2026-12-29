// Shared conversions only. The upstream inverse slice conversion is
// intentionally absent because it interferes with type inference.
#[stable(feature = "more_from_nonzero", since = "1.101.0")]
impl<'a, T: ZeroablePrimitive> From<&'a NonZero<T>> for &'a T {
    #[inline]
    fn from(value: &'a NonZero<T>) -> Self {
        // SAFETY: NonZero is transparent and every nonzero T is a valid T.
        unsafe { &*ptr::from_ref(value).cast::<T>() }
    }
}

// Concrete reference impls avoid overlap with the blanket TryFrom impl.
macro_rules! nonzero_ref_conversions {
    ($($ty:ty),*) => {$(
        #[stable(feature = "more_from_nonzero", since = "1.101.0")]
        impl<'a> TryFrom<&'a $ty> for &'a NonZero<$ty> {
            type Error = TryFromIntError;

            #[inline]
            fn try_from(value: &'a $ty) -> Result<Self, Self::Error> {
                NonZero::new(*value).ok_or(TryFromIntError(IntErrorKind::Zero))?;
                // SAFETY: The primitive is nonzero and immutably borrowed.
                unsafe { Ok(&*ptr::from_ref(value).cast::<NonZero<$ty>>()) }
            }
        }
    )*};
}
nonzero_ref_conversions!(u8, u16, u32, u64, u128, usize, i8, i16, i32, i64, i128, isize, char);

#[stable(feature = "more_from_nonzero", since = "1.101.0")]
impl<'a, T: ZeroablePrimitive> TryFrom<&'a [T]> for &'a [NonZero<T>] {
    type Error = TryFromIntError;

    #[inline]
    fn try_from(values: &'a [T]) -> Result<Self, Self::Error> {
        if values.iter().any(|&x| NonZero::new(x).is_none()) {
            return Err(TryFromIntError(IntErrorKind::Zero));
        }
        // SAFETY: Each primitive was checked above. NonZero is transparent,
        // so the slice keeps the same alignment, element count and lifetime.
        unsafe { Ok(crate::slice::from_raw_parts(values.as_ptr().cast(), values.len())) }
    }
}

#[stable(feature = "more_from_nonzero", since = "1.101.0")]
impl<T: ZeroablePrimitive, const N: usize> From<[NonZero<T>; N]> for [T; N] {
    #[inline]
    fn from(values: [NonZero<T>; N]) -> Self {
        values.map(NonZero::get)
    }
}

#[stable(feature = "more_from_nonzero", since = "1.101.0")]
impl<T: ZeroablePrimitive, const N: usize> TryFrom<[T; N]> for [NonZero<T>; N] {
    type Error = TryFromIntError;

    #[inline]
    fn try_from(values: [T; N]) -> Result<Self, Self::Error> {
        let checked: &[NonZero<T>] = values.as_slice().try_into()?;
        Ok(crate::array::from_fn(|index| checked[index]))
    }
}

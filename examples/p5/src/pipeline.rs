//! Two monomorphizations select distinct byte masks and trait methods.
struct Input {
    value: u8,
    threshold: u8,
}

#[inline(never)]
fn choose(input: Input) -> u8 {
    if input.value > input.threshold {
        input.value ^ 3
    } else {
        input.value
    }
}

trait Mask {
    fn apply(x: u8) -> u8;
}

impl Mask for u8 {
    #[inline(never)]
    fn apply(x: u8) -> u8 {
        x ^ 1
    }
}

impl Mask for u16 {
    #[inline(never)]
    fn apply(x: u8) -> u8 {
        x ^ 2
    }
}

#[inline(never)]
fn by_size<T>(x: u8) -> u8 {
    x ^ const { core::mem::size_of::<T>() as u8 }
}

#[inline(never)]
fn by_method<T: Mask>(x: u8) -> u8 {
    T::apply(x)
}

pub fn run(value: u8) -> u8 {
    let chosen = choose(Input {
        value,
        threshold: 9,
    });
    let masked = by_size::<u8>(by_size::<u16>(chosen));
    by_method::<u8>(by_method::<u16>(masked))
}

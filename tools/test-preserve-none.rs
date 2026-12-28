#![feature(rust_preserve_none_cc)]

pub type Callback =
    extern "rust-preserve-none" fn(u64, u64, u64, u64, u64, u64, u64, u64) -> [u64; 4];

#[cfg(provider)]
#[inline(never)]
pub extern "rust-preserve-none" fn fold(
    a: u64,
    b: u64,
    c: u64,
    d: u64,
    e: u64,
    f: u64,
    g: u64,
    h: u64,
) -> [u64; 4] {
    [a + h, b * g, c ^ f, d - e]
}

#[cfg(provider)]
#[inline(never)]
pub fn callback() -> Callback {
    fold
}

#[cfg(not(provider))]
fn main() {
    let callback: Callback = std::hint::black_box(provider::callback());
    assert_eq!(callback(1, 2, 3, 9, 5, 6, 7, 8), [9, 14, 5, 4]);
    assert_eq!(provider::fold(1, 2, 3, 9, 5, 6, 7, 8), [9, 14, 5, 4]);
}

//! Exercise both opaque scalar loads and escaped aggregate values.
use std::hint::black_box;

#[unsafe(no_mangle)]
#[inline(never)]
fn opaque_difference(x: u64) -> u64 {
    black_box(x) ^ x
}

#[unsafe(no_mangle)]
#[inline(never)]
fn opaque_pointer(p: &u32) -> bool {
    std::ptr::eq(black_box(p), p)
}

#[derive(Debug, PartialEq, Eq)]
#[repr(C)]
struct Padded(u8, u64);

fn main() {
    assert_eq!(opaque_difference(u64::MAX), 0);
    assert!(opaque_pointer(&42));
    assert!(!black_box(false));
    assert_eq!(black_box('語'), '語');
    assert_eq!(black_box(i8::MIN), i8::MIN);
    assert_eq!(black_box(u16::MAX), u16::MAX);
    assert_eq!(black_box(0xfeed1234u32), 0xfeed1234);
    assert_eq!(black_box(i128::MIN), i128::MIN);
    assert_eq!(black_box(-0.0f64).to_bits(), 1 << 63);
    let bits = 0xffc01234;
    assert_eq!(black_box(f32::from_bits(bits)).to_bits(), bits);
    assert_eq!(black_box(Padded(1, 2)), Padded(1, 2));
    let mut value = String::from("rust");
    black_box(&mut value).push_str("le");
    assert_eq!(black_box(value), "rustle");
    black_box(());
}

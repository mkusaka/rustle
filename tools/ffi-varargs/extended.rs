// C's long double uses x87 extended precision on Linux x86-64. The
// target-specific Rust type exposes ten data bytes; ignore ABI padding.
use std::arch::x86_64::x87_f80;

#[repr(transparent)]
struct Extended(x87_f80);

#[repr(C)]
struct Wrapped {
    x: Extended,
}

#[repr(C)]
struct Half {
    x: f16,
}

#[repr(C)]
struct Quad {
    x: f128,
}

unsafe extern "C" {
    fn c_odd(a: Odd<3>, b: Odd<11>, c: Odd<19>) -> Odd<11>;
    fn call_va128() -> i32;
    fn check_va128(tag: u64, ...) -> i32;
    fn c_flip(x: u16) -> u16;
    fn ext_roundtrip(x: Extended) -> Extended;
    fn ext_add(n: u64, ...) -> Extended;
    fn ext_total(x: f16, y: f128) -> f128;
}

#[unsafe(no_mangle)]
extern "C" fn rust_extended(x: Extended) -> Extended {
    unsafe { ext_add(1, x) }
}

#[unsafe(no_mangle)]
extern "C" fn rust_wrapped(value: Wrapped) -> Wrapped {
    value
}

#[unsafe(no_mangle)]
extern "C" fn rust_half(h: Half) -> Half {
    Half { x: h.x + 0.25 }
}

#[unsafe(no_mangle)]
extern "C" fn rust_quad(q: Quad) -> Quad {
    Quad { x: q.x + 0.5 }
}

pub(super) fn check() {
    assert_eq!(unsafe { call_va128() }, 1);
    let got = unsafe {
        check_va128(
            7,
            wide(1),
            -(wide(2) as i128),
            wide(3),
            4u64,
            5u64,
            1f128,
            2f128,
            3f128,
            4f128,
            5f128,
            6f128,
            7f128,
            8f128,
            9f128,
            10u64,
        )
    };
    assert_eq!(got, 1);
    let odd = unsafe { c_odd(Odd([7; 3]), Odd([17; 11]), Odd([29; 19])) };
    assert_eq!(odd.0, [7, 17, 29, 0, 0, 0, 0, 0, 0, 17, 29]);
    for bits in [0x3f80, 0x4000, 0x7fc1, 0x8000, 0x0001] {
        assert_eq!(unsafe { c_flip(bits) }, bits ^ 0x8000);
    }
    assert_eq!(f32::from(core::num::f16b::from_bits(0x3f80)), 1.0);
    let one = x87_f80::from_ne_bytes([0, 0, 0, 0, 0, 0, 0, 0x80, 0xff, 0x3f]);
    let four = [0, 0, 0, 0, 0, 0, 0, 0x80, 1, 0x40];
    // More calls than there are x87 slots catch an unbalanced return.
    for _ in 0..32 {
        let value = unsafe { ext_roundtrip(Extended(one)) };
        assert_eq!(value.0.to_ne_bytes(), four);
    }
    assert_eq!(unsafe { ext_total(1., 2.) }, 3.75);
}

#[repr(C)]
struct Brain {
    bits: core::num::f16b,
}

#[unsafe(no_mangle)]
extern "C" fn rust_flip(value: core::num::f16b) -> Brain {
    Brain {
        bits: core::num::f16b::from_bits(value.to_bits() ^ 0x8000),
    }
}

// Three bytes use part of one register, eleven use part of a second,
// and nineteen occupy three stack words.
#[repr(C)]
struct Odd<const N: usize>([u8; N]);

#[unsafe(no_mangle)]
extern "C" fn rust_three(a: Odd<3>, b: Odd<11>, c: Odd<19>) -> Odd<3> {
    Odd([a.0[2], b.0[10], c.0[18]])
}

fn wide(n: u128) -> u128 {
    (n << 96) + n
}

// Two integer pairs start at odd GP slots. The third cannot fit before
// R9, which the following u64 can still use. Both banks then spill at
// misaligned cursors and must skip a word before each 128-bit value.
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_va128(tag: u64, q: f128, mut args: ...) -> i32 {
    let mut valid = tag == 7 && q == 3.0;
    unsafe {
        valid &= args.next_arg::<u128>() == wide(1);
        valid &= args.next_arg::<i128>() == -(wide(2) as i128);
        valid &= args.next_arg::<u128>() == wide(3);
        valid &= args.next_arg::<u64>() == 4;
        valid &= args.next_arg::<u64>() == 5;
        valid &= args.next_arg::<u128>() == wide(6);
        valid &= args.next_arg::<u64>() == 7;
        for n in 1..=9 {
            valid &= args.next_arg::<f128>() == n as f128;
        }
        valid &= args.next_arg::<u64>() == 10;
    }
    i32::from(valid)
}

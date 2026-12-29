use std::arch::asm;

#[unsafe(no_mangle)]
#[inline(never)]
pub fn switch_byte(x: i8) -> u32 {
    match x {
        -128 => 29,
        -3 => 13,
        -2 => 41,
        -1 => 7,
        0 => 67,
        1 => 8,
        2 => 11,
        3 => 43,
        4 => 10,
        5 => 16,
        6 => 17,
        7 => 6,
        8 => 88,
        127 => 90,
        _ => 0,
    }
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn switch_asm(x: u32) -> u32 {
    unsafe {
        asm!(
            "cmp {x:e}, 1", "je {a}",
            "cmp {x:e}, 2", "je {b}",
            "cmp {x:e}, 3", "je {c}",
            "cmp {x:e}, 4", "je {d}",
            x = in(reg) x,
            a = label { return 23; },
            b = label { return 19; },
            c = label { return 51; },
            d = label { return 22; },
            options(nostack),
        );
    }
    3
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn switch_wide(x: u128) -> u32 {
    match x {
        0 => 3,
        1 => 11,
        0x8000_0000_0000_0000 => 49,
        0xffff_ffff_ffff_ffff => 5,
        0x1_0000_0000_0000_0000 => 6,
        0x1_0000_0000_0000_0001 => 10,
        0x8000_0000_0000_0000_0000_0000_0000_0001 => 42,
        u128::MAX => 57,
        _ => 97,
    }
}

fn main() {
    let mut bytes = [0; 256];
    bytes[128] = 29;
    bytes[253..].copy_from_slice(&[13, 41, 7]);
    bytes[..9].copy_from_slice(&[67, 8, 11, 43, 10, 16, 17, 6, 88]);
    bytes[127] = 90;
    for (i, expected) in bytes.into_iter().enumerate() {
        assert_eq!(switch_byte(i as i8), expected);
    }
    for (x, expected) in [3, 23, 19, 51, 22, 3].into_iter().enumerate() {
        assert_eq!(switch_asm(x as u32), expected);
    }
    for (x, expected) in [
        (0, 3),
        (1, 11),
        (2, 97),
        (1 << 63, 49),
        ((1 << 64) - 1, 5),
        (1 << 64, 6),
        ((1 << 64) + 1, 10),
        ((1 << 64) + 2, 97),
        (1 << 127, 97),
        ((1 << 127) + 1, 42),
        (u128::MAX, 57),
    ] {
        assert_eq!(switch_wide(x), expected);
    }
}

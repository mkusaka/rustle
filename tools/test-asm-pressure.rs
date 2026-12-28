//! Exercise constrained registers that overlap previously allocated operands.
use std::arch::asm;

fn main() {
    // Pairing AH with SIL or DIL would need a REX prefix, which
    // makes the high byte unavailable to this instruction.
    let high: u8;
    unsafe {
        asm!(
            "mov {out}, {value:h}",
            out = out(reg_byte) high, value = in(reg_abcd) 0x1234_u64,
            options(nostack, preserves_flags),
        );
    }
    assert_eq!(high, 0x12);

    let (a, b, c, d): (u64, u64, u64, u64);
    let (byte, total): (u8, u64);
    unsafe {
        asm!(
            "mov {}, 1", "mov {}, 2", "mov {}, 3", "mov {}, 4",
            out(reg) a, out(reg_abcd) b, out(reg_abcd) c, out(reg_abcd) d,
            options(nostack),
        );
        asm!(
            "mov {byte}, 7",
            "mov rsi, {a}",
            "add rsi, {b}",
            "add rsi, {c}",
            byte = out(reg_byte) byte,
            a = in(reg_abcd) a, b = in(reg_abcd) b, c = in(reg_abcd) c, out("rsi") total,
            options(nostack),
        );
    }
    assert_eq!((a, b, c, d), (1, 2, 3, 4));
    assert_eq!((byte, total), (7, 6));
}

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

    // Reserving AX, CX and DX for scratch outputs would force SIL
    // for the byte and BH for the input, an unencodable combination.
    let (x, y, z, upper): (u64, u64, u64, u8);
    unsafe {
        asm!(
            "mov {}, 1", "mov {}, 2", "mov {}, 3", "mov {}, {:h}",
            out(reg) x, out(reg) y, out(reg) z, out(reg_byte) upper,
            in(reg_abcd) 0xabcd_u64,
            options(nomem, nostack, preserves_flags),
        );
    }
    assert_eq!((x, y, z, upper), (1, 2, 3, 0xab));

    // The low byte of a full register has the same restriction. Keep
    // the upper bytes defined and exercise the other non-REX widths.
    let (i, j, k, low): (u64, u64, u64, u64);
    unsafe {
        asm!(
            "mov {0}, 1", "mov {1}, 2", "mov {2}, 3",
            "mov {3}, 256", "mov {3:l}, {4:h}",
            out(reg) i, out(reg) j, out(reg) k, out(reg) low,
            in(reg_abcd) 0x7856_u64,
            options(nomem, nostack, preserves_flags),
        );
    }
    assert_eq!((i, j, k, low), (1, 2, 3, 0x178));
    let extended: u64;
    unsafe {
        asm!(
            "movzx {0:e}, {1:h}", "movzx {0:x}, {1:h}",
            out(reg) extended, in(reg_abcd) 0x9abc_u64,
            options(nomem, nostack, preserves_flags),
        );
    }
    assert_eq!(extended, 0x9a);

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

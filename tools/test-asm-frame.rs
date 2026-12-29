//! Check register reads against an independent leaf that sees the same caller.
use std::arch::{asm, global_asm};

#[repr(C)]
struct Frame {
    fp: usize,
    sp: usize,
}

global_asm!(
    ".text",
    ".globl caller_regs",
    "caller_regs:",
    "mov rax, rbp",
    "lea rdx, [rsp+8]",
    "ret",
);

unsafe extern "C" {
    fn caller_regs() -> Frame;
}

#[inline(never)]
fn verify() {
    let (fp, sp, att_fp, att_sp, wrapped, extra): (usize, usize, usize, usize, usize, usize);
    let (i_fp, i_sp, rev_fp, rev_sp): (usize, usize, usize, usize);
    let (a_fp, a_sp, rev_a_fp, rev_a_sp): (usize, usize, usize, usize);
    let (kept_fp, overwritten): (usize, usize);
    let expected;
    unsafe {
        expected = caller_regs();
        asm!("mov {}, rbp", out(reg) fp, options(nomem, nostack));
        asm!("mov {0:r}, rsp", lateout(reg) sp, options(nomem, nostack, preserves_flags));
        asm!("movq %rbp, {}", out(reg) att_fp, options(att_syntax, nomem, nostack));
        asm!("mov %rsp, {}", out(reg) att_sp, options(att_syntax, nomem, nostack));
        asm!("mov {}, rbp", "mov {}, rsp", out(reg) i_fp, out(reg) i_sp,
             options(nomem, nostack, preserves_flags));
        asm!("mov {1:r}, rsp\nmov {0}, rbp", out(reg) rev_fp, out(reg) rev_sp,
             options(nomem, nostack));
        asm!("movq %rbp, {1:r}", "movq %rsp, {0}", lateout(reg) a_sp, lateout(reg) a_fp,
             options(att_syntax, nomem, nostack, preserves_flags));
        asm!("movq %rsp, {}; mov %rbp, {}", out(reg) rev_a_sp, out(reg) rev_a_fp,
             options(att_syntax, nomem, nostack));
        // A matching prefix cannot justify discarding later instructions.
        asm!("mov {0}, rbp", "mov {1}, rsp", "mov {1}, 73",
             out(reg) kept_fp, out(reg) overwritten, options(nomem, nostack));
        // Multi-instruction bodies must keep all operations and see caller RBP.
        asm!("mov {}, rbp", "add {}, 7", out(reg) wrapped, inout(reg) 3usize => extra);
    }
    assert_eq!(fp, expected.fp);
    assert_eq!(sp, expected.sp);
    assert_eq!(att_fp, expected.fp);
    assert_eq!(att_sp, expected.sp);
    for pair in [(i_fp, i_sp), (rev_fp, rev_sp), (a_fp, a_sp), (rev_a_fp, rev_a_sp)] {
        assert_eq!(pair, (expected.fp, expected.sp));
    }
    assert_eq!((kept_fp, overwritten), (expected.fp, 73));
    assert_eq!(wrapped, expected.fp);
    assert_eq!(extra, 10);
}

fn main() {
    verify();
}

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
    let expected;
    unsafe {
        expected = caller_regs();
        asm!("mov {}, rbp", out(reg) fp, options(nomem, nostack));
        asm!("mov {0:r}, rsp", lateout(reg) sp, options(nomem, nostack, preserves_flags));
        asm!("movq %rbp, {}", out(reg) att_fp, options(att_syntax, nomem, nostack));
        asm!("mov %rsp, {}", out(reg) att_sp, options(att_syntax, nomem, nostack));
        // Multi-instruction bodies must keep all operations and see caller RBP.
        asm!("mov {}, rbp", "add {}, 7", out(reg) wrapped, inout(reg) 3usize => extra);
    }
    assert_eq!(fp, expected.fp);
    assert_eq!(sp, expected.sp);
    assert_eq!(att_fp, expected.fp);
    assert_eq!(att_sp, expected.sp);
    assert_eq!(wrapped, expected.fp);
    assert_eq!(extra, 10);
}

fn main() {
    verify();
}

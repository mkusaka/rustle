//! Exercise all wrapper exits including the scratch register used for dispatch.
use std::arch::asm;

#[inline(never)]
fn branch(n: usize) -> usize {
    let result;
    unsafe {
        #[cfg(target_arch = "s390x")]
        asm!(
            "ltgr %r7, %r7", "jz {zero}", "j {other}",
            zero = label { result = 71; },
            other = label { result = 72; },
            in("r7") n, options(noreturn, nostack),
        );
        #[cfg(target_arch = "aarch64")]
        asm!(
            "cbz x20, {zero}", "b {other}",
            zero = label { result = 71; },
            other = label { result = 72; },
            in("x20") n, options(noreturn, nostack, preserves_flags),
        );
        #[cfg(target_arch = "riscv64")]
        asm!(
            "beqz s2, {zero}", "j {other}",
            zero = label { result = 71; },
            other = label { result = 72; },
            in("s2") n, options(noreturn, nostack),
        );
    }
    result
}

#[inline(never)]
fn select(n: usize) -> usize {
    unsafe {
        #[cfg(target_arch = "s390x")]
        asm!(
            "ltgr %r0, %r0", "jz {zero}", "cghi %r0, 1", "je {one}",
            zero = label { return 3; },
            one = label { return 9; },
            in("r0") n, options(nostack),
        );
        #[cfg(target_arch = "aarch64")]
        asm!(
            "cbz x16, {zero}", "cmp x16, #1", "b.eq {one}",
            zero = label { return 3; },
            one = label { return 9; },
            in("x16") n, options(nostack),
        );
        #[cfg(target_arch = "riscv64")]
        asm!(
            "beqz t0, {zero}", "bltu t0, {two}, {one}",
            two = in(reg) 2usize,
            zero = label { return 3; },
            one = label { return 9; },
            in("t0") n, options(nostack),
        );
    }
    27
}

fn main() {
    for n in 0..32 {
        assert_eq!(branch(n), if n == 0 { 71 } else { 72 });
        assert_eq!(
            select(n),
            if n == 0 {
                3
            } else if n == 1 {
                9
            } else {
                27
            }
        );
    }
}

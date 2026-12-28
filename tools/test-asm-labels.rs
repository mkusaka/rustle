//! Exercise conditional and non-fallthrough asm targets on Linux x86-64.
use std::arch::asm;

#[inline(never)]
fn classify(n: usize) -> usize {
    unsafe {
        asm!(
            "cmp {n}, 1", "je {one}",
            "cmp {n}, 2", "je {two}",
            "cmp {n}, 3", "je {three}",
            n = in(reg) n,
            one = label { return 10 + n; },
            two = label { return 20 + n; },
            three = label { return 30 + n; },
            options(nostack),
        );
    }
    40 + n
}

#[inline(never)]
fn branch_only(n: usize) -> usize {
    let result;
    // With noreturn, target 0 is a label instead of the fallthrough.
    // R12 must still be restored on both branches.
    unsafe {
        asm!(
            "testq %r12, %r12", "jz {zero}", "jmp {other}",
            zero = label { result = 71; },
            other = label { result = 72; },
            in("r12") n,
            options(att_syntax, noreturn),
        );
    }
    result
}

#[inline(never)]
fn single_target() -> usize {
    let result;
    unsafe {
        asm!("jmp {}", label { result = 99; }, options(noreturn, nostack, preserves_flags));
    }
    result
}

#[inline(never)]
fn indirect(n: usize) -> usize {
    let result;
    // Use label addresses in an indirect jump. All scratch registers are
    // declared clobbered and the target index occupies no scratch register.
    unsafe {
        asm!(
            "lea r11, [rip + {nonzero}]",
            "lea r10, [rip + {zero}]",
            "test r12, r12", "cmovz r11, r10", "jmp r11",
            nonzero = label { result = 123; },
            zero = label { result = 456; },
            in("r12") n, clobber_abi("C"), options(noreturn, nostack),
        );
    }
    result
}

fn main() {
    for (n, expected) in [40, 11, 22, 33, 44].into_iter().enumerate() {
        assert_eq!(classify(n), expected);
        assert_eq!(indirect(n), if n == 0 { 456 } else { 123 });
        assert_eq!(branch_only(n), if n == 0 { 71 } else { 72 });
    }
    assert_eq!(single_target(), 99);
}

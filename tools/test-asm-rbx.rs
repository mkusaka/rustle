//! Saturate reg_abcd and verify values, label exits, and the SysV caller state.
use std::arch::{asm, naked_asm};

#[inline(never)]
extern "C" fn four(mut a: u64) -> u64 {
    let (mut b, mut c, mut d) = (2_u64, 3_u64, 4_u64);
    unsafe {
        asm!(
            "add {a}, 1", "add {b}, 2", "add {c}, 3", "add {d}, 4",
            a = inout(reg_abcd) a, b = inout(reg_abcd) b,
            c = inout(reg_abcd) c, d = inout(reg_abcd) d,
            options(nostack),
        );
    }
    a | b << 8 | c << 16 | d << 24
}

// Save and restore each register used by the harness, align RSP for the
// nested call, and return a sentinel if any callee-saved value changed.
#[unsafe(naked)]
extern "C" fn checked(x: u64) -> u64 {
    naked_asm!(
        "push rbx", "push rbp", "push r12",
        "mov rbx, 0x12345678", "mov rbp, rsp", "mov r12, 0x76543210",
        "call {four}",
        "cmp rbx, 0x12345678", "jne 2f",
        "cmp rbp, rsp", "jne 2f",
        "cmp r12, 0x76543210", "je 3f",
        "2: xor eax, eax",
        "3: pop r12", "pop rbp", "pop rbx", "ret",
        four = sym four,
    );
}

#[inline(never)]
fn branch(n: u64) -> bool {
    unsafe {
        asm!(
            "cmp {a}, {b}", "jne {no}", "cmp {c}, {d}", "jne {no}",
            a = in(reg_abcd) 1_u64, b = in(reg_abcd) 1_u64,
            c = in(reg_abcd) n, d = in(reg_abcd) 2_u64,
            no = label { return false; },
            options(nostack),
        );
    }
    true
}

#[unsafe(naked)]
extern "C" fn entry_alignment() -> usize {
    naked_asm!("mov rax, rsp", "and eax, 15", "ret");
}

#[inline(never)]
fn nested_call() -> usize {
    let alignment;
    unsafe {
        asm!(
            "/* {a} {b} {c} {d} */", "call {check}",
            a = in(reg_abcd) 1_u64, b = in(reg_abcd) 2_u64,
            c = in(reg_abcd) 3_u64, d = in(reg_abcd) 4_u64,
            check = sym entry_alignment, lateout("rax") alignment,
            clobber_abi("C"),
        );
    }
    alignment
}

fn main() {
    assert_eq!(nested_call(), 8);
    assert_eq!(checked(1), 0x0806_0402);
    assert_eq!(checked(9), 0x0806_040a);
    assert!(branch(2));
    assert!(!branch(3));
}

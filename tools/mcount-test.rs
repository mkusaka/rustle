//! Ensure profiling preserves the arguments in integer and floating-point registers.
#![feature(instrument_fn)]

use std::hint::black_box;

#[inline(never)]
#[unsafe(no_mangle)]
pub extern "C" fn profiled(x: u64, y: f64) -> u64 {
    black_box(x).wrapping_add(y as u64)
}

#[inline(never)]
#[unsafe(no_mangle)]
#[instrument_fn = "on"]
pub extern "C" fn opted_in(x: u64) -> u64 {
    black_box(x).wrapping_add(1)
}

#[inline(never)]
#[unsafe(no_mangle)]
#[instrument_fn = "off"]
pub extern "C" fn opted_out(x: u64) -> u64 {
    black_box(x).wrapping_add(2)
}

#[unsafe(naked)]
#[unsafe(no_mangle)]
pub extern "C" fn untouched(x: u64) -> u64 {
    #[cfg(target_arch = "x86_64")]
    core::arch::naked_asm!("lea rax, [rdi + 3]", "ret");
    #[cfg(target_arch = "aarch64")]
    core::arch::naked_asm!("add x0, x0, #3", "ret");
    #[cfg(target_arch = "riscv64")]
    core::arch::naked_asm!("addi a0, a0, 3", "ret");
}

#[cfg_attr(musl_mcount, unsafe(export_name = "mcount_driver"))]
#[cfg_attr(musl_mcount, inline(never))]
fn main() {
    let mut sum = 0;
    for n in 0..37 {
        sum += untouched(opted_out(opted_in(profiled(n, black_box(3.0)))));
    }
    assert_eq!(sum, 999);
    #[cfg(musl_mcount)]
    unsafe {
        unsafe extern "C" {
            fn dump_mcount();
        }
        dump_mcount();
    }
}

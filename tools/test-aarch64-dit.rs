// Match the scoped assembly used by constant_time_eq on AArch64.
use std::arch::asm;

#[inline(never)]
fn read() -> u64 {
    let value: u64;
    unsafe {
        asm!(".arch_extension dit", "mrs {value}, dit", ".arch_extension nodit",
             value = out(reg) value, options(nostack, nomem, preserves_flags));
    }
    value
}

#[inline(never)]
fn restore(value: u64) {
    unsafe {
        asm!(".arch_extension dit", "msr dit, {value}", ".arch_extension nodit",
             value = in(reg) value, options(nostack, preserves_flags));
    }
}

fn main() {
    if std::arch::is_aarch64_feature_detected!("dit") {
        let original = read();
        unsafe {
            asm!(".arch_extension dit", "msr dit, #1", ".arch_extension nodit",
                 options(nostack, preserves_flags));
        }
        let enabled = read();
        restore(original);
        assert_eq!(enabled & (1 << 24), 1 << 24);
        assert_eq!(read(), original);
    }
}

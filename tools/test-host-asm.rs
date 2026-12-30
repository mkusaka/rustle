extern "C" fn answer() -> usize {
    42
}
extern "C" fn next(n: usize) -> usize {
    n + 1
}
#[cfg(target_arch = "aarch64")]
std::arch::global_asm!(".global rustle_probe", "rustle_probe:", "b {}", sym answer);
#[cfg(target_arch = "x86_64")]
std::arch::global_asm!(".global rustle_probe", "rustle_probe:", "jmp {}", sym answer);
unsafe extern "C" {
    fn rustle_probe() -> usize;
}
fn main() {
    unsafe {
        let f: extern "C" fn(usize) -> usize;
        #[cfg(target_arch = "aarch64")]
        std::arch::asm!("adrp {0}, {1}", "add {0}, {0}, :lo12:{1}", out(reg) f, sym next);
        #[cfg(target_arch = "x86_64")]
        std::arch::asm!("lea {}, [rip + {}]", out(reg) f, sym next);
        assert_eq!(f(41), 42);
        assert_eq!(rustle_probe(), 42);
    }
    std::panic::set_hook(Box::new(|_| {}));
    assert!(std::panic::catch_unwind(|| panic!()).is_err());
}

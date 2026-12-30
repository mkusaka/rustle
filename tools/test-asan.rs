#![feature(cfg_sanitize, sanitize)]
#[cfg(not(sanitize = "address"))]
compile_error!("missing cfg");
unsafe extern "C" {
    fn __asan_poison_memory_region(p: *const u64, size: usize);
    fn __asan_unpoison_memory_region(p: *const u64, size: usize);
}
#[inline(never)]
fn load(p: &[u64; 2]) -> u64 {
    p[1]
}
#[inline(never)]
fn store(p: &mut [u64; 2]) {
    p[1] = 42;
}
#[inline(never)]
#[sanitize(address = "off")]
fn exempt(p: &[u64; 2]) -> u64 {
    p[1]
}
#[inline(never)]
fn bits(x: f32) -> u32 {
    x.to_bits()
}
fn main() {
    assert_eq!(bits(std::hint::black_box(-0.0)), 0x8000_0000);
    let arg = std::env::args().nth(1);
    let mut data = Box::new(std::hint::black_box([7u64, 9]));
    let p = data.as_ptr().wrapping_add(1);
    assert_eq!(load(&data), 9);
    store(&mut data);
    unsafe { __asan_poison_memory_region(p, 8) };
    assert_eq!(exempt(&data), 42);
    match arg.as_deref() {
        Some("read") => {
            std::hint::black_box(load(&data));
        }
        Some("write") => store(&mut data),
        _ => {}
    }
    unsafe { __asan_unpoison_memory_region(p, 8) };
    assert_eq!(load(&data), 42);
}

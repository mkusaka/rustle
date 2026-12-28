#![no_std]
#![no_main]

#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    loop {}
}

#[inline(never)]
pub fn choose(x: u8) -> u8 {
    if x > 9 {
        x ^ 3
    } else {
        x
    }
}

pub fn entry() -> u8 {
    choose(41)
}

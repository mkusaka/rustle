#![no_std]
#![no_main]

mod pipeline;

#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    loop {}
}

pub fn entry() -> u8 {
    pipeline::run(41)
}

#![no_std]
#![no_main]

#[path = "../src/pipeline.rs"]
mod pipeline;

#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    loop {}
}

// Each XOR is zero exactly when its result matches the expected byte.
pub fn entry() -> u8 {
    (pipeline::run(41) ^ 42) | (pipeline::run(9) ^ 9)
}

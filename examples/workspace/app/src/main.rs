#![no_std]
#![no_main]

const _: &str = env!("HOST_BUILD_OK");

#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    loop {}
}

pub fn entry() -> u8 {
    middle::dispatch(rustle_macro::input!())
}

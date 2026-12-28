#![no_std]

#[inline(never)]
pub fn dispatch(x: u8) -> u8 {
    leaf::choose(x)
}

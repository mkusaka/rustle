#![no_std]

pub type Byte = u8;

#[inline(never)]
pub fn choose(x: Byte) -> Byte {
    if x > 9 {
        x ^ if cfg!(feature = "alternate") { 1 } else { 3 }
    } else {
        x
    }
}

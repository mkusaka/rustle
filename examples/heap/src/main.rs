#![no_main]

// Each allocation is owned and dropped in one function. Only scalar values
// cross call boundaries.
#[inline(never)]
fn update(initial: u8) -> u8 {
    let mut byte = Box::new(initial);
    *byte = byte.wrapping_add(1);
    *byte
}

#[inline(never)]
fn fold(a: u8, b: u8) -> u8 {
    let mut data = Box::new([a, b]);
    data[0] ^= data[1];
    data[0]
}

#[inline(never)]
fn collect(a: u8, b: u8) -> u8 {
    let first = Box::new(a);
    let mut bytes = Vec::new();
    bytes.push(*first);
    drop(first);
    // The next push reuses the released slot while bytes[0] stays live.
    bytes.push(b);
    bytes[1] ^= 1;
    bytes[0] ^ bytes[1]
}

pub fn entry() -> u8 {
    collect(fold(update(40), 1), 3)
}

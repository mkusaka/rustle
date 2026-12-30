// A lookup must retain its bounds check, while mutable and observable copies
// must keep their independent storage.
const TABLE: [u8; 256] = {
    let mut bytes = [0; 256];
    let mut i = 0;
    while i < bytes.len() {
        bytes[i] = (i as u8).wrapping_mul(13);
        i += 1;
    }
    bytes
};

#[unsafe(no_mangle)]
#[inline(never)]
pub fn lookup(i: usize) -> u8 {
    TABLE[i]
}

#[inline(never)]
fn change(table: &mut [u8; 256], i: usize) {
    table[i] ^= 31;
}

#[inline(never)]
fn independent(i: usize) -> (u8, u8, u8) {
    let mut left = TABLE;
    let mut right = TABLE;
    change(&mut left, i);
    let raw = std::hint::black_box(&raw mut right[i]);
    // SAFETY: the pointer comes from this live, uniquely accessed local.
    unsafe { *raw ^= 127 };
    (left[i], right[i], TABLE[i])
}

#[inline(never)]
fn projected(i: usize) -> u8 {
    let mut a = TABLE;
    a[i] ^= 1;
    a[i]
}

#[inline(never)]
fn borrowed(i: usize) -> bool {
    let a = TABLE;
    let b = TABLE;
    let p = std::hint::black_box(&a[i]);
    let q = std::hint::black_box(&b[i]);
    !std::ptr::eq(p, q)
}

#[inline(never)]
fn reassigned(i: usize) -> u8 {
    let mut a = TABLE;
    if i % 2 == 1 {
        a = [15; 256];
    }
    a[i]
}

#[unsafe(no_mangle)]
#[inline(never)]
pub fn lookup_byte(i: u8) -> u8 {
    TABLE[usize::from(i)]
}

#[inline(never)]
fn short(i: u8) -> u8 {
    [3; 255][usize::from(i)]
}

#[inline(never)]
fn dynamic(i: u8, slice: &[u8]) -> u8 {
    slice[usize::from(i)]
}

#[inline(never)]
fn wide(i: u16) -> u8 {
    TABLE[usize::from(i)]
}

#[inline(never)]
fn signed(i: i8) -> u8 {
    TABLE[i as usize]
}

fn main() {
    for i in 0..256 {
        let v = (i as u8).wrapping_mul(13);
        assert_eq!(lookup(i), v);
        assert_eq!(lookup_byte(i as u8), v);
        assert_eq!(independent(i), (v ^ 31, v ^ 127, v));
        assert_eq!(projected(i), v ^ 1);
        assert!(borrowed(i));
        assert_eq!(reassigned(i), if i % 2 == 1 { 15 } else { v });
    }
    let result = match std::env::args().nth(1).as_deref() {
        Some("bounds") => lookup(256),
        Some("short") => short(255),
        Some("dynamic") => dynamic(255, std::hint::black_box(&TABLE[..255])),
        Some("wide") => wide(256),
        Some("signed") => signed(-1),
        _ => return,
    };
    std::hint::black_box(result);
}

use std::arch::x86_64::*;
use std::sync::atomic::{AtomicUsize, Ordering};

static CALLS: AtomicUsize = AtomicUsize::new(0);

// A name and a compatible vector signature alone must never imply identity.
#[inline(never)]
fn as_i8x16(input: __m128i) -> __m128i {
    CALLS.fetch_add(1, Ordering::Relaxed);
    unsafe { _mm_xor_si128(input, _mm_set1_epi8(-1)) }
}

#[unsafe(no_mangle)]
#[target_feature(enable = "sse2")]
fn view_mask(input: &[u8; 16], byte: u8) -> u32 {
    let value = unsafe { _mm_loadu_si128(input.as_ptr().cast()) };
    let equal = _mm_cmpeq_epi8(value, _mm_set1_epi8(byte as i8));
    _mm_movemask_epi8(as_i8x16(equal)) as u32
}

fn main() {
    let data = std::array::from_fn::<_, 256, _>(|i| ((i * 5) % 13 + 128) as u8);
    for (i, bytes) in data.windows(16).enumerate() {
        let byte = bytes[i % 16];
        let mut mask = 0;
        for (j, &b) in bytes.iter().enumerate() {
            mask |= u32::from(b != byte) << j;
        }
        assert_eq!(unsafe { view_mask(bytes.try_into().unwrap(), byte) }, mask);
        assert_eq!(CALLS.load(Ordering::Relaxed), i + 1);
    }
}

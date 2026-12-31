#![feature(f16, f128)]

use std::hint::black_box;
use std::ptr;

#[derive(Clone, Copy)]
#[repr(C, packed)]
struct Record {
    tag: u8,
    half: f16,
    narrow: f32,
    wide: f64,
    quad: f128,
    tail: [u8; 33],
}

#[repr(align(16))]
struct Buffer([u8; 1024]);

#[inline(never)]
fn record(skew: usize) {
    let mut buffer = Buffer([0x5a; 1024]);
    let tag = (skew as u8).wrapping_mul(7);
    let value = Record {
        tag,
        half: f16::from_bits(0x7c01 + skew as u16),
        narrow: f32::from_bits(0xff80_0001 + skew as u32),
        wide: f64::from_bits(0x8000_0000_0000_0000 + skew as u64),
        quad: f128::from_bits((0x7fff << 112) | 1 | ((skew as u128) << 80)),
        tail: [tag; 33],
    };
    let start = 16 + skew;
    let end = 256 + skew;
    let data = black_box(buffer.0.as_mut_ptr());
    unsafe {
        // Record is packed. Only its individual fields require unaligned
        // operations, even if the record itself is accessed as volatile.
        let src = data.add(start).cast::<Record>();
        let dst = data.add(end).cast::<Record>();
        ptr::write_volatile(src, black_box(value));
        let first = ptr::read_volatile(src);
        ptr::write_unaligned(dst, first);
        let second = ptr::read_unaligned(dst);
        assert_eq!(second.tag, tag);
        assert_eq!(second.half.to_bits(), value.half.to_bits());
        assert_eq!(second.narrow.to_bits(), value.narrow.to_bits());
        assert_eq!(second.wide.to_bits(), value.wide.to_bits());
        assert_eq!(second.quad.to_bits(), value.quad.to_bits());
        assert_eq!(second.tail, value.tail);
        let raw = ptr::addr_of_mut!((*dst).quad);
        ptr::write_unaligned(raw, black_box(value.quad));
        assert_eq!(ptr::read_unaligned(raw).to_bits(), value.quad.to_bits());
    }
    assert_eq!(&buffer.0[start..start + 64], &buffer.0[end..end + 64]);
    for i in [start - 1, start + 64, end - 1, end + 64] {
        assert_eq!(buffer.0[i], 0x5a);
    }
}

#[inline(never)]
fn transfer<const N: usize>(skew: usize) {
    let mut buffer = Buffer(std::array::from_fn(|i| (i * 29 + (i >> 8)) as u8));
    let mut expected = buffer.0;
    let src = 32 + skew;
    let dst = 512 + 15 - skew;
    let p = black_box(buffer.0.as_mut_ptr());
    unsafe { ptr::copy_nonoverlapping(p.add(src), p.add(dst), N) };
    for i in 0..N {
        expected[dst + i] = expected[src + i];
    }
    assert_eq!(buffer.0, expected);
    for (from, to) in [(src, src + 1), (src + 1, src), (src, src)] {
        let old = expected;
        unsafe { ptr::copy(p.add(from), p.add(to), N) };
        for i in 0..N {
            expected[to + i] = old[from + i];
        }
        assert_eq!(buffer.0, expected);
    }
    unsafe { ptr::write_bytes(p.add(dst), 0xa7, N) };
    for i in 0..N {
        expected[dst + i] = 0xa7;
    }
    assert_eq!(buffer.0, expected);
}

fn main() {
    for skew in 0..16 {
        record(skew);
        transfer::<0>(skew);
        transfer::<1>(skew);
        transfer::<3>(skew);
        transfer::<8>(skew);
        transfer::<17>(skew);
        transfer::<24>(skew);
        transfer::<31>(skew);
        transfer::<32>(skew);
        transfer::<33>(skew);
        transfer::<129>(skew);
        transfer::<257>(skew);
    }
    println!("16 packed records and 880 bulk transfers passed");
}

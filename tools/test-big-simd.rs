//! A page-aligned by-value argument shares the private adapter with SIMD lanes.
#![feature(repr_simd)]
#![cfg_attr(rustle_sender, feature(simd_ffi))]
#![cfg_attr(rustle_sender, allow(improper_ctypes))]
#![allow(internal_features, improper_ctypes_definitions)]

use std::hint::black_box;

#[repr(C, align(4096))]
struct Page(u8);

#[repr(simd)]
struct Three([u16; 3]);

#[repr(simd)]
struct Five([u8; 5]);

fn bytes(value: Five) -> [u8; 5] {
    // Read the five logical lanes, excluding the vector's padding.
    unsafe { std::ptr::from_ref(&value).cast::<[u8; 5]>().read() }
}

#[cfg(not(rustle_sender))]
#[cfg_attr(rustle_receiver, unsafe(no_mangle))]
#[inline(never)]
extern "C" fn hidden(page: Page) -> Five {
    Five([page.0, 11, 12, 13, 14])
}

#[cfg(not(rustle_sender))]
#[cfg_attr(rustle_receiver, unsafe(no_mangle))]
#[inline(never)]
extern "C" fn before(v: Three, page: Page) -> Five {
    let [x, y, z] = unsafe { std::ptr::from_ref(&v).cast::<[u16; 3]>().read() };
    Five([page.0, x as u8, y as u8, z as u8, 11])
}

#[cfg(not(rustle_sender))]
#[cfg_attr(rustle_receiver, unsafe(no_mangle))]
#[inline(never)]
extern "C" fn after(page: Page, v: Three) -> Five {
    let [x, y, z] = unsafe { std::ptr::from_ref(&v).cast::<[u16; 3]>().read() };
    Five([x as u8, y as u8, z as u8, page.0, 13])
}

#[cfg(rustle_sender)]
unsafe extern "C" {
    safe fn hidden(page: Page) -> Five;
    safe fn before(v: Three, page: Page) -> Five;
    safe fn after(page: Page, v: Three) -> Five;
}

fn main() {
    let x = black_box(42);
    assert_eq!(bytes(black_box(hidden)(Page(x))), [42, 11, 12, 13, 14]);
    let lanes = black_box([0x101, 0x222, 0x343]);
    assert_eq!(bytes(before(Three(lanes), Page(x))), [42, 1, 34, 67, 11]);
    assert_eq!(bytes(black_box(after)(Page(x), Three(lanes))), [1, 34, 67, 42, 13]);
}

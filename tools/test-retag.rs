#![cfg_attr(not(observer), no_std)]
#![feature(unsafe_pinned, link_llvm_intrinsics, unsized_fn_params, ptr_metadata)]
#![allow(internal_features)]

extern crate alloc;
use core::cell::UnsafeCell;
#[repr(C)]
pub struct Partial {
    prefix: u32,
    cell: UnsafeCell<u32>,
    tail: u64,
}
use alloc::boxed::Box;
use core::pin::UnsafePinned;
#[repr(C)]
pub struct Pinned {
    head: u64,
    field: UnsafePinned<u32>,
    other: u32,
}

#[cfg(not(observer))]
mod instrumented {
    use super::*;

    unsafe extern "llvm-intrinsic" {
        #[link_name = "llvm.launder.invariant.group.p0"]
        fn launder(x: &u64) -> &u64;
        #[link_name = "llvm.strip.invariant.group.p0"]
        fn strip(x: &u64) -> &u64;
    }

    #[unsafe(no_mangle)]
    pub extern "Rust" fn through_intrinsics(x: &u64) -> &u64 {
        unsafe { strip(launder(x)) }
    }

    #[unsafe(no_mangle)]
    pub extern "Rust" fn overwrite(x: &mut u64, y: u64) -> &mut u64 {
        *x = y;
        x
    }
    #[unsafe(no_mangle)]
    pub extern "Rust" fn inspect(x: &Partial) -> u64 {
        x.tail
    }
    #[unsafe(no_mangle)]
    pub extern "Rust" fn id(x: &u64) -> &u64 {
        x
    }
    #[unsafe(no_mangle)]
    pub extern "Rust" fn reref(x: &mut u64) -> &u64 {
        id(&*x)
    }
    #[unsafe(no_mangle)]
    pub extern "Rust" fn array(x: &[u64; 3]) -> u64 {
        let [a, b, c] = x;
        let vals = [a, b, c];
        core::hint::black_box(vals);
        *b
    }
    #[unsafe(no_mangle)]
    pub extern "Rust" fn opt(x: Option<&u64>) -> u64 {
        match x {
            Some(v) => *v,
            None => 0,
        }
    }

    #[unsafe(no_mangle)]
    pub extern "Rust" fn pin(x: &Pinned) -> u64 {
        x.head
    }
    #[unsafe(no_mangle)]
    pub extern "Rust" fn slice(x: &[u32]) -> usize {
        x.len()
    }
    #[unsafe(no_mangle)]
    pub extern "Rust" fn take_slice(x: [&'static u64]) -> usize {
        // By-value DST. Reading raw metadata creates no new reference.
        core::ptr::metadata(&raw const x)
    }
    #[unsafe(no_mangle)]
    pub extern "Rust" fn heap(x: Box<u64>) -> Box<u64> {
        x
    }
    #[unsafe(no_mangle)]
    pub extern "Rust" fn raw(x: *const u64) -> *const u64 {
        x
    }
    #[unsafe(no_mangle)]
    pub extern "Rust" fn borrowed_slot(x: &mut &u64, y: &'static u64) {
        *x = y;
    }
}

#[cfg(observer)]
mod runtime {
    use super::*;
    use core::sync::atomic::{AtomicBool, Ordering};
    static REG: AtomicBool = AtomicBool::new(false);
    static MEM: AtomicBool = AtomicBool::new(false);

    unsafe extern "Rust" {
        fn through_intrinsics(x: &u64) -> &u64;
        fn overwrite(x: &mut u64, y: u64) -> &mut u64;
        fn inspect(x: &Partial) -> u64;
        fn reref(x: &mut u64) -> &u64;
        fn array(x: &[u64; 3]) -> u64;
        fn opt(x: Option<&u64>) -> u64;
        fn pin(x: &Pinned) -> u64;
        fn slice(x: &[u32]) -> usize;
        fn take_slice(x: [&'static u64]) -> usize;
        fn heap(x: Box<u64>) -> Box<u64>;
        fn raw(x: *const u64) -> *const u64;
        fn borrowed_slot(x: &mut &u64, y: &'static u64);
    }

    fn record(n: usize, flags: u8, im: *const u64, pin: *const u64) {
        print!("{n}:{flags}");
        for (kind, p) in [("im", im), ("pin", pin)] {
            if !p.is_null() {
                // Each precise range in the fixture is a single (offset, size) pair.
                unsafe {
                    print!(":{kind}{}-{}", p.read(), p.add(1).read());
                }
            }
        }
        println!();
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn __rust_retag_reg(
        p: *mut u8,
        n: usize,
        flags: u8,
        im: *const u64,
        pin: *const u64,
    ) -> *mut u8 {
        REG.store(true, Ordering::Relaxed);
        record(n, flags, im, pin);
        p
    }
    #[unsafe(no_mangle)]
    pub extern "C" fn __rust_retag_mem(
        slot: *mut u8,
        n: usize,
        flags: u8,
        im: *const u64,
        pin: *const u64,
    ) {
        assert!(!slot.is_null());
        MEM.store(true, Ordering::Relaxed);
        record(n, flags, im, pin)
    }

    pub fn run() {
        unsafe {
            let mut n = 7;
            assert_eq!(*overwrite(&mut n, 8), 8);
            assert_eq!(
                inspect(&Partial {
                    prefix: 0,
                    cell: UnsafeCell::new(0),
                    tail: 11
                }),
                11
            );
            assert_eq!(*reref(&mut n), 8);
            assert_eq!(array(&[12, 13, 14]), 13);
            assert_eq!(opt(None), 0);
            assert_eq!(opt(Some(&n)), 8);
            assert_eq!(
                pin(&Pinned {
                    head: 12,
                    field: UnsafePinned::new(0),
                    other: 1
                }),
                12
            );
            assert_eq!(slice(&[1, 2, 3]), 3);
            assert_eq!(*heap(Box::new(12)), 12);
            assert_eq!(raw(&n), &n as *const u64);
            let mut slot = &n;
            static STABLE: u64 = 42;
            // Neither a by-value slice nor its elements receive entry hooks.
            let empty: Box<[&u64]> = Box::new([]);
            let full: Box<[&u64]> = Box::new([&STABLE; 3]);
            assert_eq!(take_slice(*empty), 0);
            assert_eq!(take_slice(*full), 3);
            borrowed_slot(&mut slot, &STABLE);
            assert_eq!(*slot, 42);
            assert!(core::ptr::eq(through_intrinsics(&STABLE), &STABLE));
        }
        assert!(REG.load(Ordering::Relaxed) && MEM.load(Ordering::Relaxed));
    }
}
#[cfg(observer)]
fn main() {
    runtime::run()
}

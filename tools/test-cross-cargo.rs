#![no_std]
extern crate alloc;
use alloc::vec::Vec;

#[unsafe(no_mangle)]
pub extern "C" fn reduce(seed: u64, len: usize) -> u64 {
    let mut data: Vec<_> = (0..len).map(|i| seed.rotate_left(i as u32)).collect();
    data.sort_unstable();
    data.into_iter()
        .fold(0u64, |acc, value| acc.rotate_left(7).wrapping_add(value))
}

// The original cursor crosses from registers to the stack. The copy
// must still identify the first unnamed integer.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read_cursor(_x: u64, mut args: ...) -> u64 {
    let mut copy = args.clone();
    let a = unsafe { args.next_arg::<u64>() };
    for _ in 0..7 {
        let _ = unsafe { args.next_arg::<u32>() };
    }
    let b = unsafe { args.next_arg::<u64>() };
    let c = unsafe { copy.next_arg::<u64>() };
    a.wrapping_add(b).wrapping_add(c)
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn send_cursor(
    sink: unsafe extern "C" fn(u64, ...) -> u64,
    last: u64,
    first: u64,
    second: u64,
) -> u64 {
    unsafe {
        sink(
            first, second, 1u32, 2u32, 3u32, 4u32, 5u32, 6u32, 7u32, last,
        )
    }
}

// Each emulated invocation starts with a fresh image. The allocator
// reserves disjoint, cache-line-aligned regions and never reuses them.
use core::alloc::{GlobalAlloc, Layout};
use core::ptr::null_mut;
use core::sync::atomic::{AtomicUsize, Ordering};

#[repr(align(64))]
struct Storage([u8; 65536]);
static mut STORAGE: Storage = Storage([0; 65536]);
struct Bump(AtomicUsize);
unsafe impl GlobalAlloc for Bump {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        if layout.align() > 64 {
            return null_mut();
        }
        let bytes = layout.size().next_multiple_of(64);
        let offset = self
            .0
            .try_update(Ordering::Relaxed, Ordering::Relaxed, |current| {
                current.checked_add(bytes).filter(|&n| n <= 65536)
            });
        match offset {
            Ok(n) => unsafe { (&raw mut STORAGE.0).cast::<u8>().add(n) },
            Err(_) => null_mut(),
        }
    }

    unsafe fn dealloc(&self, _: *mut u8, _: Layout) {}
}
#[global_allocator]
static ALLOCATOR: Bump = Bump(AtomicUsize::new(0));
#[panic_handler]
fn panic_handler(_: &core::panic::PanicInfo<'_>) -> ! {
    loop {}
}

//! Object-local promotion identity and storage that must remain distinct.
#![feature(thread_local)]
use std::hint::black_box;

const BYTES: [u8; 2] = *b"hi";
const ADDRESS: *const u8 = &BYTES as *const u8;
static FIRST: [u8; 2] = BYTES;
static SECOND: [u8; 2] = BYTES;

#[repr(align(64))]
struct Aligned([u8; 2]);
const WIDE: Aligned = Aligned(BYTES);

#[inline(never)]
fn first() -> &'static &'static [u8; 2] {
    const { &&FIRST }
}

#[inline(never)]
fn second() -> &'static &'static [u8; 2] {
    const { &&SECOND }
}

static ORIGINAL: &i32 = &43;
static COPY: &i32 = ORIGINAL;

fn main() {
    assert!(std::ptr::eq(black_box(ORIGINAL), black_box(COPY)));
    assert!(!std::ptr::eq(black_box(&ORIGINAL), black_box(&COPY)));
    check_sections();
    assert_eq!(black_box(&BYTES as *const u8), black_box(ADDRESS));
    assert_eq!(black_box(&WIDE.0).as_ptr().addr() % 64, 0);
    assert!(std::ptr::eq(*first(), &FIRST));
    assert!(std::ptr::eq(*second(), &SECOND));
    assert!(!std::ptr::eq(*first(), *second()));
    assert!(!std::ptr::eq(first(), second()));
}

#[unsafe(link_section = ".bss")]
static mut BUFFER: [u64; 2048] = [0; 2048];

#[thread_local]
#[unsafe(link_section = ".tbss.counter")]
static mut COUNT: u64 = 0;

#[thread_local]
#[unsafe(link_section = ".tdata.initial")]
static mut INITIAL: u64 = 11;

#[thread_local]
#[unsafe(link_section = ".tdata.pointer")]
static POINTER: &[u8; 2] = &FIRST;

extern "C" fn initialize() {
    unsafe { BUFFER[37] = 7 };
}

#[used]
#[unsafe(link_section = ".init_array")]
static INIT: extern "C" fn() = initialize;

fn tick() -> (u64, u64) {
    assert!(std::ptr::eq(black_box(POINTER), &FIRST));
    unsafe {
        COUNT += 1;
        INITIAL += 2;
        (COUNT, INITIAL)
    }
}

fn check_sections() {
    assert_eq!(unsafe { BUFFER[37] }, 7);
    assert_eq!(unsafe { BUFFER[38] }, 0);
    assert_eq!(tick(), (1, 13));
    assert_eq!(std::thread::spawn(tick).join().unwrap(), (1, 13));
    assert_eq!(tick(), (2, 15));
}

// Never reference these from Rust. The verifier checks the final executable
// after GNU ld has garbage-collected unreferenced input sections.
#[used]
#[unsafe(no_mangle)]
#[unsafe(link_section = ".bss.retained")]
static KEPT_ZERO: u64 = 0;

#[used]
#[unsafe(no_mangle)]
#[unsafe(link_section = ".bss.retained")]
static KEPT_OTHER_ZERO: u64 = 0;

#[used]
#[unsafe(no_mangle)]
#[unsafe(link_section = "rustle_registry")]
static KEPT_VALUE: u64 = 41;

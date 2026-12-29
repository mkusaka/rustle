#![feature(no_core, lang_items, explicit_tail_calls)]
#![allow(incomplete_features, internal_features)]
#![no_core]
#[lang = "pointee_sized"]
pub trait PointeeSized {}
#[lang = "meta_sized"]
pub trait MetaSized: PointeeSized {}
#[lang = "sized"]
pub trait Sized: MetaSized {}
#[lang = "copy"]
pub trait Copy {}
impl Copy for u64 {}
#[unsafe(no_mangle)]
pub extern "C" fn probe(f: extern "C" fn(u64) -> u64, x: u64) -> u64 {
    match f(x) {
        42 => 77,
        _ => 0,
    }
}
#[unsafe(no_mangle)]
pub extern "C" fn cases(x: u64) -> u64 {
    match x {
        0 => 1,
        1 => 3,
        2 => 5,
        3 => 7,
        4 => 4,
        5 => 3,
        6 => 23,
        7 => 55,
        _ => 14,
    }
}
unsafe extern "C" {
    static NEXT: extern "C" fn(u64) -> u64;
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn via_tail(x: u64) -> u64 {
    unsafe { become NEXT(x) }
}
#[unsafe(no_mangle)]
pub extern "C" fn many(
    f: extern "C" fn(u64, u64, u64, u64, u64, u64, u64, u64) -> u64,
    x: u64,
) -> u64 {
    match f(1, 2, 3, 4, 5, 6, 7, x) {
        42 => 88,
        _ => 1,
    }
}
unsafe extern "C" {
    fn variadic_sum(n: u64, ...) -> u64;
}
#[unsafe(no_mangle)]
pub extern "C" fn var_helper(x: u64) -> u64 {
    unsafe { variadic_sum(8, 1u64, 2u64, 3u64, 4u64, 5u64, 6u64, 7u64, x) }
}

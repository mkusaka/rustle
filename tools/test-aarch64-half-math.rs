#![feature(no_core, lang_items, f16, intrinsics)]
#![no_core]
#[lang = "pointee_sized"]
pub trait PointeeSized {}
#[lang = "meta_sized"]
pub trait MetaSized: PointeeSized {}
#[lang = "sized"]
pub trait Sized: MetaSized {}
#[lang = "copy"]
pub trait Copy {}
#[rustc_intrinsic]
fn exp<T>(x: T) -> T;
#[unsafe(no_mangle)]
pub extern "C" fn send_exp(x: f16) -> f16 {
    exp(x)
}
#[rustc_intrinsic]
fn exp2<T>(x: T) -> T;
#[unsafe(no_mangle)]
pub extern "C" fn send_exp2(x: f16) -> f16 {
    exp2(x)
}
#[rustc_intrinsic]
fn log<T>(x: T) -> T;
#[unsafe(no_mangle)]
pub extern "C" fn send_log(x: f16) -> f16 {
    log(x)
}
#[rustc_intrinsic]
fn log2<T>(x: T) -> T;
#[unsafe(no_mangle)]
pub extern "C" fn send_log2(x: f16) -> f16 {
    log2(x)
}
#[rustc_intrinsic]
fn log10<T>(x: T) -> T;
#[unsafe(no_mangle)]
pub extern "C" fn send_log10(x: f16) -> f16 {
    log10(x)
}
#[rustc_intrinsic]
fn sin<T>(x: T) -> T;
#[unsafe(no_mangle)]
pub extern "C" fn send_sin(x: f16) -> f16 {
    sin(x)
}
#[rustc_intrinsic]
fn cos<T>(x: T) -> T;
#[unsafe(no_mangle)]
pub extern "C" fn send_cos(x: f16) -> f16 {
    cos(x)
}
#[rustc_intrinsic]
fn powf<T>(x: T, y: T) -> T;
#[unsafe(no_mangle)]
pub extern "C" fn send_powf(x: f16, y: f16) -> f16 {
    powf(x, y)
}

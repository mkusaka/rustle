"""Exercise the pinned autodiff macro, tuple ABI and rejection paths."""
from pathlib import Path
import argparse
import os
import re
import subprocess
import tempfile

HEADER = """
#![feature(autodiff)]
#![allow(incomplete_features)]
use core::autodiff::*;
use std::hint::black_box;
"""
POSITIVE = "#![feature(core_intrinsics, f16, f128, float_erf, float_minimum_maximum)]\n#![allow(internal_features)]\n" + HEADER + """
// Exercise the empty and Const-only signatures in tests/pretty/autodiff.
// An observable counter detects both omitted and duplicated primal calls.
use std::sync::atomic::{AtomicU32, Ordering::Relaxed};
static EVENTS: AtomicU32 = AtomicU32::new(0);

#[autodiff_forward(jempty)]
#[autodiff_reverse(rempty)]
fn empty() { EVENTS.fetch_add(1, Relaxed); }

#[autodiff_forward(jconstant, Const)]
fn constant_unit(x: f32) -> () {
    assert_eq!(x.to_bits(), (-0.0f32).to_bits());
    EVENTS.fetch_add(2, Relaxed);
}

#[autodiff_reverse(rconstant, Const, Const)]
fn constants_unit(x: f32, y: f64) {
    assert_eq!((x, y), (1.25, -4.5));
    EVENTS.fetch_add(8, Relaxed);
}

#[autodiff_reverse(rassign_const, Const)]
fn assign_const(x: &mut f32) { *x = 1.; }

#[autodiff_forward(jinc_const, Const, Const, Const, Const)]
#[autodiff_reverse(rinc_const, Const, Const, Const, Const)]
fn inc_const(x: &mut f32, y: &f64, scale: i16, add: bool) {
    if add { *x += *y as f32 * scale as f32; }
    else { *x -= *y as f32 * scale as f32; }
}

#[autodiff_reverse(rconst_square, Const, Active)]
fn const_square(x: f64) -> f64 { x * x }

#[autodiff_reverse(rconst_update, Const, Active)]
#[autodiff_reverse(rconst_update_only, Const, ActiveOnly)]
fn const_update(x: &mut f32) -> f32 { *x += 1.; *x * 2. }

#[autodiff_forward(jconst_slice, Const, Const, Const)]
#[autodiff_reverse(rconst_slice, Const, Const, Const)]
fn const_slice(dst: &mut [f32], scale: f32, src: &[i16]) {
    for (d, s) in dst.iter_mut().zip(src) { *d += scale * *s as f32; }
}

#[autodiff_reverse(rconst_array, Const, Const, Active)]
fn const_array(dst: &mut [f32; 2], src: &[f32]) -> f32 {
    dst[1] += src.iter().sum::<f32>();
    dst[0] + dst[1]
}

// tests/ui/autodiff/zst.rs declares this wrapper but its main never calls it.
#[autodiff_forward(marked_noop, Const, Dual)]
fn noop_with_unit(_zst: (), _x: &mut f64) {}

#[repr(align(64))]
struct Marker;

#[autodiff_forward(jmarker, 2, Const, Dual, Const, Dual, Dual)]
#[autodiff_reverse(rmarker, Const, Active, Const, Active, Active)]
fn with_markers(_tag: Marker, x: f32, _unit: (), y: f32) -> f32 { x * y }

union SharedBits { bits: u64, left: f64, right: f64 }

#[autodiff_reverse(r_union, Duplicated, Active)]
#[autodiff_forward(j_union, 2, Dual, Dual)]
fn union_square(x: &SharedBits) -> f64 { unsafe { x.left * x.right } }

#[autodiff_reverse(r_cancel_union, Duplicated, Active)]
fn cancel_union(x: &SharedBits) -> f64 { unsafe { x.left - x.right } }

// Same read-only reference patterns as upstream autodiff/type-trees/
// type-analysis/{ref,mut_ref}, with additional nonzero shadow cases.
#[autodiff_reverse(dshared, Duplicated, Active)]
fn shared(x: &f32) -> f32 { *x * *x }

#[autodiff_reverse(dmutable, Duplicated, Active)]
fn mutable(x: &mut f32) -> f32 { *x * *x }

#[autodiff_reverse(dmixed, Duplicated, Active, Active)]
fn mixed_ref(x: &f64, y: f64) -> f64 { *x * y + *x }

#[autodiff_reverse(drefs, Duplicated, Duplicated, ActiveOnly)]
fn refs(x: &f64, y: &f64) -> f64 { *x * *y }

// tests/run-make/autodiff/type-trees/tuple-typetree/test.rs
#[autodiff_reverse(dtuple, Duplicated, Active)]
fn tuple_score(x: &(f64, f64, f64)) -> f64 {
    x.0 + x.1 * 2.0 + x.2 * 3.0
}

#[autodiff_reverse(dtuple_choice, Duplicated, Active)]
fn tuple_choice(x: &(f32, f32)) -> f32 {
    if x.0 > x.1 { x.0 * x.0 } else { x.1 }
}

// Same array expressions as the upstream type-analysis/array and
// array-typetree run-make programs.
#[autodiff_reverse(dsquares, Duplicated, Active)]
fn squares(x: &[f32; 3]) -> f32 { x[0]*x[0] + x[1]*x[1] + x[2]*x[2] }

#[autodiff_reverse(darray_sum, Duplicated, Active)]
fn array_sum(x: &[f64; 5]) -> f64 { x[0] + x[1] + x[2] + x[3] + x[4] }

#[autodiff_forward(dshared_pair, 2, Dual, Dual, Dual, Dual)]
fn shared_pair(x: &f64, y: &f64, z: f64) -> f64 { *x * *y + *x * z }

#[autodiff_forward(ddot, 2, Dual, Dual, Dual)]
fn dot(x: &[f32; 2], y: &(f32, f32)) -> f32 { x[0] * y.0 + x[1] * y.1 }

#[autodiff_forward(dmut_input, Dual, DualOnly)]
fn mut_input(x: &mut f32) -> f32 { *x * *x }

#[autodiff_forward(jscale_mut, Dual, Dual)]
#[autodiff_reverse(rscale_mut, Duplicated, Active)]
fn scale_mut(x: &mut f32) -> f32 { *x = *x * 2.; *x }

#[autodiff_forward(jstep_mut, 2, Dual, Dual, Dual)]
#[autodiff_reverse(rstep_mut, Duplicated, Active, Active)]
fn step_mut(x: &mut f64, y: f64) -> f64 {
    let old = *x;
    if y > 0. {
        *x = old * y;
        *x += y;
    }
    old + *x * y
}

#[autodiff_forward(jreset_mut, Dual, DualOnly)]
#[autodiff_reverse(rreset_mut, Duplicated, Active)]
fn reset_mut(x: &mut f32) -> f32 { let old = *x; *x = 1.; old * old }

#[autodiff_reverse(rwrite_only, Duplicated, Active)]
fn write_only(x: &mut f32) -> f32 { *x *= 3.; 4. }

#[autodiff_forward(jdouble_until, 2, Dual, Dual, Dual)]
#[autodiff_reverse(rdouble_until, Duplicated, Active, Active)]
fn double_until(x: &mut f64, y: f64) -> f64 {
    while *x < 8. { *x *= 2.; }
    *x * y
}

#[autodiff_forward(jreset_loop, Dual, DualOnly)]
#[autodiff_reverse(rreset_loop, Duplicated, Active)]
fn reset_loop(x: &mut f32) -> f32 {
    let old = *x;
    while *x < 2. { *x = 3.; }
    *x + old
}

#[autodiff_reverse(radd_until, Active, Duplicated, Active)]
fn add_until(y: f64, x: &mut f64) -> f64 {
    while *x < 4. { *x += y; }
    y
}

#[autodiff_forward(jaccumulate, 2, Dual, Const, Dual)]
#[autodiff_reverse(raccumulate, Active, Const, Duplicated)]
fn accumulate(scale: f64, mut n: usize, out: &mut f64) {
    while n > 0 { *out *= scale; n -= 1; }
}

#[autodiff_reverse(rzero_loop, Duplicated)]
fn zero_loop(out: &mut f32) {
    while *out > 0. { *out = 0.; }
}

#[autodiff_forward(jborrow_mul, 2, Dual, Const, Dual, Dual)]
#[autodiff_reverse(rborrow_mul, Duplicated, Const, Duplicated, Active)]
fn borrow_mul(gain: &f32, mut n: u8, x: &mut f32) -> f32 {
    while n > 0 { *x *= *gain; n -= 1; }
    *x + 1.
}

#[autodiff_reverse(rborrow_alias, Duplicated, Duplicated, Const, Active)]
fn borrow_alias(x: &f64, gain: &f64, mut n: u8) -> f64 {
    let mut v = *x;
    while n > 0 { v *= *gain; n -= 1; }
    v
}

#[autodiff_forward(jborrow_add, Dual, Const, Const, Dual)]
fn borrow_add(x: &mut f32, y: &f32, mut n: usize) -> f32 {
    while n > 0 { *x += *y; n -= 1; }
    *x
}

#[inline(never)]
fn halve_helper(mut x: f64) -> f64 { while x > 1. { x *= 0.5; } x }

#[autodiff_forward(jvia_halve, Dual, Dual)]
#[autodiff_reverse(rvia_halve, Active, Active)]
fn via_halve(x: f64) -> f64 { halve_helper(x) }

#[inline(never)]
fn loop_gain(mut x: f64, y: f64, mut n: u8) -> f64 {
    while n > 0 { x *= y; n -= 1; }
    x
}

#[autodiff_forward(jswap_gain, 2, Dual, Dual, Const, Dual)]
#[autodiff_reverse(rswap_gain, Active, Active, Const, Active)]
fn swap_gain(x: f64, y: f64, n: u8) -> f64 { loop_gain(y, x, n) }

#[autodiff_reverse(rcube_gain, Active, Active)]
fn cube_gain(x: f64) -> f64 { loop_gain(x, x, 2) }

#[autodiff_forward(jcompound, 2, Dual, Dual, Const, Dual)]
#[autodiff_reverse(rcompound, Active, Active, Const, Active)]
fn compound(x: f64, y: f64, n: u8) -> f64 { loop_gain(x * y, x + 1., n) }

#[autodiff_reverse(rlimit_square, Active, Active)]
fn limit_square(x: f64) -> f64 { halve_helper(x * x) }

#[autodiff_reverse(runrelated, Active, Active, Const, Active)]
fn unrelated(x: f64, y: f64, n: u8) -> f64 { loop_gain(x * x, y, n) }

#[inline(never)]
fn choose_sign_in_loop(x: f64) -> f64 { if x > 0. { x } else { -x } }

#[autodiff_forward(jchoose_sign, Dual, Dual)]
fn choose_sign_down(mut x: f64) -> f64 {
    while x > 1. { x = choose_sign_in_loop(x) * 0.5; }
    x
}

#[inline(never)]
fn choose_gain_in_loop(x: f32, y: f32) -> f32 { if x >= y { x * x } else { 2. * y } }

#[autodiff_forward(jchoose_gain, Dual, Dual, Const, Dual)]
#[autodiff_reverse(rchoose_gain, Active, Active, Const, Active)]
fn choose_gain_loop(mut x: f32, y: f32, mut n: u8) -> f32 {
    while n > 0 { x = choose_gain_in_loop(x, y); n -= 1; }
    x
}

#[autodiff_reverse(rshift_halve, Active, Active)]
fn shift_halve(x: f64) -> f64 { halve_helper(x) + 1. }

#[autodiff_forward(jpost_gain, 2, Dual, Dual, Const, Dual)]
#[autodiff_reverse(rpost_gain, Active, Active, Const, Active)]
fn post_gain(x: f64, y: f64, n: u8) -> f64 {
    let t = x + y;
    let v = loop_gain(x * x, y, n);
    v * y + t * x
}

#[derive(Clone, Copy)]
struct TaggedGain { x: f32, tag: u32, enabled: bool }

#[autodiff_reverse(radd_tag, Duplicated, Active)]
fn add_tag(p: &TaggedGain) -> f32 { p.x + p.tag as f32 }

#[autodiff_forward(jtag_scale, Dual, Dual)]
#[autodiff_reverse(rtag_scale, Duplicated, Active)]
fn tag_scale(p: &TaggedGain) -> f32 {
    if p.enabled { p.x * p.tag as f32 } else { -p.x }
}

#[autodiff_forward(jpair_scale, Dual, Dual)]
#[autodiff_reverse(rpair_scale, Duplicated, Active)]
fn pair_scale(p: &(f64, (i16, bool))) -> f64 {
    if p.1.1 { p.0 * p.1.0 as f64 } else { p.0 }
}

#[autodiff_forward(jtag_value, Dual, Dual)]
fn tag_value(p: TaggedGain) -> f32 {
    if p.enabled { p.x * p.tag as f32 } else { -p.x }
}

#[autodiff_forward(jconst_config, Dual, Const, Dual)]
#[autodiff_reverse(rconst_config, Active, Const, Active)]
fn const_config(x: f32, p: TaggedGain) -> f32 {
    if p.enabled { x * p.x * p.tag as f32 } else { x }
}

#[autodiff_reverse(rconst_tuple, Active, Const, Active)]
fn const_tuple(x: f64, p: (u32, bool)) -> f64 { if p.1 { x * p.0 as f64 } else { x } }

#[autodiff_reverse(rlean_pair, Duplicated, Active)]
fn lean_pair(p: &(f64, f32)) -> f64 { p.0 }

#[autodiff_forward(jmix_pair, Dual, Dual)]
#[autodiff_reverse(rmix_pair, Duplicated, Active)]
fn mix_pair(p: &(f64, f32)) -> f64 { p.0 * p.1 as f64 }

#[derive(Clone, Copy)]
struct PairWidths { base: f32, multiplier: f64 }

#[autodiff_forward(jnarrow_pair, Dual, Dual)]
fn narrow_pair(p: PairWidths) -> f32 { p.base * p.multiplier as f32 }

#[autodiff_reverse(rnarrow_pair, Duplicated, Active)]
fn narrow_pair_ref(p: &PairWidths) -> f32 { p.base * p.multiplier as f32 }

#[autodiff_forward(jpromote_shared, Dual, Dual, Dual)]
#[autodiff_reverse(rpromote_shared, Duplicated, Active, Active)]
fn promote_shared(x: &f32, y: f64) -> f64 { *x as f64 * y }

#[autodiff_forward(jdemote_shared, Dual, Dual, Dual)]
#[autodiff_reverse(rdemote_shared, Duplicated, Active, Active)]
fn demote_shared(x: &f64, y: f32) -> f32 { *x as f32 * y }

#[autodiff_reverse(rpromote_coeff, Const, Active, Active)]
fn promote_coeff(x: &f32, y: f64) -> f64 { *x as f64 * y }

#[autodiff_forward(jquant, Dual, Dual, Dual)]
#[autodiff_reverse(rquant, Active, Active, Active)]
fn quant(x: f64, factor: f64) -> f64 { x * ((factor as u8) as f64) }

#[autodiff_forward(jquant_loop, Dual, Dual, Const, Dual)]
#[autodiff_reverse(rquant_loop, Active, Active, Const, Active)]
fn quant_loop(x: f32, factor: f32, mut n: usize) -> f32 {
    let mut acc = 0.;
    while n > 0 {
        acc += x * ((factor as i16) as f32);
        n -= 1;
    }
    acc
}

#[autodiff_forward(jdecimal, Dual, Dual)]
#[autodiff_reverse(rdecimal, Active, Active)]
fn decimal(x: f64) -> f64 { x.log10() }

#[autodiff_forward(jbinary_log, Dual, Dual)]
#[autodiff_reverse(rbinary_log, Active, Active)]
fn binary_log(x: f32) -> f32 { x.log2() }

#[autodiff_forward(jinv64, Dual, Dual)]
#[autodiff_reverse(rinv64, Active, Active)]
fn inv64(x: f64) -> f64 { x.recip() }

#[autodiff_forward(jinv32, Dual, Dual)]
#[autodiff_reverse(rinv32, Active, Active)]
fn inv32(x: f32) -> f32 { -1. / x }

#[autodiff_forward(jexponent64, Const, Dual, Dual)]
#[autodiff_reverse(rexponent64, Const, Active, Active)]
fn exponent64(x: f64, n: f64) -> f64 { x.powf(n) }

#[autodiff_forward(jexponent32, Const, Dual, Dual)]
#[autodiff_reverse(rexponent32, Const, Active, Active)]
fn exponent32(x: f32, n: f32) -> f32 { x.powf(n) }

#[autodiff_forward(jbigpower, Dual, Const, Dual)]
#[autodiff_reverse(rbigpower, Active, Const, Active)]
fn bigpower(x: f64, n: i32) -> f64 { x.powi(n) }

#[autodiff_forward(jbigreal, Dual, Const, Dual)]
#[autodiff_reverse(rbigreal, Active, Const, Active)]
fn bigreal(x: f32, n: f32) -> f32 { x.powf(n) }

#[autodiff_forward(jfractional_power, Dual, Const, Dual)]
#[autodiff_reverse(rfractional_power, Active, Const, Active)]
fn fractional_power(x: f64, n: f64) -> f64 { x.powf(n) }

#[autodiff_forward(jfixed_ratio, Const, Dual, Dual)]
#[autodiff_reverse(rfixed_ratio, Const, Active, Active)]
fn fixed_ratio(a: f64, b: f64) -> f64 { a / b }

#[autodiff_forward(jratio, Dual, Dual, Dual)]
#[autodiff_reverse(rratio, Active, Active, Active)]
fn active_ratio(a: f64, b: f64) -> f64 { a / b }

#[autodiff_forward(jratio_loop, Dual, Dual, Const, Dual)]
fn active_ratio_loop(a: f32, b: f32, mut n: usize) -> f32 {
    let mut acc = 0.;
    while n != 0 {
        acc += a / b;
        n -= 1;
    }
    acc
}

#[autodiff_forward(jself_ratio, Dual, Dual)]
#[autodiff_reverse(rself_ratio, Active, Active)]
fn self_ratio(x: f64) -> f64 { x / x }

#[autodiff_forward(jself_root, Dual, Dual)]
fn self_root(x: f32) -> f32 {
    let y = x.sqrt();
    y / y
}

#[autodiff_forward(jself_narrow, Dual, Dual)]
#[autodiff_reverse(rself_narrow, Active, Active)]
fn self_narrow(x: f64) -> f64 {
    let y = x as f32;
    (y / y) as f64
}

#[autodiff_forward(jself_wide, Dual, Dual)]
#[autodiff_reverse(rself_wide, Active, Active)]
fn self_wide(x: f32) -> f32 {
    let y = x as f64;
    (y / y) as f32
}

#[autodiff_forward(jscaled_offset, Dual, Const, Dual, Dual)]
fn scaled_offset(x: f64, scale: f64, offset: f64) -> f64 { x.mul_add(scale, offset) }

#[autodiff_forward(joffset_scaled, Const, Dual, Dual, Dual)]
#[autodiff_reverse(roffset_scaled, Const, Active, Active, Active)]
fn offset_scaled(scale: f32, x: f32, offset: f32) -> f32 { scale.mul_add(x, offset) }

#[autodiff_forward(jwide_branch, Dual, Dual, Dual)]
#[autodiff_reverse(rwide_branch, Active, Active, Active)]
fn wide_branch(x: f32, y: f64) -> f64 {
    if x < 0. { (x * x) as f64 } else { y * 2. }
}

#[autodiff_forward(jnarrow_branch, Dual, Dual, Const, Dual)]
#[autodiff_reverse(rnarrow_branch, Duplicated, Active, Const, Active)]
fn narrow_branch(x: &f64, y: f32, enabled: bool) -> f32 {
    if enabled && *x > -2. { (*x as f32) * y } else { y }
}

#[autodiff_forward(jmetric, Dual, Const, Dual, Dual)]
#[autodiff_reverse(rmetric, Active, Const, Active, Active)]
fn metric(x: f32, index: i16, scale: f64) -> f64 {
    let k = index + x as i16;
    if k > 0 { scale * ((x + k as f32) as f64) } else { scale }
}

#[autodiff_forward(jnarrow_count, Dual, Dual, Dual)]
#[autodiff_reverse(rnarrow_count, Active, Active, Active)]
fn narrow_count(x: f64, y: f32) -> f32 { y * (x as u8) as f32 }

#[autodiff_forward(jwide_root, Dual, Dual, Dual)]
#[autodiff_reverse(rwide_root, Active, Active, Active)]
fn wide_root(x: f32, y: f64) -> f64 { (x as f64 * y).sqrt() }

#[inline(never)]
fn signed_cube(x: f32) -> f32 { if x > 0. { x * x * x } else { -x } }

#[autodiff_forward(jnarrow_cube, Dual, Dual, Dual)]
#[autodiff_reverse(rnarrow_cube, Active, Active, Active)]
fn narrow_cube(x: f64, bias: f32) -> f32 { signed_cube(x as f32) + bias }

#[autodiff_forward(jend_power, Dual, Const, Dual)]
fn end_power(x: f64, n: f64) -> f64 { x.powf(n) }

#[autodiff_reverse(rend_power, Active, Const, Active)]
fn reverse_end_power(x: f32, n: f32) -> f32 { x.powf(n) }

#[autodiff_forward(jroot_then_narrow, Dual, Dual)]
#[autodiff_reverse(rroot_then_narrow, Active, Active)]
fn root_then_narrow(x: f64) -> f32 { x.sqrt() as f32 }

#[inline(never)]
fn negative32(x: f32) -> bool { x < 0. }

#[inline(never)]
fn abs_square32(x: f32) -> f32 {
    if negative32(x) { -x } else { x * x }
}

#[autodiff_forward(jnested_widths, Dual, Dual, Dual)]
#[autodiff_reverse(rnested_widths, Active, Active, Active)]
fn nested_widths(x: f32, y: f64) -> f64 {
    (abs_square32(x) as f64) * y.sqrt()
}

#[autodiff_forward(jwide_sign, Dual, Dual, Dual)]
#[autodiff_reverse(rwide_sign, Active, Active, Active)]
fn wide_sign(x: f32, y: f64) -> f64 {
    if x.is_sign_negative() { y } else { x as f64 }
}

#[autodiff_forward(jnarrow_bits, Dual, Dual, Dual)]
#[autodiff_reverse(rnarrow_bits, Active, Active, Active)]
fn narrow_bits(x: f64, y: f32) -> f32 {
    if x.to_bits() >> 63 == 1 { y } else { x as f32 }
}

#[inline(never)]
fn narrow_value(x: f64) -> f32 { x as f32 }

#[inline(never)]
fn nested_shift(x: f32, y: f64) -> f64 {
    if x < 0. { -y } else { (x + narrow_value(y)) as f64 }
}

#[autodiff_forward(jhelper_narrow, Dual, Dual)]
#[autodiff_reverse(rhelper_narrow, Active, Active)]
fn helper_narrow(x: f64) -> f32 { narrow_value(x) }

#[autodiff_forward(jhelper_shift, Dual, Dual, Dual)]
#[autodiff_reverse(rhelper_shift, Active, Active, Active)]
fn helper_shift(x: f32, y: f64) -> f64 { nested_shift(x, y) * 2. }

#[inline(never)]
fn convert_branch<const FLIP: bool>(x: f64, y: f32) -> f32 {
    let v = if x < 0. { -x as f32 } else { y * y };
    if FLIP { -v } else { v }
}
#[inline(never)]
fn fold_widths(x: f32, y: f64) -> f64 {
    let a = convert_branch::<true>(y, x);
    let b = convert_branch::<false>(y, x);
    (b - a) as f64
}
#[autodiff_forward(jfold_widths, Dual, Dual, Dual)]
#[autodiff_reverse(rfold_widths, Active, Active, Active)]
fn nested_width_calls(x: f32, y: f64) -> f64 { fold_widths(x, y) + 1. }

#[autodiff_forward(jieee_min, Dual, Dual, Dual)]
#[autodiff_reverse(rieee_min, Active, Active, Active)]
fn ieee_min(x: f32, y: f32) -> f32 { x.minimum(y) }

#[autodiff_forward(jieee_max, Dual, Dual, Dual)]
#[autodiff_reverse(rieee_max, Active, Active, Active)]
fn ieee_max(x: f64, y: f64) -> f64 { x.maximum(y) }

#[autodiff_forward(jatanh64, Dual, Dual)]
#[autodiff_reverse(ratanh64, Active, Active)]
fn hyperbolic_inverse(x: f64) -> f64 { x.atanh() }

#[autodiff_forward(jatanh32, Dual, Dual)]
#[autodiff_reverse(ratanh32, Active, Active)]
fn small_hyperbolic_inverse(x: f32) -> f32 { x.atanh() }

// A same-named user expression still differentiates its own operations.
#[inline(never)]
fn atanh(x: f64) -> f64 { 0.5 * (2. * x / (1. - x)).ln_1p() }

#[autodiff_forward(jexplicit_ratio, Dual, Dual)]
fn explicit_ratio(x: f64) -> f64 { atanh(x) }

macro_rules! extrema_grid {
    ($name:ident, $ty:ident) => {
        mod $name {
            use super::{autodiff_forward, autodiff_reverse, black_box};
            #[autodiff_forward(jlow, Dual, Dual, Dual)]
            #[autodiff_reverse(rlow, Active, Active, Active)]
            fn low(x: $ty, y: $ty) -> $ty { x.minimum(y) }

            #[autodiff_forward(jhigh, Dual, Dual, Dual)]
            #[autodiff_reverse(rhigh, Active, Active, Active)]
            fn high(x: $ty, y: $ty) -> $ty { x.maximum(y) }

            pub fn run() {
                let values = [$ty::NEG_INFINITY, -1., -0., 0., 1., $ty::INFINITY, $ty::NAN, -$ty::NAN];
                for x in values.map(black_box) {
                    for y in values {
                        for high in [false, true] {
                            let (v, d) = if high { jhigh(x, 2., y, -3.) } else { jlow(x, 2., y, -3.) };
                            let (p, dx, dy) = if high { rhigh(x, y, 5.) } else { rlow(x, y, 5.) };
                            let right = y.is_nan() || (!x.is_nan() && if high {
                                x.total_cmp(&y).is_le()
                            } else {
                                x.total_cmp(&y).is_ge()
                            });
                            let expected = if right { y } else { x };
                            if expected.is_nan() {
                                assert!(v.is_nan() && p.is_nan());
                            } else {
                                assert_eq!(v.to_bits(), expected.to_bits());
                                assert_eq!(p.to_bits(), expected.to_bits());
                            }
                            assert_eq!((d, dx, dy), if right { (-3., 0., 5.) } else { (2., 5., 0.) });
                        }
                    }
                }
            }
        }
    };
}
extrema_grid!(extrema32, f32);
extrema_grid!(extrema64, f64);

#[autodiff_forward(jmiddle, Dual, Dual, Dual)]
#[autodiff_reverse(rmiddle, Active, Active, Active)]
fn middle(x: f64, y: f64) -> f64 { x.midpoint(y) }

#[autodiff_reverse(rmid_distinct, Active, Active, Active)]
fn mid_distinct(x: f32, y: f32) -> f32 { x.midpoint(y) }

#[autodiff_reverse(rmid_self, Active, Active)]
fn mid_self(x: f32) -> f32 { x.midpoint(x) }

#[autodiff_forward(jfrom_value, Dual, Const, Const, Dual)]
#[autodiff_reverse(rfrom_value, Active, Const, Const, Active)]
fn from_value(x: f32, offset: i32, scale: u16) -> f64 {
    let y: f64 = x.into();
    f64::from(x) + y * f64::from(scale) + f64::from(offset)
}

#[autodiff_forward(jfrom_flag, Dual, Const, Dual)]
fn from_flag(x: f32, flag: bool) -> f32 {
    f32::from(x) * f32::from(flag)
}

#[autodiff_reverse(rfrom_loop, Active, Const, Active)]
fn from_loop(x: f64, mut n: u16) -> f64 {
    let mut s = 0.;
    while n != 0 { s += x * f64::from(n); n -= 1; }
    s
}

struct IndexedSamples { data: [f32; 3], bias: f32 }

#[autodiff_forward(jsamples, Dual, Const, Dual)]
#[autodiff_reverse(rsamples, Duplicated, Const, Active)]
fn samples(p: &IndexedSamples, i: usize) -> f32 {
    p.data[i] + p.bias * p.data[i]
}

#[autodiff_reverse(rselect_sample, Duplicated, Const, Const, Active)]
fn select_sample(p: &IndexedSamples, i: usize, take: bool) -> f32 {
    if take { p.data[i] } else { p.bias }
}

#[repr(C)]
#[derive(Clone, Copy)]
struct PaddedRow { tag: u64, columns: [f32; 3], flag: u8 }

#[autodiff_forward(jcell, Dual, Const, Const, Dual)]
#[autodiff_reverse(rcell, Duplicated, Const, Const, Active)]
fn cell(rows: &[PaddedRow; 2], i: usize, j: usize) -> f32 { rows[i].columns[j] }

#[autodiff_reverse(rmatrix_entry, Duplicated, Const, Const, Active)]
fn matrix_entry(x: &[[f64; 2]; 2], i: usize, j: usize) -> f64 { x[i][j] + x[j][i] }

#[repr(C)]
#[derive(Clone, Copy)]
struct Reading { tag: u64, point: (f32, f32), flag: u8 }

#[autodiff_forward(jreading, 2, Dual, Const, Dual)]
#[autodiff_reverse(rreading, Duplicated, Const, Active)]
fn reading(rows: &[Reading], i: usize) -> f32 {
    if i == usize::MAX { 2. } else { rows[i].point.0 * rows[i].point.1 }
}

#[autodiff_reverse(rgain, Const, Const, Active, Active)]
fn apply_gain(rows: &[(f64, f64)], i: usize, x: f64) -> f64 { x * rows[i].1 }


#[autodiff_forward(jgrid, Dual, Const, Const, Dual)]
#[autodiff_reverse(rgrid, Duplicated, Const, Const, Active)]
fn grid(rows: &[[f64; 2]], i: usize, j: usize) -> f64 {
    if i == usize::MAX { 0. } else { rows[i][j] * rows[i][0] }
}

#[repr(C)]
#[derive(Clone, Copy)]
struct Window { id: u8, samples: [(f32, f32); 3] }

#[autodiff_reverse(rwindow, Duplicated, Const, Const, Active)]
fn window(rows: &[Window], i: usize, j: usize) -> f32 {
    rows[i].samples[j].1
}


#[autodiff_forward(jmasked, Const, Const, Const, Dual, Dual)]
#[autodiff_reverse(rmasked, Const, Const, Const, Active, Active)]
fn masked(mask: &[bool], weights: &[i16], i: usize, x: f64) -> f64 {
    if mask[i] { x * weights[i] as f64 } else { x * x }
}

#[autodiff_reverse(rindex_pick, Const, Const, Duplicated, Active)]
fn index_pick(indices: &[usize], i: usize, values: &[f32]) -> f32 {
    values[indices[i]]
}


#[derive(Clone, Copy)]
struct WeightedRow { valid: bool, scale: i16, column: usize, data: [f32; 2] }

#[autodiff_forward(jweighted_row, Dual, Const, Dual, Dual)]
#[autodiff_reverse(rweighted_row, Duplicated, Const, Active, Active)]
fn weighted_row(rows: &[WeightedRow], i: usize, x: f32) -> f32 {
    if rows[i].valid {
        rows[i].data[rows[i].column] * rows[i].scale as f32 * x
    } else {
        x * rows[i].scale as f32
    }
}


#[autodiff_forward(jfixed_row, Dual, Const, Dual)]
#[autodiff_reverse(rfixed_row, Duplicated, Const, Active)]
fn fixed_row(rows: &[WeightedRow; 2], i: usize) -> f32 {
    if rows[i].valid {
        rows[i].data[rows[i].column] * rows[i].scale as f32
    } else { 0. }
}

#[autodiff_reverse(rfixed_mask, Const, Const, Const, Active, Active)]
fn fixed_mask(mask: &[bool; 2], coeff: &[i16; 2], i: usize, x: f64) -> f64 {
    if mask[i] { x * coeff[i] as f64 } else { -x }
}


#[autodiff_forward(jroot_sum, Dual, Dual)]
#[autodiff_reverse(rroot_sum, Duplicated, Active)]
fn root_sum(x: &[f64; 3]) -> f64 {
    let mut sum = 0.;
    for i in 0..3 { sum += -x[i].abs().sqrt(); }
    sum
}

#[autodiff_forward(jsquared_norm, Dual, Dual)]
#[autodiff_reverse(rsquared_norm, Duplicated, Active)]
fn squared_norm(x: &[[f32; 2]; 2]) -> f32 {
    let mut norm = 0.;
    for i in 0..2 { for j in 0..2 { norm = x[i][j].mul_add(x[i][j], norm); } }
    norm
}


#[autodiff_reverse(rpositive_sum, Duplicated, Active)]
#[autodiff_forward(jpositive_sum, Dual, Dual)]
fn positive_sum(a: &[f64; 3]) -> f64 {
    let mut sum = 0.;
    for i in 0..3 {
        if a[i] > 0. { sum += a[i]; }
    }
    sum
}


#[autodiff_reverse(rpiecewise, Duplicated, Active)]
#[autodiff_forward(jpiecewise, Dual, Dual)]
fn piecewise(a: &[f32; 3]) -> f32 {
    let mut sum = 0.;
    for i in 0..3 {
        if a[i] >= 0. { sum += a[i] * a[i]; } else { sum -= a[i]; }
    }
    sum
}


#[repr(C)]
#[derive(Clone, Copy)]
struct MixedReading { lo: f32, tag: u32, hi: f64 }

#[autodiff_forward(jpromoted_row, Dual, Const, Dual)]
#[autodiff_reverse(rpromoted_row, Duplicated, Const, Active)]
fn promoted_row(a: &[MixedReading], i: usize) -> f64 {
    a[i].lo as f64 * a[i].hi
}

#[autodiff_forward(jdemoted_row, Dual, Const, Dual)]
#[autodiff_reverse(rdemoted_row, Duplicated, Const, Active)]
fn demoted_row(a: &[MixedReading; 2], i: usize) -> f32 {
    a[i].hi as f32 + a[i].lo
}

#[autodiff_reverse(rpromoted_slice, Duplicated, Const, Active)]
fn promoted_slice(a: &[f32], i: usize) -> f64 { a[i] as f64 }


#[autodiff_forward(jwhile_norm, Dual, Dual)]
#[autodiff_reverse(rwhile_norm, Duplicated, Active)]
fn while_norm(a: &[f64; 4]) -> f64 {
    let mut i = 0;
    let mut sum = 0.;
    while i < 4 {
        sum += a[i] * a[i];
        i += 1;
    }
    sum
}

#[autodiff_reverse(rbackward_sum, Duplicated, Active)]
fn backward_sum(a: &[f32; 3]) -> f32 {
    let mut i = 3;
    let mut sum = 0.;
    while i != 0 {
        i -= 1;
        sum += a[i];
    }
    sum
}


#[autodiff_forward(jcopied_sum, Dual, Dual)]
#[autodiff_reverse(rcopied_sum, Duplicated, Active)]
fn copied_sum(x: &[f64]) -> f64 { x.iter().copied().sum() }

#[autodiff_forward(jcloned_sum, Dual, Dual)]
#[autodiff_reverse(rcloned_sum, Duplicated, Active)]
fn cloned_sum(x: &[f32]) -> f32 { x.iter().cloned().sum() }

// A reverse void-return wrapper seeds the last stored value from d_out.
#[autodiff_reverse(dstore, Duplicated, Duplicated)]
fn store(x: &f64, out: &mut f64) { *out = *x * *x; }

#[autodiff_reverse(dupdate, Active, Duplicated)]
fn update(x: f32, out: &mut f32) {
    *out = *out * x;
    *out = *out + x;
}

#[autodiff_reverse(dconditional, Duplicated, Duplicated)]
fn conditional(x: &f64, out: &mut f64) {
    if *x > 0.0 { *out = *x; }
}

#[autodiff_forward(dpoly, Dual, Const, Dual)]
#[inline(never)]
fn poly(x: f64, bias: f64) -> f64 { -(x*x) + 3.0*x - bias }

#[autodiff_forward(dquot, Dual, Dual, DualOnly)]
#[inline(never)]
fn quot(x: f32, y: f32) -> f32 { x/y }

#[autodiff_forward(dlinear, Const, Dual, Dual)]
fn linear(x: f32, y: f32) -> f32 { x*y }

#[autodiff_forward(dbias, Dual, Const, Dual)]
fn bias(_x: f64, b: f64) -> f64 { b }

#[autodiff_forward(dscale, Dual, Const, Dual)]
fn scale(x: f64, factor: f64) -> f64 { x*factor }

// A user's function with a math intrinsic's name must retain its own meaning.
#[inline(never)]
fn sin(x: f64) -> f64 { x * x + 1. }

#[inline(never)]
fn helper(x: f64, y: f64) -> f64 { sin(x) * y }

#[autodiff_forward(dchain, Dual, Dual, Dual)]
fn chain(x: f64, y: f64) -> f64 { helper(x, y) + sin(y) }

#[autodiff_forward(ddiv, Dual, Const, Const, Dual)]
fn divide(x: f32, n: u8, m: u8) -> f32 { x * (n / m) as f32 }

#[autodiff_forward(jquot, Dual, Const, Const, Dual)]
#[autodiff_reverse(rquot, Active, Const, Const, Active)]
fn quotient(x: f64, n: i32, m: i32) -> f64 { x * (n / m) as f64 }

#[autodiff_forward(jint_rem, Dual, Const, Const, Dual)]
#[autodiff_reverse(rint_rem, Active, Const, Const, Active)]
fn int_rem(x: f64, n: i32, m: i32) -> f64 { x * (n % m) as f64 }

#[autodiff_forward(jdigits, Dual, Const, Const, Dual)]
#[autodiff_reverse(rdigits, Active, Const, Const, Active)]
fn digits(x: f64, input: u32, base: u32) -> f64 {
    let mut n = input;
    let mut sum = 0.;
    while n != 0 {
        sum += x * (n % base) as f64;
        n /= base;
    }
    sum
}

macro_rules! normality_tests {
    ($module:ident, $ty:ident) => {
        mod $module {
            use super::{autodiff_forward, autodiff_reverse, black_box};

            #[autodiff_forward(jeq_normal, Dual, Dual)]
            fn eq_normal(x: $ty) -> $ty {
                if x.classify() == std::num::FpCategory::Normal { x } else { 0. }
            }

            #[autodiff_reverse(rnot_zero, Active, Active)]
            fn not_zero(x: $ty) -> $ty {
                if std::num::FpCategory::Zero != x.classify() { 1. } else { x }
            }

            #[autodiff_forward(jcategory, Dual, Dual)]
            #[autodiff_reverse(rcategory, Active, Active)]
            fn category(x: $ty) -> $ty {
                use std::num::FpCategory::*;
                match x.classify() {
                    Nan => 4.,
                    Infinite => 3.,
                    Zero => -x,
                    Subnormal => x + x,
                    Normal => x,
                }
            }

            #[autodiff_reverse(rfinite_tiny, Active, Active)]
            fn finite_tiny(x: $ty) -> $ty {
                use std::num::FpCategory::*;
                if matches!(x.classify(), Subnormal | Zero) { x } else { 0. }
            }

            #[autodiff_forward(jnormal, Dual, Dual)]
            #[autodiff_reverse(rnormal, Active, Active)]
            fn normal(x: $ty) -> $ty { if x.is_normal() { x } else { 0. } }

            #[autodiff_forward(jtiny, Dual, Dual)]
            #[autodiff_reverse(rtiny, Active, Active)]
            fn tiny(x: $ty) -> $ty { if x.is_subnormal() { x } else { 0. } }

            pub fn run() {
                let largest_sub = $ty::from_bits($ty::MIN_POSITIVE.to_bits() - 1);
                let snan = $ty::from_bits($ty::INFINITY.to_bits() + 1);
                for value in [0., $ty::from_bits(1), largest_sub, $ty::MIN_POSITIVE,
                              1., $ty::MAX, $ty::INFINITY, snan, $ty::NAN] {
                    for x in [black_box(value), black_box(-value)] {
                        let ordinary = if x.is_normal() { (x, 3.) } else { (0., 0.) };
                        let small = if x.is_subnormal() { (x, 3.) } else { (0., 0.) };
                        let category = if x.is_nan() { (4., 0.) }
                            else if x.is_infinite() { (3., 0.) }
                            else if x == 0. { (-x, -3.) }
                            else if x.is_subnormal() { (x + x, 6.) }
                            else { (x, 3.) };
                        assert_eq!(jcategory(x, 3.), category);
                        assert_eq!(rcategory(x, 3.), category);
                        let active = x == 0. || x.is_subnormal();
                        assert_eq!(rfinite_tiny(x, 3.), if active { (x, 3.) } else { (0., 0.) });
                        assert_eq!(jeq_normal(x, 3.), ordinary);
                        assert_eq!(rnot_zero(x, 3.), if x == 0. { (x, 3.) } else { (1., 0.) });
                        assert_eq!(jnormal(x, 3.), ordinary);
                        assert_eq!(rnormal(x, 3.), ordinary);
                        assert_eq!(jtiny(x, 3.), small);
                        assert_eq!(rtiny(x, 3.), small);
                    }
                }
                assert_eq!(jnormal($ty::NAN, $ty::INFINITY).1, 0.);
                assert_eq!(rtiny($ty::MIN_POSITIVE, $ty::INFINITY).1, 0.);
            }
        }
    };
}
normality_tests!(normal32, f32);
normality_tests!(normal64, f64);

#[autodiff_forward(jclip, Dual, Dual, Dual, Dual)]
#[autodiff_reverse(rclip, Active, Active, Active, Active)]
fn clip(x: f64, low: f64, high: f64) -> f64 { x.clamp(low, high) }

#[autodiff_forward(junit_clip, Dual, Dual)]
#[autodiff_reverse(runit_clip, Active, Active)]
fn unit_clip(x: f32) -> f32 { x.clamp(-1., 1.) }

#[autodiff_forward(jcircle, Dual, Dual, Dual)]
#[autodiff_reverse(rcircle, Active, Active, Active)]
fn circle(x: f64, k: f64) -> f64 {
    let (s, c) = x.sin_cos();
    s + k * c
}

#[inline(never)]
fn nested_pair(x: f32) -> f32 {
    let p = x.sin_cos();
    p.0 - p.1
}

#[autodiff_forward(jturn, Dual, Dual)]
#[autodiff_reverse(rturn, Active, Active)]
fn turn(x: f32) -> f32 {
    if x > 0. { nested_pair(x) } else { x.sin_cos().0 }
}

macro_rules! polar_tests {
    ($module:ident, $ty:ident, $large:expr, $small:expr, $tol:expr) => {
        mod $module {
            use super::{autodiff_forward, autodiff_reverse, black_box};

            #[autodiff_forward(jradius, Dual, Dual, Dual)]
            #[autodiff_reverse(rradius, Active, Active, Active)]
            fn radius(y: $ty, x: $ty) -> $ty { y.hypot(x) }

            #[autodiff_forward(jangle, Dual, Dual, Dual)]
            #[autodiff_reverse(rangle, Active, Active, Active)]
            fn angle(y: $ty, x: $ty) -> $ty { y.atan2(x) }

            pub fn run() {
                for scale in [1., $large, $small] {
                    let y: $ty = black_box(3. * scale);
                    let x: $ty = black_box(-4. * scale);
                    let (r, dy, dx) = rradius(y, x, 5.);
                    assert_eq!(r, y.hypot(x));
                    assert!((dy - 3.).abs() < $tol && (dx + 4.).abs() < $tol);
                    let (p, dr) = jradius(y, 2., x, -1.);
                    assert_eq!(r, p);
                    assert!((dr - 2.).abs() < $tol);
                    let (a, dy, dx) = rangle(y, x, 25. * scale);
                    assert_eq!(a, y.atan2(x));
                    assert!((dy + 4.).abs() < $tol && (dx + 3.).abs() < $tol);
                    let (p, da) = jangle(y, scale, x, 2. * scale);
                    assert_eq!(a, p);
                    assert!((da + 0.4).abs() < $tol);
                }
                let (a, dy, dx) = rangle(black_box(-0.), -1., 1.);
                assert_eq!(a, (-0. as $ty).atan2(-1.));
                assert_eq!((dy, dx), (-1., 0.));
                assert!(jradius(black_box(0.), 1., 0., 1.).1.is_nan());
                assert!(rangle(black_box(0.), 0., 1.).1.is_nan());
                assert!(rradius(black_box($ty::NAN), 1., 1.).2.is_nan());
                let sub = black_box($ty::from_bits(1));
                // Dividing the smaller coordinate by 4 would lose it.
                assert_eq!(jradius(sub, 16., 4., 0.).1, $ty::from_bits(4));
                assert_eq!(rradius(4., -sub, 16.).2, -$ty::from_bits(4));
                assert_eq!(jangle(sub, 0., 4., 16.).1, -sub);
                assert_eq!(rangle(4., -sub, 16.).1, -sub);
                assert_eq!(rradius(-0., 4., 16.).1.to_bits(), (-0. as $ty).to_bits());
                assert_eq!(rangle(0., 4., 16.).2.to_bits(), (-0. as $ty).to_bits());
                assert_eq!(rradius(sub, $ty::MAX, $ty::MAX).1, sub);
                assert_eq!(jangle(sub, sub, sub, 0.).1, 0.5);
                assert_eq!(rangle(sub, sub, sub).2, -0.5);
                // The other partial overflows but this one is exactly zero.
                assert_eq!(rangle(0., sub, 1.).2, 0.);
                // The radius overflows, but its normalized partials are finite.
                let (r, dy, dx) = rradius(black_box($ty::MAX), $ty::MAX, 1.);
                assert!(r.is_infinite());
                assert_eq!(dy, dx);
                assert!((dy - (0.5 as $ty).sqrt()).abs() < $tol);
            }
        }
    };
}
polar_tests!(polar32, f32, 1e30, 1e-30, 1e-5);
polar_tests!(polar64, f64, 1e200, 1e-200, 1e-13);

macro_rules! inverse_tests {
    ($module:ident, $ty:ident, $large:expr, $tol:expr) => {
        mod $module {
            use super::{autodiff_forward, autodiff_reverse, black_box};

            #[autodiff_forward(jatan, Dual, Dual)]
            #[autodiff_reverse(ratan, Active, Active)]
            fn atan(x: $ty) -> $ty { x.atan() }

            #[autodiff_forward(jasin, Dual, Dual)]
            #[autodiff_reverse(rasin, Active, Active)]
            fn asin(x: $ty) -> $ty { x.asin() }

            #[autodiff_forward(jacos, Dual, Dual)]
            #[autodiff_reverse(racos, Active, Active)]
            fn acos(x: $ty) -> $ty { x.acos() }

            #[autodiff_forward(jasinh, Dual, Dual)]
            #[autodiff_reverse(rasinh, Active, Active)]
            fn asinh(x: $ty) -> $ty { x.asinh() }

            #[autodiff_forward(jacosh, Dual, Dual)]
            #[autodiff_reverse(racosh, Active, Active)]
            fn acosh(x: $ty) -> $ty { x.acosh() }

            pub fn run() {
                let x: $ty = black_box(-0.5);
                let y: $ty = black_box(2.);
                let k: $ty = black_box(3.);
                for (pair, value, expected) in [
                    (jatan(x, k), x.atan(), k / (1. + x * x)),
                    (ratan(x, k), x.atan(), k / (1. + x * x)),
                    (jasin(x, k), x.asin(), k / (1. - x * x).sqrt()),
                    (rasin(x, k), x.asin(), k / (1. - x * x).sqrt()),
                    (jacos(x, k), x.acos(), -k / (1. - x * x).sqrt()),
                    (racos(x, k), x.acos(), -k / (1. - x * x).sqrt()),
                    (jasinh(x, k), x.asinh(), k / (1. + x * x).sqrt()),
                    (rasinh(x, k), x.asinh(), k / (1. + x * x).sqrt()),
                    (jacosh(y, k), y.acosh(), k / (y * y - 1.).sqrt()),
                    (racosh(y, k), y.acosh(), k / (y * y - 1.).sqrt()),
                ] {
                    assert_eq!(pair.0, value);
                    assert!((pair.1 - expected).abs() <= $tol * expected.abs());
                }
                let big: $ty = black_box($large);
                assert_eq!(ratan(big, big).1, 1. / big);
                assert_eq!(jasinh(big, big).1, 1.);
                assert!((racosh(big, big).1 - 1.).abs() < $tol);
                assert!(jacosh(black_box(-2.), 1.).1.is_nan());
                assert_eq!(rasin(black_box(-1.), 1.).1, $ty::INFINITY);
                assert_eq!(jacos(black_box(1.), 1.).1, $ty::NEG_INFINITY);
                assert_eq!(racosh(black_box(1.), 1.).1, $ty::INFINITY);
            }
        }
    };
}
inverse_tests!(inverse32, f32, 1e30, 1e-5);
inverse_tests!(inverse64, f64, 1e200, 1e-13);

macro_rules! standard_math_tests {
    ($module:ident, $ty:ident, $large:expr, $seed:expr, $tol:expr) => {
        mod $module {
            use super::{autodiff_forward, autodiff_reverse, black_box};

            #[autodiff_forward(jerf, Dual, Dual)]
            #[autodiff_reverse(rerf, Active, Active)]
            fn erf(x: $ty) -> $ty { x.erf() }

            #[autodiff_forward(jerfc, Dual, Dual)]
            #[autodiff_reverse(rerfc, Active, Active)]
            fn erfc(x: $ty) -> $ty { x.erfc() }

            #[allow(deprecated)]
            #[autodiff_forward(jdiff, Dual, Dual, Dual)]
            #[autodiff_reverse(rdiff, Active, Active, Active)]
            fn difference(a: $ty, b: $ty) -> $ty { a.abs_sub(b) }

            #[autodiff_forward(jcbrt, Dual, Dual)]
            #[autodiff_reverse(rcbrt, Active, Active)]
            fn root(x: $ty) -> $ty { x.cbrt() }

            #[autodiff_forward(jtan, Dual, Dual)]
            #[autodiff_reverse(rtan, Active, Active)]
            fn tan(x: $ty) -> $ty { x.tan() }

            #[autodiff_forward(jtanh, Dual, Dual)]
            #[autodiff_reverse(rtanh, Active, Active)]
            fn tanh(x: $ty) -> $ty { x.tanh() }

            #[autodiff_forward(jsinh, Dual, Dual)]
            #[autodiff_reverse(rsinh, Active, Active)]
            fn sinh(x: $ty) -> $ty { x.sinh() }

            #[autodiff_forward(jcosh, Dual, Dual)]
            #[autodiff_reverse(rcosh, Active, Active)]
            fn cosh(x: $ty) -> $ty { x.cosh() }

            #[autodiff_forward(jexp, Dual, Dual)]
            #[autodiff_reverse(rexp, Active, Active)]
            fn exp(x: $ty) -> $ty { x.exp() }

            #[autodiff_forward(jexp2, Dual, Dual)]
            #[autodiff_reverse(rexp2, Active, Active)]
            fn exp2(x: $ty) -> $ty { x.exp2() }

            #[autodiff_forward(jexp_m1, Dual, Dual)]
            #[autodiff_reverse(rexp_m1, Active, Active)]
            fn exp_m1(x: $ty) -> $ty { x.exp_m1() }

            #[autodiff_forward(jln_1p, Dual, Dual)]
            #[autodiff_reverse(rln_1p, Active, Active)]
            fn ln_1p(x: $ty) -> $ty { x.ln_1p() }

            pub fn run() {
                let x: $ty = black_box(-0.5);
                let seed: $ty = black_box(2.);
                for (pair, value, expected) in [
                    (jtan(x, seed), x.tan(), seed / x.cos() / x.cos()),
                    (rtan(x, seed), x.tan(), seed / x.cos() / x.cos()),
                    (jsinh(x, seed), x.sinh(), seed * x.cosh()),
                    (rsinh(x, seed), x.sinh(), seed * x.cosh()),
                    (jcosh(x, seed), x.cosh(), seed * x.sinh()),
                    (rcosh(x, seed), x.cosh(), seed * x.sinh()),
                ] {
                    assert_eq!(pair.0, value);
                    assert!((pair.1 - expected).abs() <= $tol * expected.abs());
                }
                let tail: $ty = if $ty::MAX_EXP == 128 { 12. } else { 30. };
                for (v, seed) in [(0. as $ty, 1.), (-0.5, 3.), (tail, $seed), (-tail, -$seed)] {
                    let third = (-(v * v) / 3.).exp();
                    let expected = ((seed * third) * third) * third
                        * (2. / (std::f64::consts::PI as $ty).sqrt());
                    assert!(expected.is_normal());
                    for (p, d) in [jerf(v, seed), rerf(v, seed)] {
                        assert_eq!(p, v.erf());
                        assert!((d - expected).abs() <= $tol * expected.abs());
                    }
                    for (p, d) in [jerfc(v, seed), rerfc(v, seed)] {
                        assert_eq!(p, v.erfc());
                        assert!((d + expected).abs() <= $tol * expected.abs());
                    }
                }
                assert!(jerf(-0., 1.).0.is_sign_negative());
                assert!(rerfc($ty::INFINITY, 1.).1.is_sign_negative());
                assert!(rerf($ty::NAN, 1.).1.is_nan());
                assert_eq!(jdiff(black_box(5.), 7., 3., 2.), (2., 5.));
                assert_eq!(rdiff(black_box(5.), 3., 2.), (2., 2., -2.));
                for (x, y) in [(-1., 1.), (0., -0.), ($ty::INFINITY, $ty::INFINITY)] {
                    assert_eq!(jdiff(black_box(x), $ty::NAN, y, 1.), (0., 0.));
                    assert_eq!(rdiff(black_box(x), y, $ty::INFINITY), (0., 0., 0.));
                }
                let (p, dx, dy) = rdiff(black_box($ty::NAN), 2., 1.);
                assert!(p.is_nan() && dx.is_nan() && dy.is_nan());
                assert!(jdiff(2., 1., black_box($ty::NAN), 3.).1.is_nan());
                for v in [-8., 27., $ty::from_bits(1), -$ty::MAX] {
                    let x = black_box(v);
                    // For nonzero x, cbrt(x)/(3*x) avoids repeating
                    // the backend's formula in the reference calculation.
                    let expected = (x.cbrt() / x) / 3.;
                    for (p, d) in [jcbrt(x, 1.), rcbrt(x, 1.)] {
                        assert_eq!(p, x.cbrt());
                        assert!((d - expected).abs() <= $tol * expected);
                    }
                }
                for x in [0. as $ty, -0.] {
                    let (p, d) = jcbrt(black_box(x), 1.);
                    assert_eq!(p.to_bits(), x.to_bits());
                    assert_eq!(d, $ty::INFINITY);
                    assert!(rcbrt(x, 0.).1.is_nan());
                }
                assert_eq!(rcbrt($ty::NEG_INFINITY, -1.).1.to_bits(), (-0. as $ty).to_bits());
                assert!(jcbrt($ty::NAN, 1.).1.is_nan());
                assert!(jtan(black_box(-0.), 1.).0.is_sign_negative());
                let tiny: $ty = black_box(1e-20);
                for pair in [jln_1p(tiny, seed), rln_1p(tiny, seed)] {
                    assert_eq!(pair, (tiny, seed));
                }
                assert_eq!(rln_1p(black_box(-1.), seed).1, $ty::INFINITY);
                let neg: $ty = black_box(-80.);
                for pair in [jexp_m1(neg, seed), rexp_m1(neg, seed)] {
                    assert_eq!(pair, (-1., seed * neg.exp()));
                }
                // exp(v) itself overflows or underflows, but its product
                // with a finite tangent can still be a normal number.
                let tiny = $ty::from_bits(1);
                let extreme: $ty = if $ty::MAX_EXP == 128 { 180. } else { 1440. };
                let negative: $ty = if $ty::MAX_EXP == 128 { -120. } else { -810. };
                for (v, k) in [(extreme, tiny), (negative, $seed)] {
                    let third = (v / 3.).exp();
                    let expected = ((k * third) * third) * third;
                    assert!(expected.is_normal());
                    for (p, d) in [jexp(v, k), rexp(v, k)] {
                        assert_eq!(p, v.exp());
                        assert!((d - expected).abs() <= $tol * expected);
                    }
                    for (p, d) in [jexp_m1(v, k), rexp_m1(v, k)] {
                        assert_eq!(p, v.exp_m1());
                        assert!((d - expected).abs() <= $tol * expected);
                    }
                }
                // The primals overflow here, while both seeded partials
                // remain finite. Form the independent reference with three factors.
                for (v, k) in [(extreme, tiny), (-extreme, tiny), (extreme, -tiny)] {
                    let third = (v.abs() / 3.).exp();
                    let expected = ((k * third) * third) * third * 0.5;
                    let signed = if v < 0. { -expected } else { expected };
                    assert!(expected.is_normal());
                    for (p, d) in [jsinh(v, k), rsinh(v, k)] {
                        assert_eq!(p, v.sinh());
                        assert!((d - expected).abs() <= $tol * expected.abs());
                    }
                    for (p, d) in [jcosh(v, k), rcosh(v, k)] {
                        assert_eq!(p, v.cosh());
                        assert!((d - signed).abs() <= $tol * signed.abs());
                    }
                }
                for v in [$ty::MAX, -$ty::MAX, 0., -0.] {
                    for k in [0. as $ty, -0.] {
                        let signed = if v.is_sign_negative() { -k } else { k };
                        assert_eq!(jsinh(v, k).1.to_bits(), k.to_bits());
                        assert_eq!(rsinh(v, k).1.to_bits(), k.to_bits());
                        assert_eq!(jcosh(v, k).1.to_bits(), signed.to_bits());
                        assert_eq!(rcosh(v, k).1.to_bits(), signed.to_bits());
                    }
                }
                assert!(jcosh($ty::NEG_INFINITY, 0.).1.is_nan());
                assert!(rsinh($ty::INFINITY, 0.).1.is_nan());
                let hi: $ty = if $ty::MAX_EXP == 128 { 252. } else { 2088. };
                let lo: $ty = if $ty::MAX_EXP == 128 { -174. } else { -1170. };
                for (v, k) in [(hi, tiny), (lo, $seed)] {
                    let third = (v / 3.).exp2();
                    let expected = ((k * third) * third) * third * (2. as $ty).ln();
                    assert!(expected.is_normal());
                    for (p, d) in [jexp2(v, k), rexp2(v, k)] {
                        assert_eq!(p, v.exp2());
                        assert!((d - expected).abs() <= $tol * expected);
                    }
                }
                for v in [$ty::MAX, -$ty::MAX, 0., -0.] {
                    for k in [0. as $ty, -0.] {
                        for pair in [jexp(v, k), rexp(v, k), jexp2(v, k), rexp2(v, k),
                                     jexp_m1(v, k), rexp_m1(v, k)] {
                            assert_eq!(pair.1.to_bits(), k.to_bits());
                        }
                    }
                }
                assert!(rexp($ty::INFINITY, 0.).1.is_nan());
                assert!(jexp2($ty::NEG_INFINITY, $ty::INFINITY).1.is_nan());
                assert!(jexp_m1($ty::NAN, 0.).1.is_nan());
                // Squaring sech before applying a large seed would underflow.
                for (v, k) in [(x, seed), (-20., seed), ($large, $seed)] {
                    let expected = k / v.cosh() / v.cosh();
                    assert!(expected > 0.);
                    for pair in [jtanh(v, k), rtanh(v, k)] {
                        assert_eq!(pair.0, v.tanh());
                        assert!((pair.1 - expected).abs() <= $tol * expected);
                    }
                }
                assert_eq!(jtanh(black_box($ty::INFINITY), seed), (1., 0.));
                assert!(rtanh(black_box($ty::NAN), seed).1.is_nan());
            }
        }
    };
}
standard_math_tests!(standard32, f32, 60., 1e30, 1e-5);
standard_math_tests!(standard64, f64, 400., 1e300, 1e-13);

#[inline(never)]
fn tanh(x: f64) -> f64 { x * x }

#[autodiff_forward(jcustom_tanh, Dual, Dual)]
fn custom_tanh(x: f64) -> f64 { tanh(x) }

#[autodiff_forward(dmath, Dual, Dual)]
fn math(x: f64) -> f64 { x.exp().ln() + x.sin() + x.cos() + (x + 4.).sqrt() }

#[autodiff_forward(dwave, Dual, DualOnly)]
fn wave(x: f32) -> f32 { x.cos() }

#[autodiff_reverse(rchain, Active, Active, Active)]
fn reverse_chain(x: f64, y: f64) -> f64 { helper(x, y) + sin(y) }

#[autodiff_reverse(rloss, Active, Const, Active, ActiveOnly)]
fn loss(x: f32, scale: f32, y: f32) -> f32 { scale*x/y }

#[autodiff_reverse(rlog, Active, ActiveOnly)]
fn log_sqrt(x: f64) -> f64 { (x + 4.).sqrt().ln() }

#[autodiff_reverse(runused, Active, Active, Active)]
fn unused(x: f32, _y: f32) -> f32 { x }

#[autodiff_forward(dpiece, Dual, Dual, Dual)]
fn piece(x: f64, y: f64) -> f64 {
    let z = if x > 0. { x.sqrt() } else if x < 0. { -(-x).sqrt() } else { y };
    z*y
}

#[autodiff_forward(dproduct, 2, Dual, Dual, Dual)]
fn product(x: f64, y: f64) -> f64 { x*y }

#[autodiff_forward(dscaled, 3, Dual, Const, DualOnly)]
fn scaled(x: f32, c: f32) -> f32 { if x > 0. { c*x } else { -x } }

#[autodiff_forward(dhalf, Dual, Dual)]
fn halve(mut x: f64) -> f64 {
    while x > 1. { x = x * 0.5; }
    x
}

#[autodiff_forward(dsum, Dual, Const, Dual)]
fn sum(x: f32, mut n: f32) -> f32 {
    let mut acc = 0.;
    while n > 0. {
        acc = acc + x;
        n = n - 1.;
    }
    acc
}

#[autodiff_forward(dreset, Dual, Const, DualOnly)]
fn reset(mut x: f64, mut n: f64) -> f64 {
    while n > 0. {
        x = if x > 0. { x * 0.5 } else { 1. };
        n = n - 1.;
    }
    x
}

#[autodiff_forward(drecurrence, 2, Dual, Dual, Const, Dual)]
fn recurrence(mut x: f64, b: f64, mut n: f64) -> f64 {
    while n > 0. {
        x = x*x + b;
        n = n - 1.;
    }
    x
}

#[autodiff_forward(dstep, 3, Dual, Dual, Const, DualOnly)]
fn step(mut x: f32, y: f32, mut n: f32) -> f32 {
    while n > 0. {
        x = if x < 0. { y } else { x*0.5 };
        n = n - 1.;
    }
    x
}

#[autodiff_forward(dpower, 2, Dual, Const, Dual)]
fn power(x: f64, n: usize) -> f64 {
    let mut acc = 1.;
    let mut i = 0usize;
    while i < n {
        acc *= x;
        i += 1;
    }
    acc
}

#[autodiff_forward(dcountdown, Const, Dual, DualOnly)]
fn countdown(mut n: i32, mut x: f32) -> f32 {
    while n > 0 {
        x *= 0.5;
        n -= 1;
    }
    x
}

#[autodiff_forward(dswitch, Dual, Const, Dual)]
fn switched(mut x: f64, mut n: u32) -> f64 {
    while n != 0 {
        x = if n == 2 { x*2. } else { x + 1. };
        n -= 1;
    }
    x
}

#[autodiff_forward(dwrap, Dual, Const, Dual)]
fn wrap(mut x: f64, mut i: u8) -> f64 {
    while i > 1 {
        x *= 2.;
        i += 1;
    }
    x
}

#[autodiff_reverse(rseries, Active, Active, Const, ActiveOnly)]
fn series(mut x: f64, b: f64, mut n: u32) -> f64 {
    while n > 0 {
        x = x*x + b;
        n -= 1;
    }
    x
}

#[autodiff_reverse(rpick, Active, Active, Const, Const, Active)]
fn pick(mut x: f32, y: f32, scale: f32, mut n: i32) -> f32 {
    while n > 0 {
        if x < 0. { x = y; }
        n -= 1;
    }
    x*scale
}

#[autodiff_reverse(rhalve, Active, ActiveOnly)]
fn reverse_halve(mut x: f64) -> f64 {
    while x > 1. { x *= 0.5; }
    x
}

#[inline(never)]
fn bigger_square(x: f64, y: f64) -> f64 {
    if x > y { x*x } else { y*y }
}

#[inline(never)]
fn shifted(x: f64, y: f64) -> f64 { bigger_square(x, y) + x }

#[autodiff_forward(dcross, 2, Dual, Dual, Dual)]
fn cross(x: f64, y: f64) -> f64 { shifted(x, y)*bigger_square(y, x) + y }

#[autodiff_reverse(rcross, Active, Active, Active)]
fn reverse_cross(x: f64, y: f64) -> f64 { shifted(x, y)*bigger_square(y, x) + y }

#[autodiff_forward(drem, Dual, Dual, Dual)]
fn remainder(x: f64, y: f64) -> f64 { x % y }

#[autodiff_reverse(rrem, Active, Active, Active)]
fn rem_grad(x: f32, y: f32) -> f32 { x % y }

#[autodiff_forward(dleast, Dual, Dual, Dual)]
fn least(x: f64, y: f64) -> f64 { x.min(y) }

#[autodiff_reverse(rgreatest, Active, Active, Active)]
fn greatest(x: f32, y: f32) -> f32 { x.max(y) }

#[autodiff_forward(dpow_real, Dual, Const, Dual)]
fn pow_real(x: f64, n: f64) -> f64 { x.powf(n) }

#[autodiff_reverse(rpow_real, Active, Active, Active)]
fn reverse_pow_real(x: f32, n: f32) -> f32 { x.powf(n) }

#[autodiff_forward(dpow_int, Dual, Const, Dual)]
fn pow_int(x: f64, exponent: i32) -> f64 { x.powi(exponent) }

#[autodiff_reverse(rpow_int, Active, Const, Active)]
fn pow_small(x: f32, exponent: i32) -> f32 { x.powi(exponent) }

#[autodiff_forward(dabs_pair, 2, Dual, Dual)]
fn abs_pair(x: f64) -> f64 { x.abs() }

#[autodiff_reverse(rfraction, Active, Active)]
fn fraction(x: f32) -> f32 { x.fract().abs() }

#[autodiff_forward(drounded, Dual, Dual)]
fn rounded(x: f64) -> f64 {
    100.0 * x.floor() + 10.0 * x.ceil() + x.round() - x.round_ties_even()
}

#[autodiff_reverse(rstep, Active, Active)]
fn step_value(x: f32) -> f32 { x.round_ties_even() }

#[autodiff_forward(dsign, Dual, Dual, Dual)]
fn copy_sign(x: f64, y: f64) -> f64 { x.copysign(y) }

#[autodiff_reverse(rsign, Active, Active, ActiveOnly)]
fn copy_sign_grad(x: f32, y: f32) -> f32 { x.copysign(y) }

#[autodiff_forward(dlogs, Dual, DualOnly)]
fn logs(x: f64) -> f64 { x.log2() + x.log10() }

#[autodiff_reverse(rexp, Active, Active)]
fn base_two(x: f32) -> f32 { x.exp2() }

#[autodiff_forward(dfused, 2, Dual, Dual, Dual, Dual)]
fn fused(x: f64, y: f64, z: f64) -> f64 { x.mul_add(y, z) }

#[autodiff_reverse(rfused, Active, Active, Active, ActiveOnly)]
fn reverse_fused(x: f32, y: f32, z: f32) -> f32 { x.mul_add(y, z) }

#[autodiff_reverse(rmaxsq, Active, Active, Active)]
fn maxsq(x: f32, y: f32) -> f32 {
    if x >= y { x*x } else { y*y }
}

#[autodiff_reverse(rindex, Duplicated, Const, Active)]
fn array_pick(x: &[f32; 3], n: usize) -> f32 { x[n] }

#[autodiff_forward(findex, 2, Dual, Const, Dual)]
fn lookup(x: &[f64; 3], n: usize) -> f64 { x[n] * x[n] }

#[autodiff_forward(drelaxed, Dual, Dual, Dual)]
fn relaxed(x: f32, y: f32) -> f32 {
    use core::intrinsics::*;
    let product = fmul_algebraic(fadd_algebraic(x, y), fsub_algebraic(x, y));
    fadd_algebraic(fdiv_algebraic(product, y), frem_algebraic(x, y))
}

#[autodiff_reverse(rfast, Active, Active, Active)]
fn fast(x: f64, y: f64) -> f64 {
    use core::intrinsics::*;
    // The probe uses finite operands and intermediates and a nonzero divisor.
    unsafe {
        let product = fmul_fast(fadd_fast(x, y), fsub_fast(x, y));
        fadd_fast(fdiv_fast(product, y), frem_fast(x, y))
    }
}

#[autodiff_forward(dcontract, Dual, Dual)]
fn contract(x: f64) -> f64 { core::intrinsics::fmuladd(x, x, x) }

#[autodiff_forward(dregion, Dual, Dual, Dual)]
fn region(x: f32, y: f32) -> f32 {
    if (x > 0.) & (y > 0.) { x * y }
    else if (x < 0.) | (y < 0.) { -y }
    else { y }
}

#[autodiff_reverse(rparity, Active, Active, Active)]
fn parity(x: f64, y: f64) -> f64 {
    if (x > 0.) ^ (y > 0.) { y * y } else { y }
}

#[autodiff_forward(dsame, Dual, Dual, Dual)]
fn same(x: f32, y: f32) -> f32 {
    if (x > 0.) == (y > 0.) { y * y } else { 17. }
}

#[autodiff_reverse(rdiverge, Active, Active, Active)]
fn diverge(x: f64, y: f64) -> f64 {
    if (x > 0.) != (y > 0.) { y * y } else { 17. }
}

#[autodiff_forward(dlit, Dual, Dual)]
fn literal(x: f64) -> f64 {
    let outside = if x < 0. { true } else { x >= 1. };
    if outside ^ true { x * x } else { -x }
}

#[autodiff_reverse(rlit, Active, Active)]
fn literal_left(x: f32) -> f32 {
    if false | (x > 0.) { x * x } else { 4. }
}

#[autodiff_forward(dorder, Dual, Dual, Dual)]
fn order(x: f32, y: f32) -> f32 {
    let a = x > 0.;
    let b = y > 0.;
    let low = if a < b { 2. * y } else { 0. };
    let high = if a > b { 4. * y } else { 0. };
    let le = if a <= b { 8. * y } else { 0. };
    let ge = if a >= b { 16. * y } else { 0. };
    low + high + le + ge
}

#[autodiff_forward(dclass, Dual, Dual, Dual)]
fn classify(x: f32, y: f32) -> f32 {
    if x.is_nan() { y } else if x.is_infinite() { y * 2. } else { y * 3. }
}

#[inline(never)]
fn ordinary(x: f64) -> bool { x.is_finite() && x != 0. }

#[autodiff_reverse(rclass, Active, Active, Active)]
fn filtered(x: f64, y: f64) -> f64 {
    if ordinary(x) { x * y } else { y }
}

#[autodiff_forward(dchecked, Dual, Const, Dual)]
fn checked(mut x: f32, mut n: u32) -> f32 {
    while n > 0 {
        if x.is_nan() { x = 1.; }
        x *= 2.;
        n -= 1;
    }
    x
}

#[autodiff_forward(dpositive, Dual, Dual, Dual)]
fn positive(x: f32, y: f32) -> f32 {
    if x.is_sign_positive() { y } else { -y }
}

#[autodiff_reverse(rnegative, Active, Active, Active)]
fn negative(x: f64, y: f64) -> f64 {
    if x.is_sign_negative() { -y } else { y }
}

#[inline(never)]
fn finite_value(x: f64) -> bool { x.is_finite() }

#[inline(never)]
fn needs_limit(x: f64) -> bool { !finite_value(x * x) }

#[autodiff_reverse(rlimit, Active, Active, Active)]
fn limit(x: f64, y: f64) -> f64 {
    if needs_limit(x) { (x * x).min(y) } else { 3. * y }
}

#[autodiff_forward(dlimit, Dual, Dual)]
fn limit_forward(x: f32) -> f32 { x.min(1.) * f32::INFINITY }

#[autodiff_reverse(rloop_limit, Active, Const, Active)]
fn loop_limit(mut x: f32, mut n: u32) -> f32 {
    while n > 0 {
        x = x.min(1.);
        n -= 1;
    }
    x
}

#[inline(never)]
fn branch(flag: bool, x: f32) -> f32 { if flag { x*x } else { -x } }

#[autodiff_forward(dbranch, 2, Const, Dual, Dual)]
fn branch_input(flag: bool, x: f32) -> f32 { branch(flag, x) }

#[autodiff_reverse(rbranch, Active, Const, Active, Active)]
fn reverse_input(x: f64, flag: bool, y: f64) -> f64 {
    if flag { x * y } else { y }
}

#[autodiff_reverse(rtoggle, Const, Active, Const, Active)]
fn toggle(mut flag: bool, mut x: f32, mut n: u32) -> f32 {
    while n > 0 {
        if flag { x *= 2.; } else { x += 1.; }
        flag = !flag;
        n -= 1;
    }
    x
}

#[inline(never)]
fn scale_int(k: i16, x: f32) -> f32 {
    if k < 0 { x * (k as f32) } else { x }
}

#[autodiff_forward(dscale_int, Const, Dual, Dual)]
fn scale_control(k: i16, x: f32) -> f32 { scale_int(k, x) }

#[autodiff_reverse(rscale_int, Active, Const, Active)]
fn scale_u64(x: f64, k: u64) -> f64 {
    if k > 0x8000_0000_0000_0000 { x * (k as f64) } else { -x }
}

#[autodiff_reverse(rscale_loop, Active, Const, Active)]
fn scale_loop(mut x: f64, mut n: i32) -> f64 {
    while n < 0 {
        x *= n as f64;
        n += 1;
    }
    x
}

#[autodiff_forward(du64, Dual, Const, Dual)]
fn multiply_u64(x: f64, n: u64) -> f64 { x * n as f64 }

#[autodiff_reverse(rmatch, Active, Const, Active)]
fn match_input(x: f32, key: i8) -> f32 {
    match key {
        -1 => -x,
        0 => 5.,
        1 => x * x,
        _ => x,
    }
}

#[repr(C, align(32))]
struct Point { x: f64, y: f64, z: f64 }

#[autodiff_reverse(dpoint, Duplicated, Active)]
fn point_score(p: &Point) -> f64 { p.x + p.y * 2. + p.z * 3. }

struct Pair<T>(T, T);

#[autodiff_forward(dpair, 2, Dual, Dual)]
fn pair_product(p: &Pair<f32>) -> f32 { p.0 * p.1 }

struct Scalar { value: f32 }

#[autodiff_reverse(dscalar, Duplicated, Active)]
fn scalar_square(s: &Scalar) -> f32 { s.value * s.value }

#[repr(C)]
struct Samples {
    tag: i64,
    data: [f32; 1000],
    bias: [f32; 3],
}

#[autodiff_reverse(dsample, Duplicated, Active)]
fn sample(p: &Samples) -> f32 {
    p.data[0] * p.data[0] + p.data[999] + p.bias[0]
}

#[autodiff_forward(fsample, Dual, Dual)]
fn endpoints(p: &Samples) -> f32 { p.data[0] + p.data[999] }

// Padding before x and after suffix, with a recursive field that is
// neither copied nor traversed by the derivative.
#[repr(C, align(64))]
struct Record {
    prefix: u8,
    x: f64,
    child: Option<Box<Record>>,
    data: [f64; 7],
    suffix: u8,
}

fn record(x: f64, last: f64) -> Record {
    let mut data = [f64::from_bits(0x7ff8_0000_0000_002a); 7];
    data[6] = last;
    Record { prefix: 13, x, child: None, data, suffix: 31 }
}

#[autodiff_reverse(drecords, Duplicated, Duplicated, Active)]
fn records(left: &Record, right: &Record) -> f64 {
    left.x * right.data[6] + 2. * right.x
}

// Verify memory access as well as results. The interior pages belong to
// an ignored field and must never be faulted in by primal or shadow reads.
#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
mod cold_pages {
    use super::*;
    use core::ffi::c_void;
    unsafe extern "C" {
        fn mmap(addr: *mut c_void, size: usize, prot: i32, flags: i32, fd: i32, offset: i64) -> *mut c_void;
        fn munmap(addr: *mut c_void, size: usize) -> i32;
        fn madvise(addr: *mut c_void, size: usize, advice: i32) -> i32;
        fn mincore(addr: *mut c_void, size: usize, state: *mut u8) -> i32;
        fn getpagesize() -> i32;
    }

    #[repr(C, align(4096))]
    struct Sample { tag: u8, x: f64, ignored: [u8; 8 * 4096], data: [f64; 2] }

    #[autodiff_reverse(dscore, Duplicated, Active)]
    fn score(p: &Sample) -> f64 { p.x * p.data[1] }

    pub fn check() {
        // Linux x86-64 anonymous mappings are page-aligned and zero-filled.
        // Every field accepts all-zero bytes. Each reference is confined
        // to its own mapping and expires before the matching munmap.
        unsafe {
            assert_eq!(getpagesize(), 4096);
            let size = size_of::<Sample>();
            assert_eq!(size, 9 * 4096);
            let new = || {
                // PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS
                let p = mmap(std::ptr::null_mut(), size, 3, 0x22, -1, 0);
                assert_ne!(p as isize, -1);
                assert!(!p.is_null());
                p.cast::<Sample>()
            };
            let cold = |p: *mut Sample| {
                let mut state = [0u8; 9];
                mincore(p.cast(), size, state.as_mut_ptr()) == 0
                    && state[1..8].iter().all(|page| page & 1 == 0)
            };
            let p = new();
            let dp = new();
            // Linux MADV_NOHUGEPAGE before first touch prevents a large
            // page fault from marking untouched interior pages resident.
            let small_pages = madvise(p.cast(), size, 15) == 0 && madvise(dp.cast(), size, 15) == 0;
            (*p).x = 3.;
            (*p).data[1] = 5.;
            let measurable = small_pages && cold(p) && cold(dp);
            assert_eq!(dscore(&*p, &mut *dp, 2.), 15.);
            assert_eq!(((*dp).x, (*dp).data[1]), (10., 6.));
            if measurable {
                assert!(cold(p) && cold(dp));
                // A real access must change what the probe observes.
                std::ptr::read_volatile(p.cast::<u8>().add(4096));
                assert!(!cold(p));
            } else {
                eprintln!("autodiff: page residency unavailable");
            }
            assert_eq!(munmap(p.cast(), size), 0);
            assert_eq!(munmap(dp.cast(), size), 0);
        }
    }
}

#[derive(Debug,PartialEq)]
struct Axis { id: u8, pair: (f64, f64) }
struct Frame { records: [Axis; 2], tag: u32 }

#[autodiff_reverse(dframe, Duplicated, Active)]
fn frame(f: &Frame) -> f64 {
    f.records[0].pair.1 * f.records[1].pair.0 + f.records[0].pair.1
}

#[autodiff_forward(dinner, Dual, Dual)]
fn inner(x: &((f32, f32), [f32; 2])) -> f32 { x.0.1 * x.1[1] }

#[inline(never)]
fn borrow_arithmetic(x: &f32, y: &f32) -> f32 {
    x * y + x / y + x % y + (x + *y) + (*x - y) - (-x)
}

#[autodiff_forward(dborrow, Dual, Dual, Dual)]
fn borrow(x: &f32, y: &f32) -> f32 { borrow_arithmetic(x, y) }

#[autodiff_reverse(dborrow_square, Duplicated, Active)]
fn borrow_square(x: &f64) -> f64 { x * x }

#[autodiff_forward(dslice_forward, 2, Dual, Const, Dual)]
fn slice_forward(a: &[f64], i: usize) -> f64 { a[i] * a[1] }

#[autodiff_forward(jrefscale, Dual, Const, Dual)]
#[autodiff_reverse(rrefscale, Duplicated, Const, Active)]
fn refscale(x: &f64, scale: &f64) -> f64 { x * scale }

#[autodiff_forward(jcal, 2, Const, Dual, Const, Const, Dual, Const, Dual)]
#[autodiff_reverse(rcal, Const, Duplicated, Const, Const, Active, Const, Active)]
fn calibrate(w: &[f32; 3], x: &[f32], index: usize, affine: &(f32, f32), bias: f32, gain: &f32) -> f32 {
    w[index] * x[index] * affine.0 + *gain * bias + affine.1
}

// The df5_y signature in tests/pretty/autodiff/autodiff_forward.rs
// uses a shared Const slice and a Dual scalar with tangent-only output.
#[autodiff_forward(jcoefficient, Const, Dual, Const)]
fn coefficient(a: &[f64], x: f64) -> f64 { a[0] * x + a[1] }

#[autodiff_forward(jweighted, 2, Const, Dual, Const, Dual, Dual)]
#[autodiff_reverse(rweighted, Const, Duplicated, Const, Active, Active)]
fn weighted(w: &[f32], x: &[f32], i: usize, bias: f32) -> f32 {
    if i < x.len() { w[i] * x[i] + bias } else { bias }
}

#[autodiff_forward(jfixed_sum, 2, Const, Dual)]
fn fixed_sum(a: &[f64]) -> f64 { a.iter().sum() }

#[autodiff_reverse(dslice_reverse, Duplicated, Const, Active, Active)]
fn slice_reverse(a: &[f32], i: usize, scale: f32) -> f32 {
    if i < a.len() { a[i] * a[i] * scale } else { scale }
}


#[autodiff_reverse(dvec_sum, Duplicated, Active)]
fn vec_sum(a: &Vec<f32>) -> f32 { a.iter().sum() }

#[autodiff_forward(jvec_sum, 2, Dual, Dual)]
fn vec_forward(a: &Vec<f64>) -> f64 { a.iter().sum() }

#[autodiff_reverse(dvec_view, Duplicated, Active)]
#[autodiff_forward(jvec_view, Dual, Dual)]
fn vec_view(a: &Vec<f32>) -> f32 { a.as_slice().iter().sum() }

#[autodiff_reverse(dsum_reverse, Duplicated, Active)]
fn sum_reverse(a: &[f64]) -> f64 { a.iter().sum() }

#[autodiff_forward(dsum_forward, 2, Dual, Dual)]
fn sum_forward(a: &[f32]) -> f32 { a.iter().sum() }

#[inline(never)]
fn transfer(src: *const f32, dst: *mut f32, n: usize) {
    unsafe { std::ptr::copy_nonoverlapping(src, dst, n); }
}

#[autodiff_forward(dcopied, Dual, Dual)]
#[autodiff_reverse(rcopied, Duplicated, Active)]
fn copied(a: &[f32; 128]) -> f32 {
    let mut scratch = [0.; 128];
    transfer(a.as_ptr(), scratch.as_mut_ptr(), 128);
    scratch[2] * scratch[2] + scratch[127]
}

#[autodiff_forward(dfixed, Dual, Dual)]
#[autodiff_reverse(rfixed, Duplicated, Active)]
fn fixed(a: &[[f64; 3]; 2]) -> f64 {
    let mut sum = 1.;
    for j in 1..3 {
        for i in 0..2 {
            sum += a[i][j] * a[i][j];
        }
    }
    sum
}

#[autodiff_reverse(dpointer, Duplicated, Const, Active)]
fn pointer(p: *const f64, active: bool) -> f64 {
    if active { unsafe { *p * *p } } else { 5. }
}

#[autodiff_reverse(dmut_pointer, Duplicated, Active)]
fn mut_pointer(p: *mut f32) -> f32 { unsafe { *p + *p } }

#[autodiff_reverse(dboxed, Duplicated, Const, Active)]
fn boxed(x: &Box<f64>, active: bool) -> f64 {
    if active { **x * **x } else { 7. }
}

#[repr(C)]
struct Packet<T: ?Sized> { bias: f32, data: T }

#[autodiff_forward(dpacket, Dual, Dual)]
#[autodiff_reverse(rpacket, Duplicated, Active)]
fn packet(p: &Packet<[f32]>) -> f32 { p.bias + p.data.iter().sum::<f32>() }

#[autodiff_reverse(runits, Duplicated, Active)]
fn units(xs: &[()]) -> f64 { xs.len() as f64 }

#[autodiff_reverse(rhalf, Duplicated, Duplicated, Active)]
fn half(a: &f16, b: &f16) -> f16 { *a * *a - *a / *b + -*b }

#[autodiff_reverse(dquad, Duplicated, Active)]
fn quad(a: &f128) -> f128 { *a * *a }

#[autodiff_reverse(dwindows, 2, Duplicated, Const, Duplicated)]
fn windows(x: &[f32; 4], args: &[f32; 2], out: &mut [f32; 2]) {
    out[0] = x.iter().map(|v| args[1] * *v).sum();
    out[1] = x.windows(3).map(|w| args[0] * w[0] * w[2]).sum();
}

#[autodiff_reverse(rint, Duplicated, Active)]
fn integral(x: &i32) -> i32 { x * x }

#[autodiff_reverse(rwide_signed, Duplicated, Active)]
fn wide_signed(x: &i128) -> i128 { *x * 3 }

#[autodiff_reverse(rwide_unsigned, Duplicated, Active)]
#[autodiff_reverse(rwide_only, Duplicated, ActiveOnly)]
fn wide_unsigned(x: &u128) -> u128 { *x * *x }

#[autodiff_reverse(runsigned, Duplicated, Duplicated, Active)]
fn unsigned(x: &u16, y: &u16) -> u16 { *x * *y + *x }

struct Model { a: f64, b: f64 }
impl Model {
    #[autodiff_reverse(dcost, Duplicated, Duplicated, Duplicated)]
    fn cost(&self, xs: &[f64], out: &mut f64) { *out = self.a + self.b * xs[0].sqrt(); }

    #[autodiff_forward(dscale, Const, Dual, Dual)]
    fn scale(&self, x: f64) -> f64 { self.a + self.b * x }
}

trait Score {
    fn score(&self, x: f64) -> f64;
    fn dscore(&self, x: f64, seed: f64) -> (f64, f64);
}
impl Score for Model {
    #[autodiff_reverse(dscore, Const, Active, Active)]
    fn score(&self, x: f64) -> f64 { self.a * x * x + self.b }
}

#[autodiff_forward(dgeneric, Dual, Dual)]
#[autodiff_reverse(rgeneric, Duplicated, Active)]
fn generic<T: Copy + std::ops::Mul<Output = T> + std::ops::Add<Output = T>>(x: &T) -> T {
    *x * *x + *x
}

#[autodiff_reverse(rpromote, Active, Active, Active)]
fn promote(x: f32, y: f32) -> f64 { (x * x * y) as f64 }

#[autodiff_reverse(rroundtrip, Active, Active, Active)]
fn roundtrip(x: f64, y: f32) -> f64 { ((x as f32) * y) as f64 }

#[autodiff_forward(droundtrip, Dual, Dual, Dual)]
fn expand(x: f64, y: f32) -> f64 { ((x as f32) * y) as f64 }

#[autodiff_reverse(rignored, Active, Active, Active)]
fn unused_float(x: f64, _y: f32) -> f64 { x * x }

#[autodiff_reverse(dscratch, Duplicated, Duplicated)]
fn scratch(x: &[f64; 3], out: &mut f64) {
    let mut tmp = [1.; 4];
    tmp[0] = x[0];
    tmp[1] = x[1] * x[2];
    tmp[2] = x[1].powi(2) * x[0];
    *out = tmp.iter().sum();
}

#[derive(Clone, Copy)]
struct DualInput { x: f32, y: (f32, f32) }

#[autodiff_forward(drecord_value, Dual, Dual)]
fn record_value(i: DualInput) -> f32 { i.x + i.y.0 * i.y.1 }

#[autodiff_forward(dtuple_value, Dual, Dual)]
fn tuple_value(i: (f32, f32)) -> f32 { i.0 * i.1 }

#[autodiff_forward(dref_pair, Dual, Dual)]
fn ref_pair(i: (&f32, &f32)) -> f32 { i.0 * i.1 }

#[derive(Clone, Copy)]
struct Direction<'a> { scale: f64, terms: (&'a f64, [f64; 2]), _pad: u8 }

#[autodiff_forward(dmix, 2, Dual, Dual)]
fn mix(i: Direction<'_>) -> f64 { i.scale * *i.terms.0 + i.terms.1[0] * i.terms.1[1] }

#[autodiff_forward(dgeneric_pair, 2, Dual, Dual)]
fn generic_pair<T: Copy + std::ops::Mul<Output = T>>(x: &(T, T)) -> T { x.0 * x.1 }

#[autodiff_forward(dwrite, 2, Dual, Dual)]
#[autodiff_forward(dpacked, 2, Dualv, Dualv)]
fn write(x: &[f64], y: &mut [f64]) {
    assert!(x.len() >= 2);
    assert!(y.len() >= 2);
    y[0] = x[0] * x[1];
    y[1] = x[0] - x[1];
}

#[inline(never)]
fn maybe_square<T: Copy + std::ops::Mul<Output=T>, const SQUARE: bool>(x: T) -> T {
    if SQUARE { x * x } else { x }
}

#[autodiff_forward(dcomposed, Dual, Dual)]
#[autodiff_reverse(rcomposed, Active, Active)]
fn composed<T: Copy + std::ops::Mul<Output=T> + std::ops::Add<Output=T>>(x: T) -> T {
    maybe_square::<T, true>(x) + maybe_square::<T, false>(x)
}

#[autodiff_forward(dselect_pair, 2, Dual, Const, Dual)]
fn select_pair(x: (&f64, &f64), left: bool) -> f64 {
    if left { x.0 * x.0 } else { x.1 * x.1 }
}

#[inline(never)]
fn choose_power<T: Copy + std::ops::Mul<Output=T>>(x: T, square: bool) -> T {
    if square { x * x } else { x }
}

#[autodiff_reverse(rbranches, Active, Const, Active)]
fn branches<T: Copy + std::ops::Mul<Output=T> + std::ops::Add<Output=T>>(x: T, b: bool) -> T {
    choose_power(x, b) + choose_power(x, !b)
}

struct Powers<T>(std::marker::PhantomData<T>);
impl<T: Copy + std::ops::Mul<Output = T>> Powers<T> {
    #[inline(never)]
    fn square(x: T) -> T { x * x }
}

#[inline(never)]
fn ptr_square(x: f64) -> f64 { x * x }

#[autodiff_forward(dvia_ptr, Dual, Dual)]
#[autodiff_reverse(rvia_ptr, Active, Active)]
fn via_ptr(x: f64) -> f64 {
    let original: fn(f64) -> f64 = ptr_square;
    let copy = original;
    copy(x) + x
}

#[autodiff_forward(dvia_method, Dual, Dual)]
#[autodiff_reverse(rvia_method, Active, Active)]
fn via_method<T: Copy + std::ops::Mul<Output = T>>(x: T) -> T {
    let f: fn(T) -> T = Powers::<T>::square;
    f(x) * Powers::<T>::square(x)
}

#[autodiff_forward(dcall_constant, 2, Dual, Dual)]
#[autodiff_reverse(rcall_constant, Active, Active)]
fn call_constant(x: f64) -> f64 {
    const OP: fn(f64) -> f64 = Powers::<f64>::square;
    let other: fn(f64) -> f64 = Powers::<f64>::square;
    OP(x) + other(x)
}

#[autodiff_forward(dvalley, 2, Dual, Dual, Dual)]
fn valley(x: f64, y: f64, out: &mut f64) {
    *out = (1.0 - x).powi(2) + 100.0 * (y - x.powi(2)).powi(2);
}

#[autodiff_forward(dupdate_if, 2, Dual, Const, Dual)]
fn update_if(x: f32, yes: bool, out: &mut f32) {
    if yes { *out *= x; }
}

#[autodiff_forward(dstore_single, Dual, Dual)]
fn store_single(x: f32, out: &mut f32) { *out = x * x; }

fn outer_tangent(x: f64, seed: f64) -> f64 {
    #[autodiff_forward(dnested, Dual, Const)]
    fn nested(y: f64) -> f64 { y * y }
    dnested(x, seed)
}

#[autodiff_reverse(rpoly_hessian, Duplicated, Duplicated)]
fn poly_hessian(x: &[f32; 2], y: &mut f32) {
    *y = x[0] * x[0] * x[1] + x[0] * x[1] - 2. * x[1];
}

#[autodiff_forward(hpoly_hessian, Dual, Dual, Dual, Dual)]
fn pullback(x: &[f32; 2], g: &mut [f32; 2], y: &mut f32, seed: &mut f32) {
    rpoly_hessian(x, g, y, seed);
}

fn main() {
    match std::env::args().nth(1).as_deref() {
        Some("udiv-zero") => { black_box(ddiv(2., 1., 3, black_box(0))); }
        Some("div-zero") => { black_box(jquot(2., 1., -5, black_box(0))); }
        Some("rem-zero") => { black_box(rint_rem(2., -5, black_box(0), 1.)); }
        Some("div-overflow") => { black_box(rquot(2., i32::MIN, black_box(-1), 1.)); }
        Some("rem-overflow") => { black_box(jint_rem(2., 1., i32::MIN, black_box(-1))); }
        Some("loop-rem-zero") => { black_box(jdigits(2., 1., 123, black_box(0))); }
        _ => {}
    }
    assert_eq!(ddiv(2., 1., 3, black_box(4)), (0., 0.));
    assert_eq!(ddiv(2., 3., 255, black_box(7)), (72., 108.));
    for (n, m) in [(-17, 5), (17, -5), (-17, -5), (i32::MIN, 1), (17, 5)] {
        let q = (n / m) as f64;
        let r = (n % m) as f64;
        assert_eq!(jquot(2., 3., black_box(n), m), (2. * q, 3. * q));
        assert_eq!(rquot(2., black_box(n), m, 3.), (2. * q, 3. * q));
        assert_eq!(jint_rem(2., 3., black_box(n), m), (2. * r, 3. * r));
        assert_eq!(rint_rem(2., black_box(n), m, 3.), (2. * r, 3. * r));
    }
    assert_eq!(jdigits(2., 3., black_box(1234), 10), (20., 30.));
    assert_eq!(rdigits(2., black_box(1234), 10, 3.), (20., 30.));
    assert_eq!(rdigits(2., black_box(0), 0, 3.), (0., 0.));
    normal32::run();
    normal64::run();
    match std::env::args().nth(1).as_deref() {
        Some("clamp-order") => { black_box(rclip(black_box(0.), 2., 1., 1.)); }
        Some("clamp-nan") => { black_box(jclip(0., 1., 0., 1., black_box(f64::NAN), 1.)); }
        _ => {}
    }
    for (x, value, tangent, gradient) in [
        (-2., -1., 3., (0., 7., 0.)),
        (-1., -1., 2., (7., 0., 0.)),
        (0.5, 0.5, 2., (7., 0., 0.)),
        (1., 1., 2., (7., 0., 0.)),
        (2., 1., 5., (0., 0., 7.)),
    ] {
        assert_eq!(jclip(black_box(x), 2., -1., 3., 1., 5.), (value, tangent));
        let (p, dx, dl, dh) = rclip(black_box(x), -1., 1., 7.);
        assert_eq!(p, value);
        assert_eq!((dx, dl, dh), gradient);
    }
    let (p, d) = jclip(black_box(-0.), 2., 0., f64::INFINITY, 0., f64::NAN);
    assert_eq!(p.to_bits(), (-0.0f64).to_bits());
    assert_eq!(d, 2.);
    let (p, dx, dl, dh) = rclip(black_box(f64::NAN), -1., 1., 3.);
    assert!(p.is_nan());
    assert_eq!((dx, dl, dh), (3., 0., 0.));
    assert_eq!(rclip(black_box(2.), 1., 1., 3.), (1., 0., 0., 3.));
    assert_eq!(junit_clip(black_box(1.), -2.), (1., -2.));
    assert_eq!(runit_clip(black_box(f32::NEG_INFINITY), f32::INFINITY), (-1., 0.));
    // At (2,3), gradient = (15,4), Hessian = [[6,5],[5,0]].
    // For v = (3,-2), H v = (8,15). Include nonzero s, ds, g and dg.
    let (mut y, mut dy, mut seed, mut dseed) = (f32::NAN, f32::NAN, 2., -1.);
    let (mut g, mut dg) = ([1., 2.], [-1., 3.]);
    hpoly_hessian(&[2., 3.], &[3., -2.], &mut g, &mut dg,
                  &mut y, &mut dy, &mut seed, &mut dseed);
    assert_eq!((y, dy, seed, dseed), (12., 37., 0., 0.));
    assert_eq!((g, dg), ([31., 10.], [0., 29.]));
    // Zero seed still propagates the seed tangent times the gradient.
    dseed = 2.;
    hpoly_hessian(&[2., 3.], &[0., 0.], &mut g, &mut dg,
                  &mut y, &mut dy, &mut seed, &mut dseed);
    assert_eq!((y, dy, seed, dseed), (12., 0., 0., 0.));
    assert_eq!((g, dg), ([31., 10.], [30., 37.]));
    assert_eq!(outer_tangent(3.14, 1.), 6.28);
    assert_eq!(outer_tangent(-2., 3.), -12.);
    assert_eq!(outer_tangent(5., 0.), 0.);
    // Check each partial of the Rosenbrock function independently.
    for (x, y) in [(1., 3.), (1., 1.), (-2., 1.), (0., -1.), (0.5, 2.)] {
        let (mut z, mut dx, mut dy) = (f64::NAN, f64::NAN, f64::NAN);
        dvalley(x, 1., 0., y, 0., 1., &mut z, &mut dx, &mut dy);
        let r = y - x*x;
        assert_eq!((z, dx, dy), ((x-1.)*(x-1.) + 100.*r*r, 2.*(x-1.) - 400.*x*r, 200.*r));
    }
    let (mut z, mut da, mut db) = (3., 4., -2.);
    dupdate_if(f32::NAN, 5., -1., false, &mut z, &mut da, &mut db);
    assert_eq!((z, da, db), (3., 4., -2.));
    dupdate_if(2., 5., -1., true, &mut z, &mut da, &mut db);
    assert_eq!((z, da, db), (6., 23., -7.));
    dstore_single(-3., 4., &mut z, &mut da);
    assert_eq!((z, da), (9., -24.));
    // For f(x) = 2*x*x the exact slope is 4*x. All these dyadic
    // finite points and their analytical derivatives are exact in f64.
    for i in -256..=256 {
        let x = black_box(f64::from(i) / 8.);
        assert_eq!(dcall_constant(x, 3., -7.), [2.*x*x, 12.*x, -28.*x]);
        assert_eq!(rcall_constant(x, -0.5), (2.*x*x, -2.*x));
    }
    for x in [f64::NEG_INFINITY, f64::INFINITY] {
        assert_eq!(dcall_constant(x, 3., -7.), [f64::INFINITY, x, -x]);
        assert_eq!(rcall_constant(x, -0.5), (f64::INFINITY, -x));
    }
    assert!(dcall_constant(f64::NAN, 3., -7.).into_iter().all(|n| n.is_nan()));
    assert!(rcall_constant(f64::NAN, 1.).1.is_nan());
    assert_eq!(rcall_constant(-0., 3.), (0., 0.));
    assert_eq!(dvia_ptr(-3., 2.), (6., -10.));
    assert_eq!(rvia_ptr(-0.5, 3.), (-0.25, 0.));
    assert_eq!(dvia_method::<f32>(-2., 3.), (16., -96.));
    assert_eq!(rvia_method::<f64>(2., 0.5), (16., 16.));
    assert_eq!(rvia_method::<f32>(-0., 4.), (0., 0.));
    let nan = f64::NAN;
    assert_eq!(dselect_pair((&3., &nan), (&1., &nan), (&2., &nan), true), [9., 6., 12.]);
    assert_eq!(dselect_pair((&nan, &3.), (&nan, &4.), (&nan, &5.), false), [9., 24., 30.]);
    assert_eq!(rbranches::<f32>(3., true, 2.), (12., 14.));
    assert_eq!(rbranches::<f64>(-2., false, 3.), (2., -9.));
    assert_eq!(dcomposed::<f32>(3., 2.), (12., 14.));
    assert_eq!(rcomposed::<f64>(-2., 3.), (2., -9.));
    let a = Direction { scale: 2., terms: (&3., [4., 5.]), _pad: 255 };
    let b = Direction { scale: 1., terms: (&0., [0., 1.]), _pad: 0 };
    let c = Direction { scale: 0., terms: (&2., [1., 0.]), _pad: 0 };
    assert_eq!(dmix(a, b, c), [26., 7., 9.]);
    assert_eq!(dgeneric_pair::<f32>(&(2., 3.), &(1., 0.), &(0., 1.)), [6., 3., 2.]);
    assert_eq!(dgeneric_pair::<f64>(&(4., 7.), &(1., 2.), &(2., 1.)), [28., 15., 18.]);
    let x = [2., 3., 10.];
    let mut y = [42.; 3];
    let mut dx = [11.; 3];
    let mut dy = [12.; 3];
    dwrite(&x, &[1., 0., 5.], &[0., 1., 6.], &mut y, &mut dx, &mut dy);
    assert_eq!(y, [6., -1., 42.]);
    assert_eq!(dx, [3., 1., 11.]);
    assert_eq!(dy, [2., -1., 12.]);
    let mut packed = [13.; 6];
    dpacked(&x, &[1., 0., 5., 0., 1., 6.], &mut y, &mut packed);
    assert_eq!(packed, [3., 1., 13., 2., -1., 13.]);
    match std::env::args().nth(1).as_deref() {
        Some("store-input") => dwrite(&x, &[1., 0.], &[0.], &mut y, &mut dx, &mut dy),
        Some("store-output") => dwrite(&x, &[1., 0.], &[0., 1.], &mut y, &mut dx, &mut dy[..1]),
        _ => {}
    }
    assert_eq!(dref_pair((&2., &3.), (&5., &7.)), (6., 29.));
    assert_eq!(drecord_value(DualInput { x: 2., y: (3., 4.) },
                             DualInput { x: 5., y: (6., 7.) }), (14., 50.));
    assert_eq!(dtuple_value((2., 3.), (5., 7.)), (6., 29.));
    let mut scratch_grad = [1., 2., 3.];
    let (mut result, mut seed) = (0., 2.);
    dscratch(&[2., 3., 4.], &mut scratch_grad, &mut result, &mut seed);
    assert_eq!((result, seed, scratch_grad), (33., 0., [21., 34., 9.]));
    assert_eq!(rpromote(3., 2.5, 2.), (22.5_f64, 30.0_f32, 18.0_f32));
    assert_eq!(rroundtrip(3., 4., 0.5), (12.0_f64, 2.0_f64, 1.5_f32));
    assert_eq!(droundtrip(3., 2., 4., 1.), (12.0_f64, 11.0_f64));
    assert_eq!(rignored(2., f32::NAN, 1.), (4.0_f64, 4.0_f64, 0.0_f32));
    assert_eq!(dgeneric::<f32>(&3., &2.), (12., 14.));
    assert_eq!(dgeneric::<f64>(&(-2.), &3.), (2., -9.));
    let mut direction = 5.;
    assert_eq!(rgeneric::<f64>(&3., &mut direction, 2.), 12.);
    assert_eq!(direction, 19.);
    let model = Model { a: 3., b: 4. };
    let mut derivative = Model { a: 1., b: 2. };
    let (mut value, mut seed, mut gx) = (0., 3., [1.]);
    model.dcost(&mut derivative, &[4.], &mut gx, &mut value, &mut seed);
    assert_eq!((value, seed, gx), (11., 0., [4.]));
    assert_eq!((derivative.a, derivative.b), (4., 8.));
    assert_eq!(model.dscale(2., 5.), (11., 20.));
    assert_eq!(model.dscore(2., 3.), (16., 36.));
    let mut signed = i128::MIN + 7;
    let mut unsigned = u128::MAX - 7;
    let x = black_box(-(1i128 << 96));
    let y = black_box(1u128 << 63);
    assert_eq!(rwide_signed(&x, &mut signed, i128::MIN), -(3i128 << 96));
    assert_eq!(rwide_unsigned(&y, &mut unsigned, u128::MAX), 1u128 << 126);
    rwide_only(&y, &mut unsigned, 3);
    assert_eq!((signed, unsigned), (i128::MIN + 7, u128::MAX - 7));
    if std::env::args().nth(1).as_deref() == Some("wide-overflow") {
        assert_eq!(rwide_unsigned(&black_box(u128::MAX), &mut unsigned, 7), 1);
        assert_eq!(unsigned, u128::MAX - 7);
        return;
    }
    let mut d = 19;
    assert_eq!(rint(&black_box(5), &mut d, 3), 25);
    assert_eq!(d, 19);
    let (mut left, mut right) = (7, 8);
    assert_eq!(runsigned(&2, &mut left, &3, &mut right, 4), 8);
    assert_eq!((left, right), (7, 8));
    if std::env::args().nth(1).as_deref() == Some("integer-overflow") {
        assert_eq!(rint(&black_box(i32::MAX), &mut d, 3), 1);
        return;
    }
    let mut out = [99.; 2];
    let (mut dx, mut dx2) = ([1.; 4], [2.; 4]);
    let (mut seed, mut seed2) = ([2., -1.], [0., 3.]);
    dwindows(&[1., 2., 3., 4.], &mut dx, &mut dx2, &[2., 3.], &mut out, &mut seed, &mut seed2);
    assert_eq!(out, [30., 22.]);
    assert_eq!(dx, [1., -1., 5., 3.]);
    assert_eq!(dx2, [20., 26., 8., 14.]);
    assert_eq!((seed, seed2), ([0.; 2], [0.; 2]));
    let (mut da, mut db) = (1.0_f16, 3.0_f16);
    assert!(rhalf(&3., &mut da, &2., &mut db, 4.) == 5.5);
    assert!(da == 23. && db == 2.);
    let x = black_box(1.0_f128 + f128::EPSILON);
    let mut dx = 0.0_f128;
    assert!(dquad(&x, &mut dx, 1.) == x * x);
    assert!(dx == 2. * x && dx > 2.);
    let packet = Packet { bias: 2., data: [1., -2., 4.] };
    let mut shadow = Packet { bias: 4., data: [1., 2., 3.] };
    assert_eq!(dpacket(&packet, &shadow), (5., 10.));
    assert_eq!(rpacket(&packet, &mut shadow, -3.), 5.);
    assert_eq!((shadow.bias, shadow.data), (1., [-2., -1., 0.]));
    let empty = Packet { bias: 9., data: [] };
    let mut de = Packet { bias: 1., data: [] };
    assert_eq!(rpacket(&empty, &mut de, 2.), 9.);
    assert_eq!(de.bias, 3.);
    assert_eq!(runits(&[(); 17], &mut [(); 17], f64::NAN), 17.);
    let primal = Box::new(-3.);
    let mut grad = Box::new(1.);
    assert_eq!(dboxed(&primal, &mut grad, black_box(true), 2.), 9.);
    assert_eq!((*primal, *grad), (-3., -11.));
    assert_eq!(dboxed(&primal, &mut grad, black_box(false), f64::NAN), 7.);
    assert_eq!(*grad, -11.);
    let mut gradient = 4.;
    assert_eq!(dpointer(&3., &mut gradient, black_box(true), 2.), 9.);
    assert_eq!(gradient, 16.);
    assert_eq!(dpointer(std::ptr::null(), std::ptr::null_mut(), black_box(false), 1.), 5.);
    let mut p = -3.;
    let mut dp = 1.;
    assert_eq!(dmut_pointer(&mut p, &mut dp, -2.), -6.);
    assert_eq!((p, dp), (-3., -3.));
    let a = [[f64::NAN, 1., 2.], [f64::NAN, -3., 4.]];
    let mut da = [[7., 2., 1.], [8., 4., 3.]];
    assert_eq!(dfixed(&a, &da), (31., 8.));
    assert_eq!(rfixed(&a, &mut da, 2.), 31.);
    assert_eq!(da, [[7., 6., 9.], [8., -8., 19.]]);
    let mut source = [f32::NAN; 128];
    source[2] = 4.;
    source[127] = -3.;
    let mut direction = [1.; 128];
    direction[127] = 3.;
    assert_eq!(dcopied(&source, &direction), (13., 11.));
    assert_eq!(rcopied(&source, &mut direction, 2.), 13.);
    let mut expected = [1.; 128];
    expected[2] = 17.;
    expected[127] = 5.;
    assert_eq!(direction, expected);
    let mut gradient = [1., 2., 3., 4.];
    let mut xs = Vec::with_capacity(16);
    xs.extend([1., 2.]);
    let mut dxs = vec![4., -2., 8.];
    assert_eq!(dvec_sum(&xs, &mut dxs, -3.), 3.);
    assert_eq!(dxs, [1., -5., 8.]);
    assert_eq!(dvec_sum(&Vec::new(), &mut dxs, 1.).to_bits(), (-0f32).to_bits());
    assert_eq!(dxs, [1., -5., 8.]);
    assert!(dvec_sum(&vec![f32::NAN], &mut dxs, 2.).is_nan());
    assert_eq!(dxs, [3., -5., 8.]);
    assert_eq!(jvec_view(&xs, &dxs), (3., -2.));
    assert_eq!(dvec_view(&xs, &mut dxs, 4.), 3.);
    assert_eq!(dxs, [7., -1., 8.]);
    assert_eq!(jvec_sum(&vec![3., 5.], &vec![1., 2.], &vec![-2., 8., 9.]), [8., 3., 6.]);
    if std::env::args().nth(1).as_deref() == Some("vector-shadow") {
        dxs.truncate(1);
        black_box(dvec_sum(&xs, &mut dxs, 1.));
    }
    assert_eq!(dsum_reverse(&[3., -2., 5.], &mut gradient, -2.), 6.);
    assert_eq!(gradient, [-1., 0., 1., 4.]);
    assert_eq!(dsum_reverse(&[], &mut [], 3.).to_bits(), (-0f64).to_bits());
    assert_eq!(dsum_forward(&[2., 4., -1.], &[1., 2., 3.], &[2., -5., -4.]), [5., 6., -7.]);
    assert_eq!(dsum_forward(&[], &[], &[]), [0., 0., 0.]);
    assert!(dsum_reverse(&[f64::NAN], &mut gradient, 1.).is_nan());
    assert_eq!(gradient, [0., 0., 1., 4.]);
    assert_eq!(jrefscale(&3., &7., &-2.), (-6., -14.));
    let mut ds = 2.;
    assert_eq!(rrefscale(&3., &mut ds, &-2., 0.5), -6.);
    assert_eq!(ds, 1.);
    let weights = [f32::NAN, 2., f32::INFINITY];
    let x = [1., 3., 8., 5.];
    let affine = (4., -1.);
    let mut dx = [1., 2., 3., 4.];
    assert_eq!(jcal(&weights, &x, &[1., 2.], &[2., 3.], black_box(1),
                    &affine, 3., 2., 1., &-2.), [17., 12., 22.]);
    assert_eq!(rcal(&weights, &x, &mut dx, black_box(1), &affine, 3., &-2., -2.), (17., 4.));
    assert_eq!(dx, [1., -14., 3., 4.]);
    if std::env::args().nth(1).as_deref() == Some("const-array") {
        black_box(rcal(&weights, &x, &mut dx, black_box(3), &affine, 3., &-2., -2.));
    }
    assert_eq!(jcoefficient(&[2., 4.], 3., -1.), -2.);
    let weights = [f32::NAN, 3.];
    let data = [4., -2.];
    let mut shadow_data = [5., 7.];
    assert_eq!(jweighted(&weights, &data, &[1., 3.], &[4., -2.], black_box(1),
                         8., -1., 1.), [2., 8., -5.]);
    assert_eq!(rweighted(&weights, &data, &mut shadow_data, black_box(1), 8., -2.), (2., -2.));
    assert_eq!(shadow_data, [5., 1.]);
    assert_eq!(rweighted(&[], &[], &mut [], black_box(0), 4., 3.), (4., 3.));
    assert_eq!(jfixed_sum(&[3., 4.]), [7., 0., 0.]);
    assert_eq!(jfixed_sum(&[])[0].to_bits(), (-0.0f64).to_bits());
    assert_eq!(jfixed_sum(&[f64::NAN])[1..], [0., 0.]);
    if std::env::args().nth(1).as_deref() == Some("const-slice") {
        black_box(rweighted(&weights[..1], &data, &mut shadow_data, black_box(1), 8., -2.));
    }
    if std::env::args().nth(1).as_deref() == Some("slice-sum") {
        black_box(dsum_reverse(&[1., 2.], &mut gradient[..1], 1.));
    }
    let mut dx = [1., 2., 3.];
    let arr = [2., 3., 5.];
    assert_eq!(dslice_reverse(&arr, &mut dx, black_box(1), 4., 2.), (36., 18.));
    assert_eq!(dx, [1., 50., 3.]);
    assert_eq!(dslice_reverse(&[], &mut [], black_box(0), 4., 2.), (4., 2.));
    assert_eq!(dslice_forward(&[2., 3., 5.], &[1., 2., 3.], &[-1., 4., f64::NAN], black_box(0)),
               [6., 7., 5.]);
    match std::env::args().nth(1).as_deref() {
        Some("slice-shadow") => { black_box(dslice_reverse(&arr, &mut dx[..1], 1, 4., 2.)); }
        Some("slice-primal") => { black_box(dslice_forward(&[2.], &[1., 2.], &[1., 2.], 0)); }
        Some("slice-direction") => { black_box(dslice_forward(&[2., 3.], &[1., 2.], &[1.], 0)); }
        _ => {}
    }
    assert_eq!(dborrow(&5., &2., &2., &4.), (28.5, 20.));
    let mut derivative = 1.;
    assert_eq!(dborrow_square(&3., &mut derivative, 2.), 9.);
    assert_eq!(derivative, 13.);
    let f = Frame { records: [Axis { id: 1, pair: (2., 3.) }, Axis { id: 2, pair: (5., 7.) }], tag: 8 };
    let mut df = Frame { records: [Axis { id: 3, pair: (1., 4.) }, Axis { id: 4, pair: (7., 9.) }], tag: 16 };
    assert_eq!(dframe(&f, &mut df, 2.), 18.);
    assert_eq!(df.records, [Axis { id: 3, pair: (1., 16.) }, Axis { id: 4, pair: (13., 9.) }]);
    assert_eq!(df.tag, 16);
    assert_eq!(dinner(&((1., 2.), [3., 4.]), &((0., 3.), [0., 1.])), (8., 14.));
    #[cfg(all(target_os = "linux", target_arch = "x86_64"))]
    cold_pages::check();
    let shared = record(3., 5.);
    let mut left = record(1., 2.);
    let mut right = record(4., 6.);
    right.child = Some(Box::new(record(7., 8.)));
    // One borrowed primal may occur twice with independent mutable shadows.
    for _ in 0..2 {
        assert_eq!(drecords(&shared, &mut left, &shared, &mut right, 2.), 21.);
    }
    assert_eq!((left.x, left.data[6], right.x, right.data[6]), (21., 2., 12., 18.));
    assert_eq!((shared.x, shared.data[6]), (3., 5.));
    assert!(left.child.is_none());
    let child = right.child.as_deref().unwrap();
    assert_eq!((child.x, child.data[6]), (7., 8.));
    for r in [&shared, &left, &right, child] {
        assert_eq!((r.prefix, r.suffix), (13, 31));
        assert!(r.data[..6].iter().all(|x| x.to_bits() == 0x7ff8_0000_0000_002a));
    }
    let p = Samples { tag: 42, data: [3.; 1000], bias: [1.; 3] };
    let mut shadow = Samples { tag: 7, data: [5.; 1000], bias: [9.; 3] };
    assert_eq!(fsample(&p, &shadow), (6., 10.));
    assert_eq!(dsample(&p, &mut shadow, 2.), 13.);
    assert_eq!(shadow.tag, 7);
    assert_eq!(shadow.data[0], 17.);
    assert_eq!(shadow.data[999], 7.);
    assert!(shadow.data[1..999].iter().all(|&value| value == 5.));
    assert_eq!(shadow.bias, [11., 9., 9.]);
    let mut dp = Point { x: 4., y: 5., z: 6. };
    assert_eq!(dpoint(&Point { x: 1., y: 2., z: 3. }, &mut dp, 2.), 14.);
    assert_eq!((dp.x, dp.y, dp.z), (6., 9., 12.));
    assert_eq!(dpair(&Pair(2., 3.), &Pair(1., 0.), &Pair(0., 1.)), [6., 3., 2.]);
    let mut ds = Scalar { value: 0. };
    assert_eq!(dscalar(&Scalar { value: 7. }, &mut ds, 1.), 49.);
    assert_eq!(ds.value, 14.);
    assert_eq!(du64(black_box(2.), 1., 3), (6., 3.));
    for (key, expected) in [(-1, (-3., -2.)), (0, (5., 0.)), (1, (9., 12.)), (127, (3., 2.))] {
        assert_eq!(rmatch(3., black_box(key), 2.), expected);
    }
    assert_eq!(dscale_int(black_box(-3), 2., 4.), (-6., -12.));
    assert_eq!(dscale_int(black_box(1), 2., 4.), (2., 4.));
    assert_eq!(rscale_int(2., black_box(u64::MAX), 3.), (2. * u64::MAX as f64, 3. * u64::MAX as f64));
    assert_eq!(rscale_int(2., black_box(1 << 63), 3.), (-2., -3.));
    assert_eq!(rscale_loop(2., black_box(-3), 3.), (-12., -18.));
    assert_eq!(rscale_loop(2., black_box(0), 3.), (2., 3.));
    assert_eq!(dbranch(black_box(true), 3., 2., -1.), [9., 12., -6.]);
    assert_eq!(dbranch(black_box(false), 3., 2., -1.), [-3., -2., 1.]);
    assert_eq!(rbranch(black_box(f64::NAN), black_box(false), 2., 3.), (2., 0., 3.));
    assert_eq!(rbranch(black_box(5.), black_box(true), 2., 3.), (10., 6., 15.));
    assert_eq!(rtoggle(black_box(true), 2., 3, 2.), (10., 8.));
    assert_eq!(rtoggle(black_box(false), 2., 3, 2.), (7., 4.));
    for x in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        assert_eq!(rlimit(black_box(x), 2., 1.), (2., 0., 1.));
    }
    assert_eq!(rlimit(black_box(2.), 2., 1.), (6., 0., 3.));
    assert_eq!(dlimit(black_box(2.), 1.), (f32::INFINITY, 0.));
    // An active user-supplied zero seed must still multiply the infinity.
    assert!(dlimit(black_box(0.5), 0.).1.is_nan());
    assert_eq!(rloop_limit(black_box(2.), 1, f32::INFINITY), (1., 0.));
    assert_eq!(rloop_limit(black_box(0.5), 1, 2.), (0.5, 2.));
    // Construct signed quiet NaNs directly to avoid arithmetic changing their sign.
    for x in [0., 2., f32::INFINITY, f32::from_bits(0x7fc0_0001)] {
        let neg = f32::from_bits(x.to_bits() | (1 << 31));
        assert_eq!(dpositive(black_box(x), f32::NAN, 3., 2.), (3., 2.));
        assert_eq!(dpositive(black_box(neg), f32::NAN, 3., 2.), (-3., -2.));
    }
    for x in [0., 2., f64::INFINITY, f64::from_bits(0x7ff8_0000_0000_0001)] {
        let neg = f64::from_bits(x.to_bits() | (1 << 63));
        assert_eq!(rnegative(black_box(x), 3., 2.), (3., 0., 2.));
        assert_eq!(rnegative(black_box(neg), 3., 2.), (-3., 0., -2.));
    }
    assert_eq!(dchecked(black_box(2.), 3., 2), (8., 12.));
    assert_eq!(dchecked(black_box(f32::NAN), 3., 2), (4., 0.));
    for (x, slope) in [(f32::NAN, 1.), (f32::INFINITY, 2.), (f32::NEG_INFINITY, 2.), (0., 3.)] {
        assert_eq!(dclass(black_box(x), f32::NAN, 3., 2.), (3. * slope, 2. * slope));
    }
    for x in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY, -0.] {
        assert_eq!(rclass(black_box(x), 3., 2.), (3., 0., 2.));
    }
    assert_eq!(rclass(black_box(-2.), 3., 2.), (-6., 6., -4.));
    assert_eq!(dlit(black_box(-2.), 2.), (2., -2.));
    assert_eq!(dlit(black_box(0.5), 2.), (0.25, 2.));
    assert_eq!(dlit(black_box(1.), 2.), (-1., -2.));
    assert_eq!(rlit(black_box(2.), 3.), (4., 12.));
    assert_eq!(rlit(black_box(f32::NAN), 3.), (4., 0.));
    for (x, y, slope) in [(2., 3., 24.), (-2., 3., 10.), (2., -3., 20.), (-2., -3., 24.)] {
        assert_eq!(dorder(black_box(x), 1., black_box(y), 2.), (slope * y, slope * 2.));
    }
    for (x, y, expected) in [
        (2., 3., (9., 24.)), (-2., 3., (17., 0.)), (2., -3., (17., 0.)),
        (-2., -3., (9., -24.)), (f32::NAN, 3., (17., 0.)),
    ] {
        assert_eq!(dsame(black_box(x), 1., black_box(y), 4.), expected);
    }
    for (x, y, expected) in [
        (2., 3., (17., 0., 0.)), (-2., 3., (9., 0., 12.)), (2., -3., (9., 0., -12.)),
        (-2., -3., (17., 0., 0.)), (f64::NAN, 3., (9., 0., 12.)),
    ] {
        assert_eq!(rdiverge(black_box(x), black_box(y), 2.), expected);
    }
    for (x, y, expected) in [
        (2., 3., (6., 11.)), (-2., 3., (-3., -4.)), (2., -3., (3., -4.)),
        (-2., -3., (3., -4.)), (0., 3., (3., 4.)), (f32::NAN, 3., (3., 4.)),
    ] {
        assert_eq!(dregion(black_box(x), 1., black_box(y), 4.), expected);
    }
    for (x, y, expected) in [
        (2., 3., (3., 0., 2.)), (-2., 3., (9., 0., 12.)), (2., -3., (9., 0., -12.)),
        (-2., -3., (-3., 0., 2.)), (f64::NAN, 3., (9., 0., 12.)),
    ] {
        assert_eq!(rparity(black_box(x), black_box(y), 2.), expected);
    }
    assert_eq!(drelaxed(black_box(5.), 1., black_box(2.), 2.), (11.5, -12.5));
    assert_eq!(rfast(black_box(5.), black_box(2.), 2.), (11.5, 12., -18.5));
    assert_eq!(dcontract(black_box(3.), 2.), (12., 14.));
    let a = black_box([2., 3., 4.]);
    if std::env::args().nth(1).as_deref() == Some("bounds") {
        black_box(rindex(&a, &mut [0.; 3], black_box(3), 1.));
        return;
    }
    for i in 0..3 {
        let mut dx = [1., 2., 3.];
        let mut expected = dx;
        expected[i] += f32::INFINITY;
        assert_eq!(rindex(&a, &mut dx, black_box(i), f32::INFINITY), a[i]);
        assert_eq!(dx, expected);
    }
    assert_eq!(findex(&[2., 3., 4.], &[f64::NAN, 4., 5.], &[1., -2., 3.],
                       black_box(1)), [9., 24., -12.]);
    if std::env::args().nth(1).as_deref() == Some("overflow") {
        assert_eq!(dwrap(black_box(3.), 4., black_box(255)), (6., 8.));
        return;
    }
    let (mut out, mut dout, mut dx) = black_box((10., 2., 1.));
    dstore(&3., &mut dx, &mut out, &mut dout);
    assert_eq!((out, dout, dx), (9., 0., 13.));
    dout = 4.;
    dconditional(&-2., &mut dx, &mut out, &mut dout);
    assert_eq!((out, dout, dx), (9., 4., 13.));
    dconditional(&2., &mut dx, &mut out, &mut dout);
    assert_eq!((out, dout, dx), (2., 0., 17.));
    let (mut y, mut dy) = black_box((3., -2.));
    let gx = dupdate(5., &mut y, &mut dy);
    assert_eq!((y, dy, gx), (20., -10., -8.));
    assert_eq!(dshared_pair(&black_box(2.), &1., &-1., &black_box(3.), &2., &4., 5., 3., 5.),
               [16., 18., 10.]);
    assert_eq!(ddot(&black_box([2., 3.]), &[1., 0.], &[0., 1.],
                    &black_box((4., 5.)), &(2., 1.), &(-1., 3.)), [23., 11., 12.]);
    let (mut primal, mut direction) = black_box((3., -2.));
    {
        let (mut x, mut dx) = (black_box(2f32), 1.);
        assert_eq!(jscale_mut(&mut x, &mut dx), (4., 2.));
        assert_eq!((x, dx), (4., 2.));
        assert_eq!(jreset_mut(&mut x, &mut dx), 16.);
        assert_eq!((x, dx), (1., 0.));

        let (mut x, mut dx, mut dy) = (black_box(2f64), 1., 0.);
        assert_eq!(jstep_mut(&mut x, &mut dx, &mut dy, black_box(-3.), 0., 1.), [-4., -2., 2.]);
        assert_eq!((x, dx, dy), (2., 1., 0.));
        assert_eq!(jstep_mut(&mut x, &mut dx, &mut dy, black_box(3.), 0., 1.), [29., 10., 18.]);
        assert_eq!((x, dx, dy), (9., 3., 3.));

        // Return and store point at the same graph node here.
        let (mut x, mut dx) = (black_box(2f32), 5.);
        assert_eq!(rscale_mut(&mut x, &mut dx, 7.), 4.);
        assert_eq!((x, dx), (4., 24.));
        // Reset disconnects the stored value even with a NaN shadow.
        dx = f32::NAN;
        assert_eq!(rreset_mut(&mut x, &mut dx, 2.), 16.);
        assert_eq!((x, dx), (1., 16.));
        assert_eq!(rwrite_only(&mut x, &mut dx, f32::NAN), 4.);
        assert_eq!((x, dx), (3., 48.));

        let (mut x, mut dx) = (black_box(2f64), 5.);
        assert_eq!(rstep_mut(&mut x, &mut dx, black_box(-3.), 7.), (-4., 14.));
        assert_eq!((x, dx), (2., -9.));
        dx = 5.;
        assert_eq!(rstep_mut(&mut x, &mut dx, black_box(3.), 7.), (29., 141.));
        assert_eq!((x, dx), (9., 85.));
    }
    {
        let (mut x, mut dx, mut dy) = (black_box(1.5f64), 1., 0.);
        assert_eq!(jdouble_until(&mut x, &mut dx, &mut dy, 3., 0., 1.), [36., 24., 12.]);
        assert_eq!((x, dx, dy), (12., 8., 0.));
        assert_eq!(jdouble_until(&mut x, &mut dx, &mut dy, 2., 0., 1.), [24., 16., 12.]);
        assert_eq!((x, dx, dy), (12., 8., 0.));
        let (mut x, mut dx) = (black_box(1f32), -4.);
        assert_eq!(jreset_loop(&mut x, &mut dx), -4.);
        assert_eq!((x, dx), (3., 0.));
    }
    {
        let (mut x, mut dx) = (black_box(1.5f64), 5.);
        assert_eq!(rdouble_until(&mut x, &mut dx, 3., 7.), (36., 84.));
        assert_eq!((x, dx), (12., 208.));
        assert_eq!(rdouble_until(&mut x, &mut dx, 2., 7.), (24., 84.));
        assert_eq!((x, dx), (12., 222.));
        let (mut x, mut dx) = (black_box(1f32), f32::NAN);
        assert_eq!(rreset_loop(&mut x, &mut dx, 4.), 4.);
        assert_eq!((x, dx), (3., 4.));
        let (mut x, mut dx) = (black_box(1f64), 5.);
        assert_eq!(radd_until(1.5, &mut x, &mut dx, 7.), (1.5, 17.));
        assert_eq!((x, dx), (4., 5.));
    }
    {
        let (mut x, mut ds, mut dx) = (black_box(3f64), 0., 1.);
        jaccumulate(2., 1., 0., black_box(0), &mut x, &mut ds, &mut dx);
        assert_eq!((x, ds, dx), (3., 0., 1.));
        jaccumulate(2., 1., 0., black_box(3), &mut x, &mut ds, &mut dx);
        assert_eq!((x, ds, dx), (24., 36., 8.));
        let (mut x, mut dx) = (black_box(3f64), 5.);
        assert_eq!(raccumulate(2., black_box(0), &mut x, &mut dx), 0.);
        assert_eq!((x, dx), (3., 5.));
        assert_eq!(raccumulate(2., black_box(3), &mut x, &mut dx), 180.);
        assert_eq!((x, dx), (24., 40.));
        let (mut x, mut dx) = (black_box(3f32), f32::NAN);
        rzero_loop(&mut x, &mut dx);
        assert_eq!((x, dx), (0., 0.));
    }
    {
        let (mut x, mut dg, mut dx) = (black_box(3f32), 0., 1.);
        let result = jborrow_mul(&2., &1., &0., black_box(3), &mut x, &mut dg, &mut dx);
        assert_eq!(result, [25., 36., 8.]);
        assert_eq!((x, dg, dx), (24., 36., 8.));
        let (mut x, mut dg, mut dx) = (black_box(3f32), -0f32, 5.);
        assert_eq!(rborrow_mul(&2., &mut dg, black_box(0), &mut x, &mut dx, 7.), 4.);
        assert_eq!(dg.to_bits(), (-0f32).to_bits());
        assert_eq!((x, dx), (3., 12.));
        (dg, dx) = (3., 5.);
        assert_eq!(rborrow_mul(&2., &mut dg, black_box(3), &mut x, &mut dx, 7.), 25.);
        assert_eq!((x, dg, dx), (24., 435., 96.));
        assert_eq!(jborrow_add(&mut x, &mut dx, &1., black_box(3)), (27., 96.));
        let (v, mut a, mut b) = (black_box(2f64), 1., -3.);
        assert_eq!(rborrow_alias(&v, &mut a, &v, &mut b, black_box(2), 2.), 8.);
        assert_eq!((a, b), (9., 13.));
    }
    assert_eq!(jvia_halve(black_box(8.), 3.), (1., 0.375));
    assert_eq!(rvia_halve(black_box(2.), 1.), (1., 0.5));
    assert_eq!(rvia_halve(black_box(1.), 3.), (1., 3.));
    assert_eq!(jswap_gain(2., 1., 0., 3., 0., 1., black_box(3)), [24., 36., 8.]);
    assert_eq!(rswap_gain(2., 3., black_box(3), 2.), (24., 72., 16.));
    assert_eq!(rcube_gain(black_box(3.), 2.), (27., 54.));
    assert_eq!(jcompound(2., 1., 0., 3., 0., 1., black_box(2)), [54., 63., 18.]);
    assert_eq!(rcompound(2., 3., black_box(2), 2.), (54., 126., 36.));
    assert_eq!(rlimit_square(black_box(3.), 2.), (0.5625, 0.75));
    assert_eq!(runrelated(black_box(f64::INFINITY), 1., black_box(0), 1.),
               (f64::INFINITY, f64::INFINITY, 0.));
    assert_eq!(jchoose_sign(black_box(2.), 1.), (1., 0.5));
    assert_eq!(rchoose_gain(3., 3., black_box(1), 2.), (9., 12., 0.));
    assert_eq!(jchoose_gain(1., 5., 3., 2., black_box(2)), (36., 48.));
    for x in [f32::NAN, f32::NEG_INFINITY] {
        assert_eq!(jchoose_gain(x, f32::NAN, 3., 2., black_box(1)), (6., 4.));
        assert_eq!(rchoose_gain(x, 3., black_box(1), 2.), (6., 0., 4.));
    }
    assert_eq!(rshift_halve(black_box(2.), 1.), (2., 0.5));
    assert_eq!(jpost_gain(2., 1., 0., 3., 0., 1., black_box(2)), [118., 115., 110.]);
    assert_eq!(rpost_gain(2., 3., black_box(2), 2.), (118., 230., 220.));
    assert_eq!(rpost_gain(2., 3., black_box(0), 1.), (22., 19., 6.));
    {
        let mut p = black_box(TaggedGain { x: 3., tag: 4, enabled: true });
        let mut d = TaggedGain { x: 2., tag: 91, enabled: false };
        assert_eq!(jtag_scale(&p, &d), (12., 8.));
        assert_eq!(radd_tag(&p, &mut d, 3.), 7.);
        assert_eq!((d.x, d.tag, d.enabled), (5., 91, false));
        assert_eq!(rtag_scale(&p, &mut d, 3.), 12.);
        assert_eq!((d.x, d.tag, d.enabled), (17., 91, false));
        p.enabled = false;
        assert_eq!(rtag_scale(&p, &mut d, 3.), -3.);
        assert_eq!((d.x, d.tag, d.enabled), (14., 91, false));
        let pair = black_box((3., (-5, true)));
        let mut shadow = (2., (97, false));
        assert_eq!(jpair_scale(&pair, &shadow), (-15., -10.));
        assert_eq!(rpair_scale(&pair, &mut shadow, 2.), -15.);
        assert_eq!(shadow, (-8., (97, false)));
    }
    {
        let p = black_box(TaggedGain { x: 3., tag: 4, enabled: true });
        let d = TaggedGain { x: 2., tag: 91, enabled: false };
        assert_eq!(jtag_value(p, d), (12., 8.));
        assert_eq!(jconst_config(2., 3., p), (24., 36.));
        assert_eq!(rconst_config(2., p, 3.), (24., 36.));
        assert_eq!(rconst_tuple(2., black_box((5, true)), 3.), (10., 15.));
        assert_eq!(rconst_tuple(2., black_box((5, false)), 3.), (2., 3.));
    }
    {
        let pair = black_box((2f64, 3f32));
        let mut d = (1., f32::from_bits(0x7fc0_1234));
        assert_eq!(rlean_pair(&pair, &mut d, 2.), 2.);
        assert_eq!((d.0, d.1.to_bits()), (3., 0x7fc0_1234));
        d = (1., 4.);
        assert_eq!(jmix_pair(&pair, &d), (6., 11.));
        assert_eq!(rmix_pair(&pair, &mut d, 2.), 6.);
        assert_eq!(d, (7., 8.));
        let p = black_box(PairWidths { base: 2., multiplier: 3. });
        let mut seed = PairWidths { base: 1., multiplier: 4. };
        assert_eq!(jnarrow_pair(p, seed), (6., 11.));
        assert_eq!(rnarrow_pair(&p, &mut seed, 2.), 6.);
        assert_eq!((seed.base, seed.multiplier), (7., 8.));
    }
    {
        let x = black_box(2f32);
        let mut dx = 4f32;
        assert_eq!(jpromote_shared(&x, &dx, 3., 1.), (6., 14.));
        assert_eq!(rpromote_shared(&x, &mut dx, 3., 2.), (6., 4.));
        assert_eq!(dx, 10.);
        assert_eq!(rpromote_coeff(&x, 3., 2.), (6., 4.));
        let (_, dy) = rpromote_shared(&x, &mut dx, 1e50, 1.);
        assert_eq!((dx, dy), (f32::INFINITY, 2.));
        let x = black_box(2f64);
        let mut dx = -1f64;
        assert_eq!(jdemote_shared(&x, &dx, 3., 1.), (6., -1.));
        assert_eq!(rdemote_shared(&x, &mut dx, 3., 2.), (6., 4.));
        assert_eq!(dx, 5.);
    }
    {
        for (factor, k) in [(f64::NAN, 0.), (f64::NEG_INFINITY, 0.), (-2.5, 0.),
                            (4.75, 4.), (6., 6.), (f64::INFINITY, 255.)] {
            let factor = black_box(factor);
            assert_eq!(jquant(2., 3., factor, 7.), (2. * k, 3. * k));
            assert_eq!(rquant(2., factor, 4.), (2. * k, 4. * k, 0.));
        }
        for (factor, k) in [(f32::NAN, 0.), (f32::NEG_INFINITY, -32768.),
                            (-2.75, -2.), (f32::INFINITY, 32767.)] {
            let factor = black_box(factor);
            assert_eq!(jquant_loop(2., 3., factor, 7., 2), (4. * k, 6. * k));
            assert_eq!(rquant_loop(2., factor, 2, 4.), (4. * k, 8. * k, 0.));
        }
    }
    {
        let x = black_box(0.5f64);
        let expected = (f64::MAX * std::f64::consts::LOG10_E) * 2.;
        assert_eq!(jdecimal(x, f64::MAX).1, expected);
        assert_eq!(rdecimal(x, -f64::MAX).1, -expected);
        let tiny = f64::from_bits(1);
        assert_eq!(jdecimal(0.8, tiny).1, tiny);
        assert_eq!(jdecimal(-0., tiny).1, f64::NEG_INFINITY);
        assert_eq!(rdecimal(0., tiny).1, f64::INFINITY);
        assert_eq!(rdecimal(0.8, -tiny).1, -tiny);
        assert_eq!(jdecimal(x, -0.).1.to_bits(), (-0f64).to_bits());
        let tiny = f32::from_bits(1);
        assert_eq!(jbinary_log(2., tiny).1, tiny);
        assert_eq!(rbinary_log(2., -tiny).1, -tiny);
        assert_eq!(rbinary_log(f32::INFINITY, -f32::MAX).1.to_bits(), (-0f32).to_bits());
        assert_eq!(jbinary_log(f32::MAX, f32::MAX).1, std::f32::consts::LOG2_E);
    }
    {
        let x = black_box(f64::from_bits(1 << 49)); // 2^-1025
        let seed = f64::from_bits(1);
        let exact = f64::from_bits((1023 + 976) << 52);
        assert_eq!(jinv64(x, seed), (f64::INFINITY, -exact));
        assert_eq!(rinv64(-x, -seed), (f64::NEG_INFINITY, exact));
        assert_eq!(jinv64(x, 0.).1.to_bits(), (-0f64).to_bits());
        assert_eq!(rinv64(-x, -0.).1.to_bits(), 0);
        let x = black_box(f32::from_bits(1 << 20)); // 2^-129
        let seed = f32::from_bits(1);
        let exact = f32::from_bits((127 + 109) << 23);
        assert_eq!(jinv32(x, seed), (f32::NEG_INFINITY, exact));
        assert_eq!(rinv32(-x, -seed), (f32::INFINITY, -exact));
        assert_eq!(rinv32(-x, -0.).1.to_bits(), (-0f32).to_bits());
    }
    {
        let p = |e: i32| f64::from_bits(((1023 + e) as u64) << 52);
        let q = |e: i32| f32::from_bits(((127 + e) as u32) << 23);
        for k in [1, -1] {
            let (n, d) = (black_box(1100. * k as f64), p(-1000 * k));
            let exact = p(100 * k) * std::f64::consts::LN_2;
            assert_eq!(jexponent64(2., n, d).1, exact);
            assert_eq!(rexponent64(0.5, -n, d).1, -exact);
            let (n, d) = (black_box(160. * k as f32), q(-100 * k));
            let exact = q(60 * k) * std::f32::consts::LN_2;
            assert_eq!(jexponent32(0.5, -n, d).1, -exact);
            assert_eq!(rexponent32(2., n, d).1, exact);
        }
        assert_eq!(jexponent64(2., f64::MAX, -0.).1.to_bits(), (-0f64).to_bits());
        assert_eq!(rexponent32(0.5, -f32::MAX, 0.).1.to_bits(), (-0f32).to_bits());
        assert!(jexponent64(-2., 1100., 1.).1.is_nan());
        assert_eq!(rexponent32(1., f32::NAN, f32::NAN).1, 0.);
    }
    {
        let p = |e: i32| f64::from_bits(((1023 + e) as u64) << 52);
        let q = |e: i32| f32::from_bits(((127 + e) as u32) << 23);
        let two = black_box(2.);
        assert_eq!(jbigpower(two, p(-1000), 1101).1, 1101. * p(100));
        assert_eq!(rbigpower(-16., 276, p(-1000)).1, -276. * p(100));
        assert_eq!(jbigpower(two, p(1000), -1099).1, -1099. * p(-100));
        assert_eq!(rbigpower(-16., -276, p(1000)).1, 276. * p(-108));
        assert_eq!(rbigpower(-two, 10000, 0.).1.to_bits(), (-0f64).to_bits());
        assert_eq!(jbigreal(2., q(-100), 161.).1, 161. * q(60));
        assert_eq!(rbigreal(-16., -40., q(100)).1, 40. * q(-64));
        assert_eq!(jbigreal(-2., -0., 160.).1.to_bits(), 0);
    }
    {
        let p = |e: i32| f64::from_bits(((1023 + e) as u64) << 52);
        let x = black_box(p(512));
        assert_eq!(jfractional_power(x, p(-1000), 3.5).1, 3.5 * p(280));
        assert_eq!(rfractional_power(x, -1.5, p(1000)).1, -1.5 * p(-280));
        assert_eq!(jfractional_power(x, -0., 3.5).1.to_bits(), (-0f64).to_bits());
        assert!(rfractional_power(-x, 3.5, 1.).1.is_nan());
        // A small n can underflow the coefficient even for a normal x^(n-1).
        assert_eq!(rfractional_power(x, p(-1000), p(1000)).1, p(-512));
    }
    {
        let huge = black_box(f64::MAX);
        let tiny = f64::from_bits(1);
        assert_eq!(jfixed_ratio(huge, huge / 2., huge), (2., -4.));
        assert_eq!(rfixed_ratio(huge, huge / 2., huge), (2., -4.));
        assert_eq!(jfixed_ratio(tiny, 4., 16.), (0., -tiny));
        assert_eq!(rfixed_ratio(tiny, 4., 16.), (0., -tiny));
        let scaled = f64::from_bits((1023 + 1000) << 52);
        let result = -f64::from_bits((1023 - 78) << 52);
        assert_eq!(jfixed_ratio(tiny, 4., scaled), (0., result));
        assert_eq!(rfixed_ratio(tiny, 4., scaled), (0., result));
        assert_eq!(rfixed_ratio(3., huge, huge).1, -3. / huge);
        assert_eq!(jfixed_ratio(tiny, 0.5, 0.5).1, -(tiny + tiny));
        assert_eq!(rfixed_ratio(0.125, 0.5, huge), (0.25, -huge / 2.));
        assert_eq!(jfixed_ratio(huge, 0.5, 0.).1.to_bits(), (-0f64).to_bits());
        assert_eq!(rfixed_ratio(-0., 0.5, huge).1.to_bits(), 0);
    }
    {
        let huge = black_box(f64::MAX);
        let tiny = f64::from_bits(1);
        assert_eq!(jratio(huge, huge, huge / 2., huge), (2., -2.));
        assert_eq!(jratio(tiny, 0., 4., 16.), (0., -tiny));
        assert_eq!(jratio(tiny, huge, tiny, huge), (1., 0.));
        assert_eq!(rratio(0.125, 0.5, huge), (0.25, f64::INFINITY, -huge / 2.));
        assert_eq!(rratio(tiny, 4., 16.), (0., 4., -tiny));
        let huge = black_box(f32::MAX);
        let tiny = f32::from_bits(1);
        assert_eq!(jratio_loop(huge, huge, huge / 2., huge, 2), (4., -4.));
        assert_eq!(jratio_loop(tiny, huge, tiny, huge, 2), (2., 0.));
        assert_eq!(jratio_loop(tiny, 0., 4., 16., 2), (0., -2. * tiny));
    }
    {
        let tiny = black_box(f64::from_bits(1));
        assert_eq!(rself_ratio(tiny, f64::MAX), (1., 0.));
        assert_eq!(rself_ratio(-tiny, f64::MAX), (1., 0.));
        assert_eq!(jself_ratio(tiny, f64::MAX), (1., 0.));
        assert_eq!(jself_root(f32::from_bits(1), f32::MAX), (1., 0.));
        for v in [0., -0., f64::INFINITY, f64::NEG_INFINITY, f64::NAN] {
            assert!(jself_ratio(v, 1.).1.is_nan());
            assert!(rself_ratio(v, 1.).1.is_nan());
        }
        // Numerically equal inputs with different derivative nodes remain independent.
        assert_eq!(rratio(2., 2., 4.), (1., 2., -2.));
    }
    {
        let tiny = black_box(f32::from_bits(1));
        assert_eq!(jself_narrow(tiny as f64, f64::MAX), (1., 0.));
        assert_eq!(rself_narrow(tiny as f64, f64::MAX), (1., 0.));
        assert_eq!(jself_wide(tiny, -0.), (1., 0.));
        assert_eq!(rself_wide(tiny, -0.), (1., 0.));
        for x in [-0., f64::from_bits(1), f64::MAX, f64::NAN] {
            assert!(jself_narrow(x, 0.).1.is_nan());
            assert!(rself_narrow(x, -0.).1.is_nan());
        }
        assert!(rself_wide(-0., -0.).1.is_nan());
    }
    {
        let huge = black_box(f64::MAX);
        assert_eq!(jscaled_offset(1., huge, 2., 3., -huge), (5., huge));
        let delta = f64::EPSILON;
        assert_eq!(jscaled_offset(1., 1. + delta, 1. - delta, 0., -1.).1, -delta * delta);
        let huge = black_box(f32::MAX);
        assert_eq!(joffset_scaled(2., 1., huge, 3., -huge), (5., huge));
        assert_eq!(joffset_scaled(2., 1., -0., 3., -0.).1.to_bits(), (-0f32).to_bits());
        assert_eq!(roffset_scaled(2., 1., 3., 4.), (5., 8., 4.));
    }
    {
        let x = black_box(-3f32);
        assert_eq!(jwide_branch(x, 2., f64::NAN, f64::NAN), (9., -12.));
        assert_eq!(rwide_branch(x, f64::NAN, 2.), (9., -12., 0.));
        assert_eq!(rwide_branch(f32::NAN, 3., 2.), (6., 0., 4.));
        assert_eq!(jwide_branch(-0., f32::INFINITY, 3., -0.).1.to_bits(), (-0f64).to_bits());
        let mut dx = -0f64;
        assert_eq!(rnarrow_branch(&f64::NAN, &mut dx, 2., true, 4.), (2., 4.));
        assert_eq!(dx.to_bits(), (-0f64).to_bits());
        assert_eq!(jnarrow_branch(&3., &5., 2., 1., true), (6., 13.));
        assert_eq!(rnarrow_branch(&3., &mut dx, 2., true, 4.), (6., 12.));
        assert_eq!(dx, 8.);
        assert_eq!(jnarrow_branch(&f64::INFINITY, &0., 2., -0., false).1.to_bits(), (-0f32).to_bits());
    }
    {
        let x = black_box(2.75f32);
        assert_eq!(jmetric(x, 4., 3, 2., 1.), (15.5, 15.75));
        assert_eq!(rmetric(x, 3, 2., 2.), (15.5, 4., 15.5));
        assert_eq!(rmetric(f32::NAN, -1, 2., -3.), (2., 0., -3.));
        assert_eq!(jmetric(f32::NAN, f32::NAN, -1, 2., -0.).1.to_bits(), (-0f64).to_bits());
        assert_eq!(jnarrow_count(f64::INFINITY, f64::NAN, 3., 2.), (765., 510.));
        assert_eq!(rnarrow_count(f64::INFINITY, 3., -2.), (765., 0., -510.));
        assert_eq!(rnarrow_count(f64::NAN, 3., 2.), (0., 0., 0.));
    }
    {
        let x = black_box(2f32);
        assert_eq!(jwide_root(x, 1., 8., 4.), (4., 2.));
        assert_eq!(rwide_root(x, 8., 4.), (4., 4., 1.));
        assert_eq!(jnarrow_cube(2., 3., 4., 1.), (12., 37.));
        assert_eq!(rnarrow_cube(2., 4., 2.), (12., 24., 2.));
        assert_eq!(rnarrow_cube(-2., 4., 2.), (6., -2., 2.));
        assert_eq!(rnarrow_cube(-2., 4., 0.).1.to_bits(), (-0f64).to_bits());
    }
    {
        let n = black_box(18014398509481984f64); // 2^54
        assert_eq!(jend_power(-0., 1., n).1.to_bits(), (-0f64).to_bits());
        assert_eq!(jend_power(-0., 1., -n).1, f64::INFINITY);
        assert_eq!(jend_power(f64::INFINITY, 1., n).1, f64::INFINITY);
        assert_eq!(jend_power(f64::NEG_INFINITY, 1., n).1, f64::NEG_INFINITY);
        assert_eq!(jend_power(f64::NEG_INFINITY, 1., -n).1.to_bits(), 0);
        let n = black_box(33554432f32); // 2^25
        assert_eq!(rend_power(-0., n, 1.).1.to_bits(), (-0f32).to_bits());
        assert_eq!(rend_power(-0., -n, 1.).1, f32::INFINITY);
        assert_eq!(rend_power(f32::NEG_INFINITY, n, 1.).1, f32::NEG_INFINITY);
        assert_eq!(rend_power(f32::INFINITY, -n, 1.).1.to_bits(), (-0f32).to_bits());
        assert!(rend_power(f32::NAN, n, 1.).1.is_nan());
    }
    {
        assert_eq!(jroot_then_narrow(black_box(4.), 8.), (2., 2.));
        assert_eq!(rroot_then_narrow(4., 8.), (2., 2.));
        assert_eq!(rroot_then_narrow(4., -0.).1.to_bits(), (-0f64).to_bits());
        assert_eq!(jnested_widths(3., 1., 4., 4.), (18., 21.));
        assert_eq!(rnested_widths(3., 4., 4.), (18., 48., 9.));
        assert_eq!(jnested_widths(-3., 1., 4., 4.), (6., 1.));
        assert_eq!(rnested_widths(-3., 4., 4.), (6., -8., 3.));
    }
    {
        let negative_nan = black_box(f32::from_bits(0xffc0_0001));
        assert_eq!(jwide_sign(negative_nan, f32::NAN, 3., 5.), (3., 5.));
        assert_eq!(rwide_sign(-0., 3., 4.), (3., 0., 4.));
        assert_eq!(rwide_sign(0., 3., 4.), (0., 4., 0.));
        assert_eq!(jnarrow_bits(-0., f64::NAN, 3., 5.), (3., 5.));
        assert_eq!(rnarrow_bits(f64::NEG_INFINITY, 3., 4.), (3., 0., 4.));
        assert_eq!(rnarrow_bits(4., 3., 4.), (4., 4., 0.));
    }
    {
        let x = black_box(3.);
        assert_eq!(jhelper_narrow(x, 4.), (3., 4.));
        assert_eq!(rhelper_narrow(x, -0.).1.to_bits(), (-0f64).to_bits());
        assert_eq!(jhelper_shift(2., 1., x, 4.), (10., 10.));
        assert_eq!(rhelper_shift(2., x, 3.), (10., 6., 6.));
        assert_eq!(jhelper_shift(-2., f32::NAN, x, 4.), (-6., -8.));
        assert_eq!(rhelper_shift(-2., x, 3.), (-6., 0., -6.));
    }
    {
        let x = black_box(3f32);
        assert_eq!(jfold_widths(x, 2., f64::NAN, f64::NAN), (19., 24.));
        assert_eq!(rfold_widths(x, f64::NAN, -2.), (19., -24., 0.));
        assert_eq!(jfold_widths(f32::NAN, f32::NAN, -4., 2.), (9., -4.));
        assert_eq!(rfold_widths(f32::NAN, -4., 3.), (9., 0., -6.));
    }
    {
        let (v, dx, dy) = rieee_min(black_box(-0.), 0., 3.);
        assert_eq!((v.to_bits(), dx, dy), ((-0f32).to_bits(), 3., 0.));
        assert_eq!(jieee_min(0., f32::INFINITY, -0., -5.).1, -5.);
        let (v, dx, dy) = rieee_max(black_box(0.), -0., 3.);
        assert_eq!((v.to_bits(), dx, dy), (0, 3., 0.));
        assert_eq!(jieee_max(-0., f64::NAN, 0., -5.).1, -5.);
        assert_eq!(rieee_max(3., 3., 2.), (3., 0., 2.));
        assert_eq!(rieee_min(-1., 4., -3.), (-1., -3., 0.));
        let (v, d) = jieee_min(f32::NAN, 5., 1., f32::INFINITY);
        assert!(v.is_nan() && d == 5.);
        let (v, dx, dy) = rieee_max(1., f64::NAN, 7.);
        assert!(v.is_nan() && (dx, dy) == (0., 7.));
        assert_eq!(jieee_max(f64::NAN, 2., f64::NAN, 5.).1, 5.);
    }
    {
        let x = black_box((-1f64).next_up());
        let expected = 1. / ((1. - x) * (1. + x));
        assert_eq!(jatanh64(x, 1.), (x.atanh(), expected));
        assert_eq!(ratanh64(x, -1.), (x.atanh(), -expected));
        assert_eq!(jexplicit_ratio(x, 1.).1, expected / 2.);
        assert_eq!(jatanh64(1., 1.).1, f64::INFINITY);
        assert_eq!(ratanh64(-1., -1.).1, f64::NEG_INFINITY);
        assert!(jatanh64(1.5, 1.).1.is_nan());
        assert!(ratanh64(-1.5, 1.).1.is_nan());
        let x = black_box((-1f32).next_up());
        let expected = 1. / ((1. - x) * (1. + x));
        assert_eq!(jatanh32(x, 1.), (x.atanh(), expected));
        assert_eq!(ratanh32(x, 1.), (x.atanh(), expected));
        assert_eq!(ratanh32(-0., -0.).1.to_bits(), (-0f32).to_bits());
    }
    extrema32::run();
    extrema64::run();
    {
        let huge = black_box(f64::MAX);
        let tiny = f64::from_bits(1);
        assert_eq!(jmiddle(1., huge, 1., huge), (1., huge));
        assert_eq!(jmiddle(huge, tiny, huge, tiny), (huge, tiny));
        assert_eq!(jmiddle(huge, -0., huge, -0.).1.to_bits(), (-0f64).to_bits());
        assert_eq!(rmiddle(huge, huge, 4.), (huge, 2., 2.));
        let tiny = f32::from_bits(1);
        assert_eq!(rmid_self(1., tiny), (1., tiny));
        assert_eq!(rmid_distinct(1., 1., tiny), (1., 0., 0.));
        assert_eq!(rmid_distinct(1., 1., 2.), (1., 1., 1.));
        assert_eq!(rmid_self(f32::MAX, tiny), (f32::MAX, tiny));
    }
    {
        let x = black_box(2f32);
        assert_eq!(jfrom_value(x, 3., -4, 5), (8., 18.));
        assert_eq!(rfrom_value(x, -4, 5, 3.), (8., 18.));
        assert_eq!(rfrom_value(x, -4, 5, -0.).1.to_bits(), (-0f32).to_bits());
        assert_eq!(jfrom_flag(x, -3., true), (2., -3.));
        assert_eq!(jfrom_flag(x, 4., false), (0., 0.));
        assert_eq!(rfrom_loop(2., 3, -3.), (12., -18.));
    }
    {
        let p = IndexedSamples { data: [f32::NAN, 4., f32::INFINITY], bias: 2. };
        let mut dp = IndexedSamples { data: [f32::from_bits(0x7f80_0001), 3., -0.], bias: 5. };
        assert_eq!(jsamples(&p, &dp, black_box(1)), (12., 29.));
        assert_eq!(rsamples(&p, &mut dp, black_box(1), -2.), 12.);
        assert_eq!((dp.data[1], dp.bias), (-3., -3.));
        assert_eq!(rselect_sample(&p, &mut dp, usize::MAX, false, 4.), 2.);
        assert_eq!(dp.bias, 1.);
        assert_eq!(dp.data[0].to_bits(), 0x7f80_0001);
        assert_eq!(dp.data[2].to_bits(), (-0f32).to_bits());
    }
    {
        let a = PaddedRow { tag: 42, columns: [f32::NAN, -0., 8.], flag: 9 };
        let mut rows = [a; 2];
        rows[1].columns = [3., 4., 5.];
        let mut shadow = [a; 2];
        let i = black_box(1usize);
        assert_eq!(jcell(&rows, &shadow, i, 2), (5., 8.));
        assert_eq!(rcell(&rows, &mut shadow, i, 2, -3.), 5.);
        assert_eq!(shadow[0].columns[2], 8.);
        assert_eq!((shadow[1].tag, shadow[1].columns[2], shadow[1].flag), (42, 5., 9));
        assert_eq!(shadow[1].columns[1].to_bits(), (-0f32).to_bits());
        let matrix = [[1., 2.], [3., 4.]];
        let mut dm = [[0.; 2]; 2];
        assert_eq!(rmatrix_entry(&matrix, &mut dm, i, 0, 3.), 5.);
        assert_eq!(rmatrix_entry(&matrix, &mut dm, i, i, 2.), 8.);
        assert_eq!(dm, [[0., 3.], [3., 4.]]);
    }
    {
        let a = Reading { tag: 7, point: (f32::NAN, -0.), flag: 5 };
        let mut rows = [a; 2];
        rows[1].point = (3., 4.);
        let mut shadow = [a; 2];
        shadow[1].point = (2., -1.);
        let mut other = [a; 2];
        other[1].point = (0., -3.);
        let i = black_box(1usize);
        assert_eq!(jreading(&rows, &shadow, &other, i), [12., 5., -9.]);
        assert_eq!(rreading(&rows, &mut shadow, i, 2.), 12.);
        assert_eq!(shadow[1].point, (10., 5.));
        assert_eq!((shadow[1].tag, shadow[1].flag), (7, 5));
        assert_eq!(shadow[0].point.1.to_bits(), (-0f32).to_bits());
        assert!(shadow[0].point.0.is_nan());
        assert_eq!(rreading(&[], &mut [], usize::MAX, 1.), 2.);
        assert_eq!(rgain(&[(f64::NAN, 4.)], 0, 3., 2.), (12., 8.));
        match std::env::args().nth(1).as_deref() {
            Some("record-shadow") => { black_box(rreading(&rows, &mut shadow[..1], i, 1.)); }
            Some("record-direction") => { black_box(jreading(&rows, &shadow, &other[..1], i)); }
            Some("record-primal") => { black_box(rreading(&rows[..1], &mut shadow, i, 1.)); }
            _ => {}
        }
    }
    {
        let rows = [[f64::NAN, -0.], [3., 4.]];
        let mut seed = [[f64::NAN, -0.], [2., -1.]];
        let i = black_box(1usize);
        assert_eq!(jgrid(&rows, &seed, i, i), (12., 5.));
        assert_eq!(rgrid(&rows, &mut seed, i, i, 2.), 12.);
        assert_eq!(seed[1], [10., 5.]);
        assert_eq!(rgrid(&rows, &mut seed, i, 0, 1.), 9.);
        assert_eq!(seed[1], [16., 5.]);
        assert_eq!(seed[0][1].to_bits(), (-0f64).to_bits());
        assert_eq!(rgrid(&[], &mut [], usize::MAX, usize::MAX, 1.), 0.);
        let a = Window { id: 7, samples: [(0., -1.), (-0., 1.), (2., 3.)] };
        let mut shadow = [a; 2];
        assert_eq!(rwindow(&[a; 2], &mut shadow, i, 2, 4.), 3.);
        assert_eq!(shadow[0].samples, a.samples);
        assert_eq!(shadow[1].samples[2], (2., 7.));
        assert_eq!(shadow[1].id, 7);
        if std::env::args().nth(1).as_deref() == Some("array-column") {
            black_box(jgrid(&rows, &seed, i, black_box(2)));
        }
    }
    {
        let mask = [false, true];
        let weights = [17i16, -5];
        let i = black_box(1usize);
        assert_eq!(jmasked(&mask, &weights, i, 3., 2.), (-15., -10.));
        assert_eq!(rmasked(&mask, &weights, i, 3., -1.), (-15., 5.));
        assert_eq!(rmasked(&mask, &[], 0, 3., 2.), (9., 12.));
        let mut seed = [-0., 3., -4.];
        assert_eq!(rindex_pick(&[usize::MAX, 2], i, &[f32::NAN, 1., 5.], &mut seed, 7.), 5.);
        assert_eq!(seed, [-0., 3., 3.]);
        assert_eq!(seed[0].to_bits(), (-0f32).to_bits());
        match std::env::args().nth(1).as_deref() {
            Some("mask-bounds") => { black_box(jmasked(&mask[..1], &weights, i, 1., 1.)); }
            Some("weight-bounds") => { black_box(rmasked(&mask, &weights[..1], i, 1., 1.)); }
            _ => {}
        }
    }
    {
        let skipped = WeightedRow { valid: false, scale: 2, column: usize::MAX, data: [f32::NAN, -0.] };
        let rows = [skipped, WeightedRow { valid: true, scale: -3, column: 1, data: [0., 4.] }];
        let mut d = [skipped, WeightedRow { data: [-0., 2.], ..skipped }];
        let i = black_box(1usize);
        assert_eq!(jweighted_row(&rows, &d, i, 5., -1.), (-60., -18.));
        assert_eq!(rweighted_row(&rows, &mut d, i, 5., 2.), (-60., -24.));
        assert_eq!(d[1].data[1], -28.);
        assert_eq!(d[1].data[0].to_bits(), (-0f32).to_bits());
        assert_eq!((d[1].valid, d[1].scale, d[1].column), (false, 2, usize::MAX));
        assert_eq!(jweighted_row(&rows, &[], 0, 5., -1.), (10., -2.));
        assert_eq!(rweighted_row(&rows, &mut [], 0, 5., 2.), (10., 4.));
    }
    {
        let a = WeightedRow { valid: false, scale: 2, column: usize::MAX, data: [f32::NAN, -0.] };
        let rows = [a, WeightedRow { valid: true, scale: -3, column: 1, data: [0., 4.] }];
        let mut d = [a, WeightedRow { data: [-0., 2.], ..a }];
        let i = black_box(1usize);
        assert_eq!(jfixed_row(&rows, &d, i), (-12., -6.));
        assert_eq!(rfixed_row(&rows, &mut d, i, 2.), -12.);
        assert_eq!(d[1].data[1], -4.);
        assert_eq!((d[1].valid, d[1].scale, d[1].column), (false, 2, usize::MAX));
        assert_eq!(rfixed_row(&rows, &mut d, 0, 1.), 0.);
        assert_eq!(d[0].data[1].to_bits(), (-0f32).to_bits());
        assert_eq!(rfixed_mask(&[false, true], &[7, -2], i, 5., 3.), (-10., -6.));
        assert_eq!(rfixed_mask(&[false, true], &[7, -2], 0, 5., 3.), (-5., -3.));
    }
    {
        let a = black_box([-4., 1., 16.]);
        let mut v = [2., 3., -4.];
        assert_eq!(jroot_sum(&a, &v), (-7., -0.5));
        assert_eq!(rroot_sum(&a, &mut v, 4.), -7.);
        assert_eq!(v, [3., 1., -4.5]);
        let b = black_box([[1., -2.], [3., 0.]]);
        let mut d = [[2., 3.], [4., -5.]];
        assert_eq!(jsquared_norm(&b, &d), (14., 16.));
        assert_eq!(rsquared_norm(&b, &mut d, -1.), 14.);
        assert_eq!(d, [[0., 7.], [-2., -5.]]);
    }
    {
        let a = black_box([f64::NAN, 3., -1.]);
        let mut v = [-0., 2., -1.];
        assert_eq!(jpositive_sum(&a, &[f64::NAN, 2., f64::INFINITY]), (3., 2.));
        assert_eq!(rpositive_sum(&a, &mut v, 4.), 3.);
        assert_eq!(v[0].to_bits(), (-0f64).to_bits());
        assert_eq!(v, [-0., 6., -1.]);
        assert_eq!(jpositive_sum(&[1., -0., 2.], &[2., f64::NAN, 5.]), (3., 7.));
    }
    {
        let a = black_box([3., -4., -0.]);
        let mut v = [1., 2., 3.];
        assert_eq!(jpiecewise(&a, &v), (13., 4.));
        assert_eq!(rpiecewise(&a, &mut v, 2.), 13.);
        assert_eq!(v, [13., 0., 3.]);
        let mut g = [2., 3., 4.];
        assert!(rpiecewise(&[f32::NAN, 1., -2.], &mut g, 1.).is_nan());
        assert_eq!(g, [1., 5., 3.]);
    }
    {
        let a = MixedReading { lo: 3., tag: u32::MAX, hi: 4. };
        let v = MixedReading { lo: 2., tag: 0x3456abcd, hi: -1. };
        let i = black_box(1usize);
        let mut d = [v; 2];
        assert_eq!(jpromoted_row(&[a; 2], &d, i), (12., 5.));
        assert_eq!(rpromoted_row(&[a; 2], &mut d, i, 2.), 12.);
        assert_eq!((d[1].lo, d[1].hi, d[1].tag), (10., 5., v.tag));
        assert_eq!(jdemoted_row(&[a; 2], &d, i), (7., 15.));
        assert_eq!(rdemoted_row(&[a; 2], &mut d, i, -3.), 7.);
        assert_eq!((d[1].lo, d[1].hi, d[1].tag), (7., 2., v.tag));
        assert_eq!((d[0].lo, d[0].hi, d[0].tag), (2., -1., v.tag));
        let mut ds = [-0., 2., 19.];
        assert_eq!(rpromoted_slice(&[1., 3., 5.], &mut ds, i, 7.), 3.);
        assert_eq!(ds, [-0., 9., 19.]);
    }
    {
        let a = black_box([1., 2., -3., 4.]);
        let mut d = [2., 1., -1., 2.];
        assert_eq!(jwhile_norm(&a, &d), (30., 30.));
        assert_eq!(rwhile_norm(&a, &mut d, -2.), 30.);
        assert_eq!(d, [-2., -7., 11., -14.]);
        let mut v = [1., -1., 2.];
        assert_eq!(rbackward_sum(&[1., -2., 3.], &mut v, 3.), 2.);
        assert_eq!(v, [4., 2., 5.]);
    }
    {
        let a = black_box([3., -1., 2.]);
        let mut v = [2., 3., -1., 7.];
        assert_eq!(jcopied_sum(&a, &v), (4., 4.));
        assert_eq!(rcopied_sum(&a, &mut v, 2.), 4.);
        assert_eq!(v, [4., 5., 1., 7.]);
        let mut q = [2., -1.];
        assert_eq!(jcloned_sum(&[4., 2.], &q), (6., 1.));
        assert_eq!(rcloned_sum(&[4., 2.], &mut q, -3.), 6.);
        assert_eq!(q, [-1., -4.]);
        assert_eq!(rcloned_sum(&[], &mut [], 1.).to_bits(), (-0f32).to_bits());
    }
    assert_eq!(dmut_input(&mut primal, &mut direction), -12.);
    assert_eq!((primal, direction), (3., -2.));
    let vector = black_box([1., 2., 3.]);
    let mut grad = [0.; 3];
    assert_eq!(dsquares(&vector, &mut grad, 1.), 14.);
    assert_eq!(grad, [2., 4., 6.]);
    assert_eq!(dsquares(&vector, &mut grad, -0.5), 14.);
    assert_eq!(grad, [1., 2., 3.]);
    let mut sums = [1.; 5];
    assert_eq!(darray_sum(&black_box([1., 2., 3., 4., 5.]), &mut sums, 2.), 15.);
    assert_eq!(sums, [3.; 5]);
    let tuple = black_box((1.0, 2.0, 3.0));
    let mut shadow_tuple = (1., -1., 2.);
    assert_eq!(dtuple(&tuple, &mut shadow_tuple, 2.), 14.);
    assert_eq!(shadow_tuple, (3., 3., 8.));
    let mut pair = (1., -0.0);
    assert_eq!(dtuple_choice(&black_box((3., 2.)), &mut pair, 2.), 9.);
    assert_eq!((pair.0, pair.1.to_bits()), (13., (-0.0f32).to_bits()));
    assert_eq!(dtuple_choice(&black_box((1., 4.)), &mut pair, -3.), 4.);
    assert_eq!(pair, (13., -3.));
    jempty();
    assert_eq!(EVENTS.load(Relaxed), 1);
    rempty();
    assert_eq!(EVENTS.load(Relaxed), 2);
    jconstant(black_box(-0.0));
    assert_eq!(EVENTS.load(Relaxed), 4);
    rconstant(black_box(1.25), black_box(-4.5));
    assert_eq!(EVENTS.load(Relaxed), 12);
    {
        let mut dst = [0., 1., 2., 3.];
        jconst_slice(&mut dst[1..], 2., black_box(&[-1, 4]));
        assert_eq!(dst, [0., -1., 10., 3.]);
        rconst_slice(&mut dst[..1], -3., black_box(&[2, 4, 6]));
        assert_eq!(dst, [-6., -1., 10., 3.]);
        jconst_slice(&mut [], 1., &[1]);
        rconst_slice(&mut dst, 1., &[]);
        let mut pair = [1., 2.];
        assert_eq!(rconst_array(&mut pair, &dst, f32::NAN), 9.);
        assert_eq!(pair, [1., 8.]);
    }
    assert_eq!(rconst_square(black_box(2.), f64::NAN), 4.);
    {
        let mut x = black_box(2f32);
        assert_eq!(rconst_update(&mut x, 0.), 6.);
        assert_eq!(x, 3.);
        rconst_update_only(&mut x, f32::INFINITY);
        assert_eq!(x, 4.);
    }
    {
        let (mut x, y) = (black_box(2f32), black_box(3.5f64));
        rassign_const(&mut x);
        assert_eq!(x, 1.);
        jinc_const(&mut x, &y, black_box(-2), true);
        assert_eq!(x, -6.);
        rinc_const(&mut x, &y, black_box(3), false);
        assert_eq!(x, -16.5);
    }
    let (mut untouched, mut tangent) = (-0.0, f64::from_bits(0x7ff8000000000042));
    marked_noop((), &mut untouched, &mut tangent);
    assert_eq!(untouched.to_bits(), (-0.0f64).to_bits());
    assert_eq!(tangent.to_bits(), 0x7ff8000000000042);
    assert_eq!(jmarker(Marker, 2., 1., -1., (), 3., 2., 4.), [6., 7., 5.]);
    assert_eq!(rmarker(Marker, 2., (), 3., -2.), (6., -6., -4.));
    let word = SharedBits { bits: (-3.0f64).to_bits() };
    let mut slope = SharedBits { right: 2.0 };
    assert_eq!(j_union(&word, &slope, &SharedBits { left: -1. }), [9., -12., 6.]);
    assert_eq!(r_union(&word, &mut slope, -2.), 9.);
    assert_eq!(unsafe { slope.left }, 14.);
    // Opposite edges must cancel before the existing shadow is added.
    // Storing each contribution separately would round away the 14.
    assert_eq!(r_cancel_union(&word, &mut slope, 1e30), 0.);
    assert_eq!(unsafe { slope.right }, 14.);
    let mut input = black_box(7.0f32);
    let mut shadow = 0.0;
    assert_eq!(dshared(&input, &mut shadow, 1.), 49.);
    assert_eq!(shadow, 14.);
    assert_eq!(dmutable(&mut input, &mut shadow, 2.), 49.);
    assert_eq!((input, shadow), (7., 42.));
    let (x, y) = black_box((2.0f64, 3.0f64));
    let (mut dx, mut dy) = (5., 1.);
    assert_eq!(dmixed(&x, &mut dx, y, -2.), (8., -4.));
    assert_eq!(dx, -3.);
    drefs(&x, &mut dx, &y, &mut dy, 2.);
    assert_eq!((dx, dy), (3., 5.));
    assert_eq!(drem(black_box(-7.), 2., 3., 4.), (-1., 10.));
    assert_eq!(drem(black_box(7.), 2., -3., 4.), (1., 10.));
    assert_eq!(drem(black_box(1.), 0., 0.1, 1.), (1.0 % 0.1, -9.));
    assert_eq!(rrem(black_box(7.), 2., 3.), (1., 3., -9.));
    assert_eq!(rrem(black_box(-7.), 2., 3.), (-1., 3., 9.));
    assert_eq!(dleast(black_box(1.), 3., 2., f64::INFINITY), (1., 3.));
    assert_eq!(dleast(black_box(f64::NAN), 3., 2., 5.), (2., 5.));
    assert_eq!(dleast(black_box(2.), 3., f64::NAN, 5.), (2., 3.));
    let (value, slope) = dleast(black_box(0.), 3., -0., 5.);
    assert_eq!((value.to_bits(), slope), ((-0.0f64).to_bits(), 5.));
    assert_eq!(rgreatest(black_box(1.), 2., 3.), (2., 0., 3.));
    assert_eq!(rgreatest(black_box(2.), 1., 3.), (2., 3., 0.));
    assert_eq!(rgreatest(black_box(2.), 2., 3.), (2., 0., 3.));
    assert_eq!(rgreatest(black_box(2.), f32::NAN, 3.), (2., 3., 0.));
    // Exact powers of two give independent answers for the base derivative
    // k*n*2^(e*(n-1)), even when the coefficient alone is unrepresentable.
    let p = |e: i32| f64::from_bits(((1023 + e) as u64) << 52);
    for (x, k, n, expected) in [
        (f64::MAX, 0.25, 2, f64::MAX / 2.),
        (-f64::MAX, 0.25, 2, -f64::MAX / 2.),
        (p(600), p(-500), 3, 3. * p(700)),
        (p(-600), p(500), 3, 3. * p(-700)),
        (-p(400), p(500), -2, p(-699)),
        (p(-600), p(-500), -1, -p(700)),
        (p(80), p(-500), 16, p(704)),
        (-p(80), p(500), -16, p(-856)),
        (p(-540), f64::MAX, 3, 3. * (f64::MAX * p(-540)) * p(-540)),
        (f64::MAX, -0., 2, -0.),
        (-f64::MAX, -0., 2, 0.),
    ] {
        assert_eq!(dpow_int(black_box(x), k, n).1.to_bits(), expected.to_bits());
        assert_eq!(dpow_real(black_box(x), k, n as f64).1.to_bits(), expected.to_bits());
    }
    let q = |e: i32| f32::from_bits(((127 + e) as u32) << 23);
    for (x, k, n, expected) in [
        (f32::MAX, 0.25, 2, f32::MAX / 2.),
        (q(80), q(-80), 3, 3. * q(80)),
        (q(-80), q(80), 3, 3. * q(-80)),
        (-q(60), q(100), -2, q(-79)),
        (q(-80), q(-80), -1, -q(80)),
        (f32::MAX, -0., 2, -0.),
        (-f32::MAX, -0., 2, 0.),
    ] {
        assert_eq!(rpow_int(black_box(x), n, k).1.to_bits(), expected.to_bits());
        assert_eq!(rpow_real(black_box(x), n as f32, k).1.to_bits(), expected.to_bits());
    }
    assert_eq!(dpow_real(black_box(0.), 1., 0.5).1, f64::INFINITY);
    assert_eq!(dpow_real(black_box(4.), 2., 0.5), (2., 0.5));
    assert_eq!(dpow_real(black_box(-2.), 2., 3.), (-8., 24.));
    assert_eq!(dpow_real(black_box(0.), 2., 1.), (0., 2.));
    assert_eq!(dpow_real(black_box(f64::NAN), f64::INFINITY, 0.), (1., 0.));
    assert_eq!(dpow_real(black_box(-1.), 1., -9007199254740992.), (1., 9007199254740992.));
    let (p, dx, dn) = rpow_real(black_box(2.), 3., 2.);
    assert_eq!((p, dx), (8., 24.));
    assert!((dn - 16. * 2f32.ln()).abs() < 0.00001);
    assert_eq!(rpow_real(black_box(0.), 2., 1.), (0., 0., 0.));
    assert_eq!(rpow_real(black_box(1.), 2., 1.), (1., 2., 0.));
    assert_eq!(dpow_int(black_box(2.), 2., -3), (0.125, -0.375));
    assert_eq!(dpow_int(black_box(0.), 2., 1), (0., 2.));
    assert_eq!(dpow_int(black_box(f64::NAN), f64::INFINITY, 0), (1., 0.));
    assert_eq!(dpow_int(black_box(-1.), 1., i32::MIN), (1., 2147483648.));
    assert_eq!(dpow_int(black_box(-1.), 1., i32::MAX), (-1., 2147483647.));
    assert_eq!(rpow_int(black_box(-1.), 16_777_217, 2.), (-1., 33_554_432.));
    assert_eq!(dabs_pair(black_box(-2.), 3., -5.), [2., -3., 5.]);
    let [p, a, b] = dabs_pair(black_box(-0.), 4., -1.);
    assert_eq!((p.to_bits(), a, b), (0, -4., 1.));
    assert_eq!(dabs_pair(black_box(0.), 4., -1.), [0., 4., -1.]);
    assert_eq!(rfraction(black_box(-2.25), 3.), (0.25, -3.));
    assert_eq!(rfraction(black_box(2.25), 3.), (0.25, 3.));
    assert_eq!(drounded(black_box(2.5), f64::INFINITY), (231., 0.));
    assert_eq!(drounded(black_box(-2.5), -2.), (-321., 0.));
    let (z, dz) = rstep(black_box(-0.5), f32::NAN);
    assert_eq!((z.to_bits(), dz), ((-0.0f32).to_bits(), 0.));
    let (p, d) = dsign(black_box(-0.), 3., 0., f64::NAN);
    assert_eq!((p.to_bits(), d), (0, -3.));
    assert_eq!(dsign(black_box(2.), 3., -0., 7.), (-2., -3.));
    assert_eq!(rsign(black_box(-2.), 1., 3.), (-3., 0.));
    assert_eq!(rsign(black_box(-2.), -1., 3.), (3., 0.));
    let expected = std::f64::consts::LOG2_E + std::f64::consts::LOG10_E;
    assert_eq!(dlogs(black_box(f64::MAX), f64::MAX), expected);
    assert_eq!(rexp(black_box(3.), -2.), (8., -16. * std::f32::consts::LN_2));
    // Rounding the product before the addition would lose this residual.
    let delta = 1.0f64 / 134217728.;
    let (a, b) = (black_box(1. + delta), black_box(1. - delta));
    assert_eq!(dfused(a, 1., 0., b, 0., 1., -1., 0., 1.), [-delta*delta, b, a+1.]);
    assert_eq!(rfused(black_box(2.), 3., -5., 2.), (6., 4., 2.));
    assert_eq!(dcross(black_box(3.), 1., 0., 2., 0., 1.), [110., 135., 1.]);
    assert_eq!(dcross(black_box(2.), 1., 0., 3., 0., 1.), [102., 9., 121.]);
    assert_eq!(rcross(black_box(3.), 2., -2.), (110., -270., -2.));
    assert_eq!(rcross(black_box(2.), 3., 2.), (102., 18., 242.));
    assert_eq!(rseries(black_box(2.), 1., 2, -2.), (-80., -22.));
    assert_eq!(rseries(black_box(2.), 1., 0, 3.), (3., 0.));
    assert_eq!(rpick(black_box(2.), 4., 3., 2, -2.), (6., -6., 0.));
    assert_eq!(rpick(black_box(-2.), 4., 3., 2, -2.), (12., 0., -6.));
    assert_eq!(rpick(black_box(-2.), 4., f32::INFINITY, 2, 1.),
               (f32::INFINITY, 0., f32::INFINITY));
    assert_eq!(rhalve(black_box(16.), 2.), 0.125);
    assert_eq!(dswitch(black_box(1.), 2., black_box(3)), (5., 4.));
    assert_eq!(dswitch(black_box(1.), 2., black_box(0)), (1., 2.));
    assert_eq!(dpower(black_box(2.), 1., -3., black_box(3)), [8., 12., -36.]);
    assert_eq!(dpower(black_box(2.), 1., -3., black_box(0)), [1., 0., 0.]);
    assert_eq!(dcountdown(black_box(3), 5., 4.), 0.5);
    assert_eq!(dcountdown(black_box(-1), 5., 4.), 4.);
    assert_eq!(drecurrence(black_box(2.), 1., 0., 1., 0., 1., 2.), [26., 40., 11.]);
    assert_eq!(drecurrence(black_box(2.), 1., 0., 1., 0., 1., 0.), [2., 1., 0.]);
    assert_eq!(dstep(black_box(-2.), 1., 0., 5., 2., 0., 1., -3., 2.), [0., 0.5, -1.5]);
    assert_eq!(dstep(black_box(2.), 1., 0., 5., 2., 0., 1., -3., 2.), [0.25, 0., 1.25]);
    assert_eq!(dhalf(black_box(16.), 2.), (1., 0.125));
    assert_eq!(dhalf(black_box(0.5), -2.), (0.5, -2.));
    assert_eq!(dsum(black_box(2.), 3., 4.), (8., 12.));
    assert_eq!(dsum(black_box(f32::NAN), 3., 0.), (0., 0.));
    assert_eq!(dreset(black_box(-2.), 4., 2.), 0.);
    assert_eq!(dreset(black_box(2.), 4., 2.), 1.);
    assert_eq!(dproduct(black_box(3.), 1., 0., 4., 0., 1.), [12., 4., 3.]);
    assert_eq!(dproduct(black_box(3.), -2., 5., 4., 7., 0.), [12., 13., 20.]);
    assert_eq!(dscaled(black_box(2.), 1., -3., 5., 0.5), [0.5, -1.5, 2.5]);
    assert_eq!(dscaled(black_box(-2.), 1., -3., 5., 0.5), [-1., 3., -5.]);
    assert_eq!(dpiece(black_box(4.), 2., 3., 1.), (6., 3.5));
    assert_eq!(dpiece(black_box(-4.), 2., 3., 1.), (-6., -0.5));
    assert_eq!(dpiece(black_box(-0.), 2., 3., 1.), (9., 6.));
    assert_eq!(dpiece(black_box(f64::NAN), 2., 3., 1.), (9., 6.));
    assert_eq!(rmaxsq(black_box(2.), 2., -0.5), (4., -2., 0.));
    assert_eq!(rmaxsq(black_box(f32::NAN), 3., 2.), (9., 0., 12.));
    // The inactive operand has no tangent, even with nonfinite primals.
    let (p, d) = dscale(black_box(f64::INFINITY), 2., 0.5);
    assert_eq!((p, d), (f64::INFINITY, 1.));
    let (p, d) = dscale(black_box(f64::NAN), 1., -2.);
    assert!(p.is_nan());
    assert_eq!(d, -2.);
    let (p, d) = dscale(black_box(0.), 0., -2.);
    assert_eq!(p.to_bits(), (-0.0f64).to_bits());
    assert_eq!(d.to_bits(), (-0.0f64).to_bits());
    assert_eq!(rchain(black_box(2.), 4., -2.), (37., -32., -26.));
    assert_eq!(rloss(black_box(6.), 4., 2., 0.5), (1., -3.));
    let slope: f64 = rlog(black_box(0.), 4.);
    assert_eq!(slope, 0.5);
    assert_eq!(runused(black_box(1.), 2., 3.), (1., 3., 0.));
    assert_eq!(dchain(black_box(2.), 3., 4., 1.), (37., 61.));
    let x = black_box(0.5f64);
    let (s, c) = x.sin_cos();
    let (p, dx, dk) = rcircle(x, 2., 3.);
    assert_eq!(p, s + 2. * c);
    assert!((dx - 3. * (c - 2. * s)).abs() < 1e-14);
    assert_eq!(dk, 3. * c);
    let (p, d) = jcircle(x, 3., 2., 4.);
    assert_eq!(p, s + 2. * c);
    assert!((d - (7. * c - 6. * s)).abs() < 1e-14);
    for x in [black_box(0.25f32), black_box(-0.25), black_box(-0.)] {
        let (s, c) = x.sin_cos();
        let pair = if x > 0. { (s - c, c + s) } else { (s, c) };
        assert_eq!(jturn(x, 1.), pair);
        assert_eq!(rturn(x, 1.), pair);
    }
    assert!(jturn(black_box(-0.), 1.).0.is_sign_negative());
    assert!(rturn(black_box(f32::NAN), 1.).1.is_nan());
    polar32::run();
    polar64::run();
    inverse32::run();
    inverse64::run();
    standard32::run();
    standard64::run();
    assert_eq!(jcustom_tanh(black_box(3.), 2.), (9., 12.));
    assert_eq!(dmath(black_box(0.), 4.), (3., 9.));
    assert!((dwave(black_box(1.), 2.) + 1.6829419).abs() < 1e-6);
    assert_eq!(dpoly(black_box(4.), 2., 5.), (-9., -10.));
    assert_eq!(dquot(black_box(6.), 5., 2., 1.), 1.);
    assert_eq!(dlinear(black_box(3.), 4., 0.5), (12., 1.5));
    assert_eq!(dbias(black_box(4.), 1., 3.), (3., 0.));
}
"""
MODIFIED_PULLBACK = HEADER + """
#[autodiff_reverse(df, Duplicated, Duplicated)]
fn f(x: &[f64; 2], out: &mut f64) { *out = x[0] * x[1]; }
#[autodiff_forward(h, Dual, Dual, Dual, Dual)]
fn wrap(x: &[f64; 2], g: &mut [f64; 2], y: &mut f64, s: &mut f64) {
    df(x, g, y, s);
    *y += 1.;
}
fn main() { h(&[2.; 2], &[3.; 2], &mut [0.; 2], &mut [0.; 2],
              &mut 0., &mut 0., &mut 1., &mut 0.); }
"""
# Object-only failure case. Never execute this incompatible function ABI.
MISMATCHED_POINTER = HEADER + """
fn bits(x: f64) -> u64 { x.to_bits() }
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f64) -> f64 {
    const OP: fn(f64) -> f64 = unsafe {
        std::mem::transmute::<fn(f64) -> u64, fn(f64) -> f64>(bits)
    };
    OP(x)
}
fn main() { std::hint::black_box(df(2., 3.)); }
"""
POINTER_ARG = HEADER + """
fn square(x: f32) -> f32 { x * x }
#[autodiff_reverse(df, Const, Active, Active)]
fn f(op: fn(f32) -> f32, x: f32) -> f32 { op(x) }
fn main() { black_box(df(black_box(square), 2., 3.)); }
"""
REASSIGNED = HEADER + """
fn square(x: f32) -> f32 { x * x }
fn negate(x: f32) -> f32 { -x }
#[autodiff_forward(df, Dual, Const, Dual)]
fn f(x: f32, switch: bool) -> f32 {
    let mut op: fn(f32) -> f32 = square;
    if switch { op = negate; }
    op(x)
}
fn main() { black_box(df(2., 3., black_box(true))); }
"""
READ_OUTPUT = HEADER + """
#[autodiff_forward(df, Dual, Dual)]
fn f(a: &[f32], y: &mut [f32]) { y[0] = y[0] * a[0]; }
fn main() { df(&[1.], &[2.], &mut [3.], &mut [4.]); }
"""
PACKED_VALUE = HEADER + """
#[derive(Clone, Copy)]
#[repr(packed)]
struct Record { _byte: u8, x: f32 }
#[autodiff_forward(df, Dual, Dual)]
fn f(a: Record) -> f32 { a.x * a.x }
fn main() { let a = Record { _byte: 1, x: 2. }; black_box(df(a, a)); }
"""
OPAQUE_MAP = HEADER + """
#[autodiff_reverse(df, 2, Duplicated, Const, Duplicated)]
fn f(a: &[f64; 3], b: &[f64; 1], y: &mut [f64; 1]) {
    y[0] = a.iter().map(|x| black_box(*x) * b[0]).sum();
}
fn main() { df(&[1.; 3], &mut [0.; 3], &mut [0.; 3], &[5.], &mut [0.], &mut [1.], &mut [1.]); }
"""

FLOAT_BITS = HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn f(x: &u32) -> u32 { (f32::from_bits(*x) * 2.).to_bits() }
fn main() { black_box(df(&1, &mut 0, 1)); }
"""

QUAD_REMAINDER = "#![feature(f128)]\n" + HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn f(a: &f128) -> f128 { *a % 2.0 }
fn main() { black_box(df(&3., &mut 0., 1.)); }
"""

HEADER_PRODUCT = HEADER + """
#[repr(C)]
struct Packet<T: ?Sized> { bias: f32, data: T }
#[autodiff_reverse(df, Duplicated, Active)]
fn f(p: &Packet<[f32]>) -> f32 { p.bias * p.data.iter().sum::<f32>() }
fn main() {
    let p = Packet { bias: 2., data: [1., 3.] };
    let mut shadow = Packet { bias: 0., data: [0.; 2] };
    black_box(df(&p, &mut shadow, 1.));
}
"""

BOX_WRITE = HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn f(p: &mut Box<f32>) -> f32 { **p = 2.; **p }
fn main() { black_box(df(&mut Box::new(3.), &mut Box::new(0.), 1.)); }
"""

RAW_WRITE = HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn f(p: *mut f32) -> f32 { unsafe { *p = 2.; *p } }
fn main() { black_box(df(&mut 3., &mut 0., 1.)); }
"""

ARRAY_NAMESAKE = HEADER + """
#[inline(never)]
fn sqrt(x: f64) -> f64 {
    static N: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
    N.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    x
}
#[autodiff_reverse(df, Duplicated, Active)]
fn f(a: &[f64; 3]) -> f64 {
    let mut sum = 0.;
    for i in 0..3 { sum += sqrt(a[i]); }
    sum
}
fn main() { black_box(df(&[1.; 3], &mut [0.; 3], 1.)); }
"""

ARRAY_CONTROL = HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn f(a: &[f64; 3]) -> f64 {
    let mut sum = 0.;
    for i in 0..3 {
        if a[i] < 0. { break; }
        sum += a[i];
    }
    sum
}
fn main() { black_box(df(&[1.; 3], &mut [0.; 3], 1.)); }
"""

PARTIAL_COPY = HEADER + """
#[inline(never)]
fn copy(src: *const f32, dst: *mut f32, n: usize) {
    unsafe { std::ptr::copy_nonoverlapping(src, dst, n); }
}
#[autodiff_reverse(df, Duplicated, Active)]
fn f(a: &[f32; 4]) -> f32 {
    let mut tmp = [0.; 4];
    copy(a.as_ptr(), tmp.as_mut_ptr(), 3);
    tmp[3]
}
fn main() { black_box(df(&[1.; 4], &mut [0.; 4], 1.)); }
"""
MUTATING_COPY = PARTIAL_COPY.replace("(), 3);", "(), 4);").replace("dst, n);", "dst, n); *dst = 7.;")

CUSTOM_SIN_COS = HEADER + """
#[inline(never)]
fn sin_cos(x: f64) -> (f64, f64) { (x * x, x) }

#[autodiff_forward(df, Dual, Dual)]
fn f(x: f64) -> f64 { sin_cos(x).0 }

fn main() { black_box(df(black_box(2.), 1.)); }
"""

FOREIGN_CBRT = HEADER + """
unsafe extern "C" {
    #[link_name = "fabs"]
    fn cbrt(x: f64) -> f64;
}
#[autodiff_reverse(df, Active, Active)]
fn f(x: f64) -> f64 { unsafe { cbrt(x) } }
fn main() { black_box(df(2., 1.)); }
"""

MIXED_FOREIGN_SQRT = HEADER + """
unsafe extern "C" {
    #[link_name = "fabs"]
    fn sqrt(x: f64) -> f64;
}
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f32) -> f64 { unsafe { sqrt(x as f64) } }
fn main() { black_box(df(black_box(2.), 1.)); }
"""

MIXED_MUTABLE = HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn f(x: &mut f32) -> f64 { *x *= *x; *x as f64 }
fn main() { black_box(df(&mut black_box(2.), &mut 1., 1.)); }
"""

MIXED_CYCLIC = HEADER + """
#[autodiff_forward(df, Dual, Const, Dual)]
fn f(x: f32, mut n: usize) -> f64 {
    let mut s = 0.;
    while n > 0 { s += x as f64; n -= 1; }
    s
}
fn main() { black_box(df(black_box(2.), 1., black_box(2))); }
"""

MIXED_LOOP_HELPER = HEADER + """
#[inline(never)]
fn repeat(x: f64, mut n: usize) -> f64 {
    let mut s = 0.;
    while n > 0 { s += x; n -= 1; }
    s
}
#[autodiff_forward(df, Dual, Const, Dual)]
fn f(x: f32, n: usize) -> f64 { repeat(x as f64, n) }
fn main() { black_box(df(black_box(2.), 1., black_box(2))); }
"""

MIXED_NESTED_FOREIGN = HEADER + """
unsafe extern "C" {
    #[link_name = "fabs"]
    fn sqrt(x: f64) -> f64;
}
#[inline(never)]
fn narrow(x: f64) -> f32 { unsafe { sqrt(x) as f32 } }
#[inline(never)]
fn transform(x: f32) -> f64 { narrow(x as f64) as f64 }
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f32) -> f64 { transform(x) }
fn main() { black_box(df(black_box(2.), 1.)); }
"""

MIXED_NESTED_WRITE = HEADER + """
use std::sync::atomic::{AtomicUsize, Ordering};
static COUNT: AtomicUsize = AtomicUsize::new(0);
#[inline(never)]
fn narrow(x: f64) -> f32 {
    COUNT.fetch_add(1, Ordering::Relaxed);
    x as f32
}
#[inline(never)]
fn transform(x: f32) -> f64 { narrow(x as f64) as f64 }
#[autodiff_reverse(df, Active, Active)]
fn f(x: f32) -> f64 { transform(x) }
fn main() { black_box(df(black_box(2.), 1.)); }
"""

MIXED_NESTED_MISMATCH = HEADER + """
#[inline(never)]
fn first(x: f64) -> f32 { x as f32 }
#[inline(never)]
fn second(x: f64) -> f32 { (x * x) as f32 }
#[inline(never)]
fn transform(x: f32, choose: bool) -> f64 {
    let p: fn(f64) -> f32 = if choose { first } else { second };
    p(x as f64) as f64
}
#[autodiff_forward(df, Dual, Const, Dual)]
fn f(x: f32, choose: bool) -> f64 { transform(x, choose) }
fn main() { black_box(df(black_box(2.), 1., black_box(true))); }
"""

MIXED_NESTED_RECURSION = HEADER + """
#[inline(never)]
fn narrow(x: f64) -> f32 { if x < 0. { x as f32 } else { transform(x as f32) as f32 + 1. } }
#[inline(never)]
fn transform(x: f32) -> f64 { narrow(x as f64 - 1.) as f64 }
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f32) -> f64 { transform(x) }
fn main() { black_box(df(black_box(2.), 1.)); }
"""

CUSTOM_FROM = HEADER + """
mod local {
    use std::sync::atomic::{AtomicUsize, Ordering};
    static COUNT: AtomicUsize = AtomicUsize::new(0);
    pub trait From { fn from(x: f32) -> Self; }
    impl From for f64 {
        #[inline(never)]
        fn from(x: f32) -> f64 {
            COUNT.fetch_add(1, Ordering::Relaxed);
            2. * x as f64
        }
    }
}
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f32) -> f64 { <f64 as local::From>::from(x) }
fn main() { black_box(df(black_box(2.), 1.)); }
"""

FOREIGN_TANH = HEADER + """
unsafe extern "C" {
    #[link_name = "fabs"]
    fn tanh(x: f64) -> f64;
}
#[autodiff_reverse(df, Active, Active)]
fn f(x: f64) -> f64 { unsafe { tanh(x) } }
fn main() { black_box(df(2., 1.)); }
"""

CONST_ARRAY_WRITE = HEADER + """
#[autodiff_reverse(df, Const, Active, Active)]
fn f(a: &mut [f32; 2], x: f32) -> f32 { a[0] = x; x * x }
fn main() { black_box(df(&mut [1., 2.], 2., 3.)); }
"""

CONST_SLICE_WRITE = HEADER + """
#[autodiff_reverse(df, Const, Active, Active)]
fn f(a: &mut [f32], x: f32) -> f32 { a[0] = x; x * x }
fn main() { black_box(df(&mut [1.], 2., 3.)); }
"""

CUSTOM_VEC_VIEW = HEADER + """
trait View {
    fn as_slice(&self) -> &[f64];
}
impl View for Vec<f64> {
    #[inline(never)]
    fn as_slice(&self) -> &[f64] { &self[1..] }
}
#[autodiff_reverse(df, Duplicated, Active)]
fn f(a: &Vec<f64>) -> f64 { View::as_slice(a).iter().sum() }
fn main() { black_box(df(&vec![1., 2.], &mut vec![0., 0.], 1.)); }
"""

VECTOR_SUBSLICE = HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn f(a: &Vec<f64>) -> f64 { a[1..].iter().sum() }
fn main() { black_box(df(&vec![1., 2.], &mut vec![0., 0.], 1.)); }
"""

ADAPTED_PRODUCT = HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn adapted(x: &[f64]) -> f64 {
    x.iter().copied().fold(1., |acc, value| acc * value)
}
fn main() { black_box(df(&[2., 3.], &mut [0.; 2], 1.)); }
"""

CUSTOM_FOLD = HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn product(a: &[f64]) -> f64 { a.iter().fold(1., |x, y| x * y) }
fn main() { black_box(df(&[2., 3.], &mut [0.; 2], 1.)); }
"""

LOOP = HEADER + """
#[inline(never)]
fn helper(mut x: f64) -> f64 { while x > 1. { x = x*0.5; } x }
#[autodiff_reverse(df, Active, Active)]
fn f(x: f64) -> f64 { helper(helper(x)) }
fn main() { black_box(df(black_box(2.), 1.)); }
"""
CALLEE_BRANCH = HEADER + """
#[inline(never)]
fn id(x: f64) -> f64 { x }
#[inline(never)]
fn helper(x: f64) -> f64 { if x > 0. { id(x) } else { -x } }
#[autodiff_forward(df, Dual, Dual)]
fn f(mut x: f64) -> f64 {
    while x > 1. { x = helper(x) * 0.5; }
    x
}
fn main() { black_box(df(black_box(2.), 1.)); }
"""
RECURSIVE = HEADER + """
#[inline(never)]
#[allow(unconditional_recursion)]
fn recurse(x: f64) -> f64 { recurse(x + 1.) }
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f64) -> f64 { recurse(x) }
fn main() { black_box(df(black_box(2.), 1.)); }
"""
INTEGER_OPS = HEADER + """
#[inline(never)]
fn inc(x: f32) -> f32 { x + 1. }

#[inline(never)]
fn square_mut_input(x: f32) -> f32 { x * x }

#[autodiff_forward(jby_call, Dual, Const, Dual)]
#[autodiff_reverse(rby_call, Duplicated, Const, Active)]
fn by_call(x: &mut f32, mut n: usize) -> f32 {
    while n > 0 { *x = inc(*x); n -= 1; }
    *x = square_mut_input(*x);
    *x + 2.
}

#[inline(never)]
fn checked_helper(x: f32, n: u8) -> f32 { x + (n + 1) as f32 }

#[autodiff_forward(jnested_check, Dual, Const, Dual)]
#[autodiff_reverse(rnested_check, Duplicated, Const, Active)]
fn nested_check(x: &mut f32, n: u8) -> f32 {
    *x *= 2.;
    *x = checked_helper(*x, n);
    *x
}

#[autodiff_forward(jadvance, Dual, Const, Dual)]
#[autodiff_reverse(radvance, Duplicated, Const, Active)]
fn advance(x: &mut f32, mut n: u8) -> f32 {
    while n > 0 { *x *= 2.; n -= 1; }
    *x + 1.
}

#[autodiff_forward(jafter, Dual, Const, Dual)]
#[autodiff_reverse(rafter, Duplicated, Const, Active)]
fn after(x: &mut f32, n: u8) -> f32 {
    *x *= 2.;
    *x + (n + 1) as f32
}

#[autodiff_reverse(rrollover, Duplicated, Const, Active)]
#[autodiff_forward(jrollover, Dual, Const, Dual)]
fn rollover(x: &mut f32, mut n: u8) -> f32 {
    while n != 0 { *x *= 2.; n += 1; }
    *x
}

#[autodiff_forward(jgate, Dual, Const, Dual)]
#[autodiff_reverse(rgate, Active, Const, Active)]
fn gate(x: f64, flag: bool) -> f64 {
    x * ((flag as i16) + (x > 0.) as i16) as f64
}

#[autodiff_forward(jthreshold, Dual, Const, Dual)]
#[autodiff_reverse(rthreshold, Active, Const, Active)]
fn threshold(x: f32, mut n: u8) -> f32 {
    let mut count = 0u16;
    while n != 0 {
        count += (x > n as f32) as u8 as u16;
        n -= 1;
    }
    x * (count as f32)
}

#[autodiff_forward(dneg, Dual, Const, Dual)]
fn neg_gain(x: f64, gain: i16) -> f64 { x * (-gain) as f64 }

#[autodiff_reverse(rflip, Active, Const, Const, Active)]
fn flip(x: f64, mut gain: i8, mut n: u8) -> f64 {
    while n != 0 {
        gain = -gain;
        n -= 1;
    }
    x * gain as f64
}

#[autodiff_forward(dshift, Dual, Const, Const, Dual)]
fn shift(x: f32, n: u8, bits: u32) -> f32 { x * (n << bits) as f32 }

#[autodiff_reverse(dright, Active, Const, Const, Active)]
fn right(x: f64, n: i16, bits: i8) -> f64 { x * (n >> bits) as f64 }

#[autodiff_forward(dmask, Dual, Const, Const, Dual)]
#[autodiff_reverse(rmask, Active, Const, Const, Active)]
fn mask(x: f64, mut n: u32, bits: u16) -> f64 {
    let mut y = 0.;
    while n != 0 {
        let byte = (n & 255) as u8;
        let gain = ((!(byte ^ 3) | 4) as i8) as i32;
        y += x * (gain as f64);
        n >>= bits;
    }
    y
}

#[autodiff_forward(dadd, Dual, Const, Dual)]
fn add(x: f32, n: u8) -> f32 { x * (n + 1) as f32 }

#[autodiff_reverse(dsub, Active, Const, Active)]
fn sub(x: f64, n: i16) -> f64 { x * (n - 1) as f64 }

#[autodiff_reverse(dmul, Active, Const, Active)]
fn mul(x: f64, n: i64) -> f64 { x * (n * 2) as f64 }

#[autodiff_forward(dloop_mul, Dual, Const, Const, Dual)]
fn loop_mul(x: f32, mut factor: i8, mut n: u32) -> f32 {
    while n != 0 {
        factor *= 2;
        n -= 1;
    }
    x * (factor as f32)
}

fn main() {
    match std::env::args().nth(1).as_deref() {
        Some("unwind") => {
            use std::panic::{catch_unwind, AssertUnwindSafe};
            for case in 0..6 {
                let (mut x, mut dx) = (black_box(2.), 3.);
                let n = black_box(if matches!(case, 2 | 3) { 254 } else { 255 });
                let result = catch_unwind(AssertUnwindSafe(|| {
                    match case {
                        0 => { black_box(jafter(&mut x, &mut dx, n)); }
                        1 => { black_box(rafter(&mut x, &mut dx, n, 4.)); }
                        2 => { black_box(jrollover(&mut x, &mut dx, n)); }
                        3 => { black_box(rrollover(&mut x, &mut dx, n, 4.)); }
                        4 => { black_box(jnested_check(&mut x, &mut dx, n)); }
                        _ => { black_box(rnested_check(&mut x, &mut dx, n, 4.)); }
                    }
                }));
                assert!(result.is_err());
                // Either one write before the assertion, or two loop
                // iterations before incrementing 255. No shadow commit.
                assert_eq!((x, dx), (if matches!(case, 2 | 3) { 8. } else { 4. }, 3.));
            }
        }
        Some("after") => {
            let (mut x, mut dx) = (2., 3.);
            assert_eq!(jafter(&mut x, &mut dx, black_box(255)), (4., 6.));
            assert_eq!((x, dx), (4., 6.));
        }
        Some("rollover") => {
            let (mut x, mut dx) = (2., 3.);
            assert_eq!(rrollover(&mut x, &mut dx, black_box(255), 4.), 4.);
            assert_eq!((x, dx), (4., 14.));
        }
        Some("neg") => assert_eq!(dneg(2., 3., black_box(i16::MIN)), (-65536., -98304.)),
        Some("loop-neg") => assert_eq!(rflip(2., black_box(i8::MIN), 1, 3.), (-256., -384.)),
        Some("shl") => assert_eq!(dshift(2., 3., 7, black_box(8)), (14., 21.)),
        Some("shr") => assert_eq!(dright(2., -9, black_box(-1), 3.), (-2., -3.)),
        Some("loop-shr") => assert_eq!(rmask(2., 3, black_box(33), 3.), (-8., -12.)),
        Some("add") => assert_eq!(dadd(2., 3., black_box(u8::MAX)), (0., 0.)),
        Some("sub") => assert_eq!(dsub(2., black_box(i16::MIN), 3.), (65534., 98301.)),
        Some("mul") => assert_eq!(dmul(2., black_box(i64::MAX), 3.), (-4., -6.)),
        Some("loop") => assert_eq!(dloop_mul(2., 3., black_box(64), 1), (-256., -384.)),
        _ => {
            let (mut x, mut dx) = (2., 3.);
            assert_eq!(jby_call(&mut x, &mut dx, black_box(1)), (11., 18.));
            assert_eq!((x, dx), (9., 18.));
            let (mut x, mut dx) = (1., 5.);
            assert_eq!(rby_call(&mut x, &mut dx, black_box(2), 7.), 11.);
            assert_eq!((x, dx), (9., 72.));
            let (mut x, mut dx) = (2., 3.);
            assert_eq!(jnested_check(&mut x, &mut dx, black_box(4)), (9., 6.));
            assert_eq!((x, dx), (9., 6.));
            let (mut x, mut dx) = (2., 3.);
            assert_eq!(jadvance(&mut x, &mut dx, black_box(3)), (17., 24.));
            assert_eq!((x, dx), (16., 24.));
            let (mut x, mut dx) = (2., 3.);
            assert_eq!(radvance(&mut x, &mut dx, black_box(3), 4.), 17.);
            assert_eq!((x, dx), (16., 56.));
            assert_eq!(dloop_mul(2., 3., black_box(-3), 2), (-24., -36.));
            assert_eq!(jgate(2., 3., black_box(true)), (4., 6.));
            assert_eq!(rgate(-2., black_box(false), 3.), (0., 0.));
            assert_eq!(jthreshold(2., 3., black_box(5)), (2., 3.));
            assert_eq!(rthreshold(3., black_box(5), 4.), (6., 8.));
            assert_eq!(dneg(2., 3., black_box(-7)), (14., 21.));
            assert_eq!(rflip(2., black_box(7), 3, 3.), (-14., -21.));
            assert_eq!(rflip(2., black_box(i8::MIN), 0, 3.), (-256., -384.));
            assert_eq!(dshift(2., 3., black_box(129), 2), (8., 12.));
            assert_eq!(dright(2., black_box(-9), 2, 3.), (-6., -9.));
            assert_eq!(dmask(2., 3., black_box(0x03ff), 8), (12., 18.));
            assert_eq!(rmask(2., black_box(0x03ff), 8, 3.), (12., 18.));
            assert_eq!(rmask(2., black_box(0), 33, 3.), (0., 0.));
            assert_eq!(dadd(2., 3., black_box(4)), (10., 15.));
            assert_eq!(dsub(2., black_box(-3), 3.), (-8., -12.));
            assert_eq!(dmul(2., black_box(-3), 3.), (-12., -18.));
        }
    }
}
"""

MIXED = HEADER + """
#[autodiff_forward(df, Dual, Const, Dual)]
fn f(x: f64, n: u128) -> f64 { x * n as f64 }
fn main() { black_box(df(black_box(2.), 1., 3)); }
"""
WIDE = HEADER + """
#[autodiff_forward(df, 17, Dual, Dual)]
fn f(x: f64) -> f64 { x*x }
fn main() {
    black_box(df(black_box(2.), 1., 2., 3., 4., 5., 6., 7., 8., 9.,
                 10., 11., 12., 13., 14., 15., 16., 17.));
}
"""
AMBIGUOUS = "#![feature(core_intrinsics)]\n#![allow(internal_features)]\n" + HEADER + """
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f64) -> f64 { x*x }
fn other(x: f64) -> f64 { -x }
fn main() {
    let mut p: fn(f64) -> f64 = f;
    if black_box(true) { p = other; }
    let result: (f64, f64) = core::intrinsics::autodiff(p, df, (2.0f64, 1.0f64));
    black_box(result);
}
"""
DYNAMIC = "#![feature(core_intrinsics)]\n#![allow(internal_features)]\n" + HEADER + """
#[autodiff_forward(df, Dual, Dual)]
fn f(x: f64) -> f64 { x*x }
fn other(x: f64) -> f64 { -x }
#[inline(never)]
fn change(p: &mut fn(f64) -> f64) { *p = other; }
fn main() {
    let mut p: fn(f64) -> f64 = f;
    change(&mut p);
    let result: (f64, f64) = core::intrinsics::autodiff(p, df, (2.0f64, 1.0f64));
    black_box(result);
}
"""
MULTIPLE_OUTPUTS = HEADER + """
#[autodiff_reverse(df, Duplicated, Duplicated)]
fn f(x: &mut f32, y: &mut f32) { *x = *x + *y; *y = *y * *x; }
fn main() {
    let (mut x, mut dx, mut y, mut dy) = black_box((2., 1., 3., 1.));
    df(&mut x, &mut dx, &mut y, &mut dy);
}
"""

MULTIPLE_FORWARD_MUTATIONS = HEADER + """
#[autodiff_forward(df, Dual, Dual, Dual)]
fn f(x: &mut f32, y: &mut f32) -> f32 { *x += *y; *y = 0.; *x }
fn main() {
    let (mut x, mut dx) = (black_box(2.), 1.);
    black_box(df(&mut x, &mut dx, &mut 3., &mut 1.));
}
"""

DYNAMIC_FIELD = HEADER + """
#[repr(C, packed)]
#[derive(Clone, Copy)]
struct PackedSample(u8, f32);
struct Samples { data: [PackedSample; 3] }
#[autodiff_reverse(df, Duplicated, Const, Active)]
fn f(p: &Samples, i: usize) -> f32 { p.data[i].1 }
fn main() {
    let p = Samples { data: [PackedSample(0, 3.); 3] };
    let mut dp = Samples { data: [PackedSample(0, 0.); 3] };
    black_box(df(&p, &mut dp, 1, 1.));
}
"""

NESTED_PACKED = HEADER + """
#[repr(packed)]
struct Inner { tag: u8, value: f32 }
struct Record { inner: Inner, other: f32 }
#[autodiff_reverse(df, Duplicated, Active)]
fn f(p: &Record) -> f32 { p.inner.value }
fn make() -> Record { Record { inner: Inner { tag: 1, value: 3. }, other: 0. } }
fn main() { black_box(df(&make(), &mut make(), 1.)); }
"""

DROPPED_MARKER = HEADER + """
struct Marker;
impl Drop for Marker {
    fn drop(&mut self) { black_box(42); }
}
#[autodiff_forward(df, Const, Dual, Dual)]
fn f(_tag: Marker, x: f32) -> f32 { x * x }
fn main() { black_box(df(Marker, 2., 1.)); }
"""

PARTIAL_UNION = HEADER + """
union Word { f: f64, other: u32 }
#[autodiff_reverse(dword, Duplicated, Active)]
fn word(x: &Word) -> f64 { unsafe { x.f * x.f } }
fn main() { black_box(dword(&Word { f: 1. }, &mut Word { f: 0. }, 1.)); }
"""
POINTER_UNION = PARTIAL_UNION.replace("other: u32", "other: *const f64")
PACKED_UNION = PARTIAL_UNION.replace("union Word", "#[repr(packed)] union Word").replace("u32", "u64")

PACKED_FIELD = HEADER + """
#[repr(packed)]
struct Packed { x: f64 }
#[autodiff_reverse(df, Duplicated, Active)]
fn f(p: &Packed) -> f64 { p.x }
fn main() { black_box(df(&Packed { x: 3. }, &mut Packed { x: 0. }, 1.)); }
"""

MIXED_FIELDS = HEADER + """
struct Mixed { x: f32, tag: u128 }
#[autodiff_reverse(df, Duplicated, Active)]
fn f(p: &Mixed) -> f32 { p.x + p.tag as f32 }
fn main() { black_box(df(&Mixed { x: 3., tag: 0 }, &mut Mixed { x: 0., tag: 1 }, 1.)); }
"""

MIXED_TUPLE = HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn f(x: &(f64, char)) -> f64 { x.0 + (x.1 as u32) as f64 }
fn main() { black_box(df(&black_box((1., 'a')), &mut (0., 'b'), 1.)); }
"""

MUTABLE_LOOP = HEADER + """
#[autodiff_forward(df, Dual, Const, Const, Dual)]
fn f(x: &mut f32, y: &[f32; 1], mut n: usize) -> f32 {
    while n > 0 { *x += y[0]; n -= 1; }
    *x
}
fn main() {
    let (mut x, mut dx) = (black_box(2.), 1.);
    black_box(df(&mut x, &mut dx, &[1.], black_box(3)));
}
"""

MULTIPLE_REVERSE_MUTATIONS = HEADER + """
#[autodiff_reverse(df, Duplicated, Duplicated, Active)]
fn f(x: &mut f32, y: &mut f32) -> f32 { *x += *y; *y = 0.; *x }
fn main() {
    let (mut x, mut dx) = (black_box(2.), 1.);
    black_box(df(&mut x, &mut dx, &mut 3., &mut 1., 1.));
}
"""

INACTIVE_RECORD_SLICE = HEADER + """
#[autodiff_reverse(df, Const)]
fn f(x: &mut [(f32, f32)]) { x[0].0 = 1.; }
fn main() { let mut x = [(2., 3.)]; df(&mut x); black_box(x); }
"""

def external_autodiff(symbols, dynamic):
    # A defined function such as fma.llvm.123 is a local compiler clone.
    # Match actual intrinsic entry points, runtime imports and dependencies.
    for line in symbols.splitlines():
        fields = line.split()
        if len(fields) < 8 or not fields[0].endswith(":") or not fields[0][:-1].isdigit():
            continue
        name = fields[7].partition("@")[0].lower()
        if name.lstrip("_").startswith(("enzyme", "llvm.")):
            return True
        if fields[6] == "UND" and ("enzyme" in name or "llvm" in name):
            return True
    return any("(NEEDED)" in line and re.search(r"lib(?:LLVM|Enzyme)", line, re.I)
               for line in dynamic.splitlines())


def check_symbol_filter():
    local = " 12: 0000000000001000 64 FUNC LOCAL DEFAULT 15 "
    imported = " 13: 0000000000000000 0 FUNC GLOBAL DEFAULT UND "
    if external_autodiff(local + "fma.llvm.123", "(NEEDED) Shared library: [libm.so.6]"):
        raise SystemExit("False positive for a defined math function")
    for symbols, dynamic in (
        (local + "__enzyme_autodiff", ""),
        (local + "llvm.fma.f64", ""),
        (imported + "LLVMCreateModule@LLVM_20", ""),
        (imported + "__enzyme_fwddiff", ""),
        ("", "(NEEDED) Shared library: [libLLVM.so.20]"),
        ("", "(NEEDED) Shared library: [libEnzyme.so]"),
    ):
        if not external_autodiff(symbols, dynamic):
            raise SystemExit("Missing external autodiff implementation")


check_symbol_filter()
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("compiler", type=Path)
parser.add_argument("backend", type=Path)
parser.add_argument("type_trees", type=Path, nargs="?", help="pinned tests/run-make/autodiff/type-trees directory")
parser.add_argument("--full-type-tree-matrix", action="store_true",
                    help="exercise all 37 type-tree fixtures at opt levels 0, 1, 2, 3, s and z")
parser.add_argument("--cross-positive", choices=("aarch64", "riscv64"),
                    help="run only the GNU target derivative, runtime and ELF checks at O0 and O3")
options = parser.parse_args()
if options.cross_positive and options.type_trees is not None:
    parser.error("--cross-positive runs the primary fixture without type-tree sources")
if options.full_type_tree_matrix and options.type_trees is None:
    parser.error("--full-type-tree-matrix requires the type_trees directory")
compiler = options.compiler.resolve(strict=True)
backend = options.backend.resolve(strict=True)
upstream = options.type_trees.resolve(strict=True) if options.type_trees is not None else None
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-name=ad_probe"]
enable = "-Zautodiff=Enable"
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
# Ohm implements generic fmuladd through a trait shim. Exercise the actual
# intrinsic at both optimization levels, even when the shim isn't inlined.
version = subprocess.check_output([compiler, "-vV"], env=env, text=True)
if "commit-hash: 0b38077174b1df40ae83c6f02897361f5af1d321" in version.splitlines():
    POSITIVE = POSITIVE.replace("core::intrinsics::fmuladd(", "core::intrinsics::fmuladdf64(")
runner, linker = [], "gcc"
if arch := options.cross_positive:
    target = "aarch64-unknown-linux-gnu" if arch == "aarch64" else "riscv64gc-unknown-linux-gnu"
    cmd += ["--target=" + target, "-Zunstable-options"]
    if f"host: {target}" not in version:
        linker = f"{arch}-linux-gnu-gcc"
        guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}", "-L", guest_lib]
with tempfile.TemporaryDirectory() as directory:
    for opt in ("0", "3"):
        # Neither output may be inherited from an earlier optimization level.
        exe = Path(directory) / f"probe-{opt}"
        obj = Path(directory) / f"primal-{opt}.o"
        built = subprocess.run([*cmd, enable, "-Copt-level=" + opt, "-Clinker=" + linker,
                       "-Coverflow-checks=" + ("yes" if opt == "0" else "no"),
                        "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1",
                        f"--emit=obj={obj.name},link={exe.name}", "-"],
                       cwd=directory, env=env, text=True, input=POSITIVE, capture_output=True)
        if built.returncode:
            print("Derivative probe", built.returncode,
                  sorted(set(re.findall(r"error\[(E[0-9]{4})\]", built.stderr))),
                  [t for t in ("unsupported Rustle autodiff", "error: linking", "internal compiler error",
                               "panicked at", "requires", "invalid", "expected", "LLVM", "unresolved")
                   if t in built.stderr])
            for line in built.stderr.splitlines():
                if line.startswith("error: unsupported Rustle autodiff:"):
                    print(line)
            raise SystemExit(f"Autodiff compilation failed at level {opt}")
        executed = subprocess.run([*runner, exe], cwd=directory, env=env, capture_output=True)
        if executed.returncode:
            raise SystemExit(f"Unexpected autodiff output at level {opt}")
        if b"autodiff: page residency unavailable" in executed.stderr:
            print(f"Skipped page residency check at level {opt}, arithmetic assertions passed")
        for case in ("mask-bounds", "weight-bounds", "record-shadow", "record-direction", "record-primal", "const-slice", "vector-shadow", "slice-sum", "slice-primal", "slice-shadow", "slice-direction", "store-input", "store-output"):
            run = subprocess.run([*runner, exe, case], cwd=directory, env=env, timeout=15, capture_output=True)
            if not run.returncode or b"index out of bounds: the len is 1 but the index is 1" not in run.stderr:
                raise SystemExit(f"Missing {case} bounds panic at level {opt}")
        for case, expected in (
            ("array-column", b"index out of bounds: the len is 2 but the index is 2"),
            ("udiv-zero", b"attempt to divide by zero"),
            ("div-zero", b"attempt to divide by zero"),
            ("rem-zero", b"attempt to calculate the remainder with a divisor of zero"),
            ("div-overflow", b"attempt to divide with overflow"),
            ("rem-overflow", b"attempt to calculate the remainder with overflow"),
            ("loop-rem-zero", b"attempt to calculate the remainder with a divisor of zero"),
        ):
            run = subprocess.run([*runner, exe, case], cwd=directory, env=env, timeout=15, capture_output=True)
            if not run.returncode or expected not in run.stderr:
                raise SystemExit(f"Missing {case} panic at level {opt}")
        for case in ("clamp-order", "clamp-nan"):
            run = subprocess.run([*runner, exe, case], cwd=directory, env=env, timeout=15, capture_output=True)
            if not run.returncode or b"min > max, or either was NaN" not in run.stderr:
                raise SystemExit(f"Missing {case} panic at level {opt}")
        for case in ("bounds", "const-array"):
            bounds = subprocess.run([*runner, exe, case], cwd=directory, env=env, timeout=15, capture_output=True)
            if not bounds.returncode or b"index out of bounds: the len is 3 but the index is 3" not in bounds.stderr:
                raise SystemExit(f"Missing {case} dynamic array bounds panic at level {opt}")
        for case in ("integer-overflow", "wide-overflow"):
            integer = subprocess.run([*runner, exe, case], cwd=directory, env=env,
                                     timeout=15, capture_output=True)
            if opt == "0":
                if not integer.returncode or b"attempt to multiply with overflow" not in integer.stderr:
                    raise SystemExit(f"Missing checked multiplication for {case}")
            elif integer.returncode:
                raise SystemExit(f"Unexpected wrapping result for {case}")
        update = subprocess.run([*runner, exe, "overflow"], cwd=directory, env=env, timeout=15,
                                capture_output=True)
        if opt == "0":
            if not update.returncode or b"attempt to add with overflow" not in update.stderr:
                raise SystemExit("Missing checked counter panic")
        elif update.returncode:
            raise SystemExit("Unexpected wrapping counter result")
        # Check the emitted Rust object separately from the host sysroot.
        # No compiler clone suffix or LLVM payload belongs in this unit.
        if not obj.is_file():
            raise SystemExit(f"Missing derivative object at level {opt}")
        header = subprocess.check_output(["readelf", "-Wh", obj], text=True,
                                         env=dict(env, LC_ALL="C"))
        if not re.search(r"^\s*Type:\s+REL\b", header, re.MULTILINE):
            raise SystemExit(f"Expected a relocatable derivative object at level {opt}")
        if options.cross_positive:
            machine = "AArch64" if arch == "aarch64" else "RISC-V"
            if not re.search(rf"^\s*Machine:\s+{machine}\b", header, re.MULTILINE):
                raise SystemExit(f"Expected a {machine} derivative object at level {opt}")
        names = subprocess.check_output(["readelf", "-Ws", obj], text=True).lower()
        if not any(len(row) >= 8 and row[3] == "func" and row[6].isdigit()
                   for row in map(str.split, names.splitlines())):
            raise SystemExit(f"No defined function in derivative object at level {opt}")
        sections = subprocess.check_output(["readelf", "-WS", obj], text=True).lower()
        if "enzyme" in names or "llvm." in names or ".llvmbc" in sections or ".llvm.lto" in sections:
            raise SystemExit("Unexpected LLVM or Enzyme artifact in generated derivative object")
        symbols = subprocess.check_output(["readelf", "-Ws", exe], text=True)
        print("Defined compiler clone suffixes in linked executable:",
              len(re.findall(r"\.llvm\.[0-9]+\b", symbols)))
        dynamic = subprocess.check_output(["readelf", "-Wd", exe], text=True)
        if external_autodiff(symbols, dynamic):
            raise SystemExit("Unexpected external autodiff implementation")

    if options.cross_positive:
        print(f"{target} derivative fixture, runtime and ELF checks passed at levels 0 and 3")
        raise SystemExit(0)

    # Explicit overflow settings must override debug-assertions. Check both
    # optimized and unoptimized MIR with overflow detection on and off.
    for opt in ("0", "3"):
        for debug in ("yes", "no"):
            for overflow in ("yes", "no"):
                exe = Path(directory) / f"arithmetic-{opt}-{debug}-{overflow}"
                flags = [f"-Copt-level={opt}", f"-Cdebug-assertions={debug}", f"-Coverflow-checks={overflow}"]
                if overflow == "yes":
                    flags.append("-Cpanic=unwind")
                built = subprocess.run([*cmd, enable, *flags, "-Clinker=gcc", "-Clinker-features=-lld",
                                        "-Clink-arg=-fuse-ld=bfd", "-o", exe.name, "-"],
                                       cwd=directory, env=env, text=True, input=INTEGER_OPS, capture_output=True)
                if built.returncode:
                    raise SystemExit(f"Autodiff integer compilation failed for {flags}")
                if overflow == "yes":
                    run = subprocess.run([exe, "unwind"], cwd=directory, env=env, timeout=15, capture_output=True)
                    if run.returncode:
                        raise SystemExit(f"Autodiff write visibility during unwind failed for {flags}")
                for case, verb in (("normal", None), ("add", "add"), ("sub", "subtract"),
                                   ("mul", "multiply"), ("loop", "multiply"),
                                   ("after", "add"), ("rollover", "add"),
                                   ("neg", "negate"), ("loop-neg", "negate"),
                                   ("shl", "shift left"), ("shr", "shift right"), ("loop-shr", "shift right")):
                    run = subprocess.run([exe, case], cwd=directory, env=env, timeout=15, capture_output=True)
                    if overflow == "yes" and verb:
                        if not run.returncode or f"attempt to {verb} with overflow".encode() not in run.stderr:
                            raise SystemExit(f"Expected {case} overflow for {flags}")
                    elif run.returncode:
                        raise SystemExit(f"Unexpected {case} arithmetic result for {flags}")

    # Run unchanged Rust sources. The upstream LLVM FileCheck patterns
    # exercise a different implementation of automatic differentiation.
    if upstream is not None:
        differentiated = (
            "iter/window.rs",
            "memcpy-typetree/memcpy.rs",
            "slice-typetree/test.rs",
            "array-typetree/test.rs",
            "tuple-typetree/test.rs",
            "struct-typetree/test.rs",
            "mixed-struct-typetree/test.rs",
            "recursion-typetree/test.rs",
            "nott-flag/test.rs",
            "scalar-types/i32-typetree/test.rs",
            "scalar-types/f16-typetree/test.rs",
            "scalar-types/f128-typetree/test.rs",
            "scalar-types/f32-typetree/test.rs",
            "scalar-types/f64-typetree/test.rs",
            "type-analysis/const_pointer/const_pointer.rs",
            "type-analysis/mut_pointer/mut_pointer.rs",
            "type-analysis/box/box.rs",
            "type-analysis/array3d/array3d.rs",
            "type-analysis/f32/f32.rs",
            "type-analysis/f64/f64.rs",
            "type-analysis/struct/struct.rs",
            "type-analysis/array/array.rs",
            "type-analysis/ref/ref.rs",
            "type-analysis/mut_ref/mut_ref.rs",
        )
        # These programs declare derivatives, but main calls only the
        # primal. Keep those results separate from actual derivative runs.
        integer_types = ("i8", "i16", "i32", "i128", "isize", "u8", "u16", "u32", "u128", "usize")
        primal_only = tuple(
            f"type-analysis/{name}/{name}.rs"
            for name in (*integer_types, "union", "vec")
        )
        # The upstream DST source is a library without main.
        library = "slice-dst-typetree/test.rs"
        full = options.full_type_tree_matrix
        cases = differentiated + (primal_only if full else ()) + (library,)
        if full and (len(cases) != 37 or len(set(cases)) != 37):
            raise SystemExit("Expected 37 distinct pinned type-tree fixtures")
        ordinary = ["-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]
        completed = 0
        for opt in ("0", "1", "2", "3", "s", "z"):
            for case in cases:
                # Even the default suite checks the folded range constructor.
                if not full and opt not in ("0", "3") and not case.endswith("/array3d.rs"):
                    continue
                artifact = Path(directory) / ("type_tree.o" if case == library else "type_tree")
                artifact.unlink(missing_ok=True)
                flags = ["--emit=obj"] if case == library else ordinary
                modes = {
                    "nott-flag/test.rs": [enable + ",NoTT"],
                    "memcpy-typetree/memcpy.rs": [enable, "-Zautodiff=NoPostopt"],
                    library: [enable + ",NoPostopt"],
                }.get(case, [enable])
                built = subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--edition=2021",
                                        "--crate-name=type_tree", *modes,
                                        "-Copt-level=" + opt,
                                        *flags, "-o", artifact.name, "-"], cwd=directory,
                                       input=(upstream / case).read_bytes(), env=env, capture_output=True, timeout=60)
                if built.returncode or not artifact.is_file() or not artifact.stat().st_size:
                    raise SystemExit(f"Autodiff type-tree compilation failure in {case} at level {opt}")
                if case != library:
                    run = subprocess.run([artifact], cwd=directory, env=env, capture_output=True, timeout=15)
                    if run.returncode:
                        raise SystemExit(f"Autodiff type-tree execution failure in {case} at level {opt}")
                completed += 1
            if full:
                print(f"Type trees at opt={opt}: {len(differentiated)} derivative runs, "
                      f"{len(primal_only)} primal-only runs, 1 library object", flush=True)
        if full:
            print(f"Completed {completed} type-tree checks", flush=True)

        # Keep the unchanged matrix above intact. The integer, union and
        # Vec mains never call their derivatives and memcpy checks
        # only the primal. Add independent tests to the original sources.
        integer_test = """
#[test]
fn integer_pullback() {
    let mut dx = 11;
    assert_eq!(d_square(&7, &mut dx, 13), 49);
    assert_eq!(dx, 11);
}
"""

        # Some upstream mains call the derivative but discard the
        # result. Check their pullbacks with nonzero initial shadows
        # and non-unit seeds, keeping the original matrix untouched.
        scalar_square = """
#[test]
fn scalar_pullback() {
    let mut dx = 3.;
    assert!(d_test(&-2., &mut dx, -2.) == 4.);
    assert!(dx == 11.);
}
"""
        extras = (
            *((f"scalar-types/{t}-typetree/test.rs", scalar_square)
              for t in ("f16", "f32", "f64", "f128")),
            ("scalar-types/i32-typetree/test.rs", integer_test.replace("d_square", "d_test")),
            ("nott-flag/test.rs", scalar_square.replace("d_test", "d_square")),
            ("array-typetree/test.rs", """
#[test]
fn array_pullback() {
    let mut dx = [1.; 5];
    assert_eq!(d_test(&[1., 2., 3., 4., 5.], &mut dx, -2.), 15.);
    assert_eq!(dx, [-1.; 5]);
}
"""),
            ("slice-typetree/test.rs", """
#[test]
fn slice_pullback() {
    let mut dx = [1., 2., 3., 4.];
    assert_eq!(d_test(&[1., -2., 3.], &mut dx, 3.), 2.);
    assert_eq!(dx, [4., 5., 6., 4.]);
    assert_eq!(d_test(&[], &mut [], -1.), 0.);
}
"""),
            ("mixed-struct-typetree/test.rs", """
#[test]
fn sparse_pullback() {
    let mut x = Container { header: 17, data: [f32::NAN; 1000] };
    x.data[0] = -1.;
    x.data[999] = 4.;
    let mut dx = Container { header: 42, data: [1.; 1000] };
    assert_eq!(d_test(&x, &mut dx, -3.), 3.);
    assert_eq!(dx.header, 42);
    assert_eq!((dx.data[0], dx.data[999]), (-2., -2.));
    assert!(dx.data[1..999].iter().all(|&v| v == 1.));
}
"""),
            ("tuple-typetree/test.rs", """
#[test]
fn tuple_pullback() {
    let mut dx = (1., 2., 3.);
    assert_eq!(d_test(&(1., 2., 3.), &mut dx, -2.), 14.);
    assert_eq!(dx, (-1., -2., -3.));
}
"""),
            ("struct-typetree/test.rs", """
#[test]
fn point_pullback() {
    let x = Point { x: 1., y: 2., z: 3. };
    let mut dx = Point { x: 1., y: 2., z: 3. };
    assert_eq!(d_test(&x, &mut dx, -2.), 14.);
    assert_eq!((dx.x, dx.y, dx.z), (-1., -2., -3.));
}
"""),
            ("recursion-typetree/test.rs", """
#[test]
fn recursive_pullback() {
    let node = Node { value: 2., next: None };
    let mut dn = Node { value: 5., next: Some(Box::new(Node { value: 9., next: None })) };
    assert_eq!(d_test_node(&node, &mut dn, -2.), 4.);
    assert_eq!((dn.value, dn.next.unwrap().value), (1., 9.));
    let a = GraphNodeA { value: 3., connections: vec![] };
    let mut da = GraphNodeA { value: 5., connections: vec![] };
    assert_eq!(d_test_graph(&a, &mut da, -2.), 9.);
    assert_eq!(da.value, -1.);
    let deep = Level1 { val: 4., next: None };
    let mut dd = Level1 { val: 5., next: None };
    assert_eq!(d_test_deep(&deep, &mut dd, -2.), 16.);
    assert_eq!(dd.val, -3.);
}
"""),
            (library, """
#[test]
fn dst_pullback() {
    let x = Header { tag: 3., data: [1., -4.] };
    let mut dx = Header { tag: 1., data: [3., -2., 5.] };
    assert_eq!(d_header_sum(&x, &mut dx, -2.), 0.);
    assert_eq!((dx.tag, dx.data), (-1., [1., -4., 5.]));
    assert_eq!(d_zst_slice_len(&[(); 7], &mut [(); 7], 2.), 7.);
}
"""),
        ) if full else ()
        integers = integer_types if full else ("i128", "u128")
        for case, oracle in (
            *extras,
            *((f"type-analysis/{t}/{t}.rs", integer_test) for t in integers),
            ("type-analysis/union/union.rs", """
#[test]
fn union_pullback() {
    let x = MyUnion { f: 7. };
    let mut dx = MyUnion { f: 3. };
    assert_eq!(d_square(&x, &mut dx, -2.), 49.);
    assert_eq!(unsafe { dx.f }, -25.);
}
"""),
            ("type-analysis/vec/vec.rs", """
#[test]
fn vector_pullback() {
    let mut v = vec![1., -2., 4.];
    v.reserve(64);
    let mut dv = vec![1., 3., -4., 8.];
    assert_eq!(d_square(&v, &mut dv, 2.), 3.);
    assert_eq!(dv, [3., 5., -2., 8.]);
}
"""),
            ("memcpy-typetree/memcpy.rs", """
#[test]
fn memcpy_pullback() {
    let mut input = [7.; 128];
    input[..4].copy_from_slice(&[1., -2., 3., -4.]);
    let mut gradient = [1.; 128];
    assert_eq!(d_test_memcpy(&input, &mut gradient, -2.), 30.);
    let mut expected = [1.; 128];
    expected[..4].copy_from_slice(&[-3., 9., -11., 17.]);
    assert_eq!(gradient, expected);
}
"""),
        ):
            for opt in ("0", "3"):
                exe = Path(directory) / "pullback"
                exe.unlink(missing_ok=True)
                source = (upstream / case).read_bytes() + oracle.encode()
                mode = {"nott-flag/test.rs": enable + ",NoTT", library: enable + ",NoPostopt"}.get(case, enable)
                result = subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--edition=2021",
                                         "--crate-name=type_tree", "--test", mode, "-Copt-level=" + opt,
                                         *ordinary, "-o", exe.name, "-"], input=source, cwd=directory,
                                        env=env, capture_output=True, timeout=60)
                if result.returncode or subprocess.run([exe], cwd=directory, env=env,
                                                       capture_output=True, timeout=15).returncode:
                    raise SystemExit(f"Unexpected pullback in {case} at level {opt}")

        # Compile the upstream rlib sources without linker-plugin LTO.
        # At O3 rustc inlines the derivative wrapper into the downstream
        # binary, exposing a non-local primal and a non-inlined helper.
        rlib = upstream.parent / "rlib"
        for opt in ("0", "3"):
            out = Path(directory) / f"rlib-{opt}"
            out.mkdir()
            for source, name, args in (
                ("dep.rs", "simple_dep", ["--crate-type=lib", "-Zalways-encode-mir"]),
                ("lib.rs", "foo", ["--crate-type=lib", "-Zalways-encode-mir",
                                    "--extern=simple_dep=libsimple_dep.rlib"]),
                ("main.rs", "app", ["--extern=foo=libfoo.rlib", "--extern=simple_dep=libsimple_dep.rlib",
                                     "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]),
            ):
                built = subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
                                        "--crate-name=" + name, enable, "-Copt-level=" + opt,
                                        "-Ldependency=.", *args, "-"], cwd=out, input=(rlib / source).read_bytes(),
                                       env=env, capture_output=True, timeout=60)
                if built.returncode:
                    raise SystemExit(f"Autodiff rlib failure in {source} at level {opt}")
            run = subprocess.run([out / "app"], cwd=out, env=env, capture_output=True, timeout=15)
            if run.returncode or run.stdout.splitlines() != [
                b"output1: 4.488727439718245", b"output2: 3.3108023673168265"
            ]:
                raise SystemExit(f"Incorrect cross-crate autodiff result at level {opt}")

    for opt in ("0", "3"):
        for name, source in (("extra pullback write", MODIFIED_PULLBACK), ("pointer signature", MISMATCHED_POINTER), ("pointer parameter", POINTER_ARG), ("pointer reassignment", REASSIGNED), ("output read", READ_OUTPUT), ("packed value", PACKED_VALUE), ("float bits", FLOAT_BITS), ("opaque map", OPAQUE_MAP), ("quad remainder", QUAD_REMAINDER), ("header product", HEADER_PRODUCT), ("box write", BOX_WRITE), ("raw write", RAW_WRITE), ("array namesake", ARRAY_NAMESAKE), ("array control", ARRAY_CONTROL), ("vector subslice", VECTOR_SUBSLICE), ("adapted product", ADAPTED_PRODUCT), ("custom fold", CUSTOM_FOLD), ("partial copy", PARTIAL_COPY),
                             ("custom sin_cos", CUSTOM_SIN_COS),
                             ("foreign cbrt", FOREIGN_CBRT),
                             ("foreign tanh", FOREIGN_TANH),
                             ("custom From", CUSTOM_FROM),
                             ("nested foreign call", MIXED_NESTED_FOREIGN),
                             ("nested atomic write", MIXED_NESTED_WRITE),
                             ("nested dynamic dispatch", MIXED_NESTED_MISMATCH),
                             ("nested recursion", MIXED_NESTED_RECURSION),
                             ("mixed foreign sqrt", MIXED_FOREIGN_SQRT),
                             ("mixed mutable reference", MIXED_MUTABLE),
                             ("mixed loop", MIXED_CYCLIC),
                             ("mixed loop helper", MIXED_LOOP_HELPER),
                             ("mutable Const array", CONST_ARRAY_WRITE), ("mutable Const slice", CONST_SLICE_WRITE),
                             ("marker destructor", DROPPED_MARKER), ("short union field", PARTIAL_UNION), ("pointer union", POINTER_UNION),
                             ("packed union", PACKED_UNION), ("custom vector view", CUSTOM_VEC_VIEW), ("mutating copy", MUTATING_COPY)):
            result = subprocess.run([*cmd, enable, "-Copt-level=" + opt, "--emit=obj", "-"],
                                    env=env, cwd=directory, text=True, input=source, capture_output=True)
            if (not result.returncode or "unsupported Rustle autodiff" not in result.stderr
                    or "internal compiler error" in result.stderr):
                raise SystemExit(f"Unexpected {name} lowering at level {opt}")

    # NoTT suppresses Enzyme type trees. NoPostopt disables the extra
    # LLVM pass pipeline. Neither is needed for the direct MIR derivative.
    example = HEADER + """
#[autodiff_reverse(df, Duplicated, Active)]
fn f(x: &f64) -> f64 { x * x }
fn main() {
    let mut g = 1.;
    assert_eq!(df(&3., &mut g, 2.), 9.);
    assert_eq!(g, 13.);
}
"""
    for opt, settings in (
        ("0", ["Enable,NoTT"]),
        ("3", ["NoTT,Enable"]),
        ("0", ["Enable", "NoPostopt"]),
        ("3", ["NoPostopt,NoTT,Enable"]),
    ):
        exe = Path(directory) / f"modifiers-{opt}"
        exe.unlink(missing_ok=True)
        flags = ["-Zautodiff=" + value for value in settings]
        result = subprocess.run([*cmd, *flags, "-Copt-level=" + opt,
                                 "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                                 "-o", exe.name, "-"], cwd=directory, env=env,
                                text=True, input=example, capture_output=True, timeout=60)
        if result.returncode or subprocess.run([exe], cwd=directory, env=env,
                                               capture_output=True, timeout=15).returncode:
            raise SystemExit(f"Unexpected derivative for {settings}")

    failures = 0
    for source, flags, diagnostic in (
        (LOOP, [enable], "cyclic control flow in a non-inlined callee"),
        (CALLEE_BRANCH, [enable], "branches in non-inlined callees of a loop"),
        (RECURSIVE, [enable], "recursive calls"),
        (WIDE, [enable], "expected forward width 1 through 16 or reverse width 1"),
        (MIXED, [enable], "expected matching scalar f32 or f64 inputs and result"),
        (AMBIGUOUS, [enable], "expected a known primal function"),
        (DYNAMIC, [enable], "expected a known primal function"),
        (MULTIPLE_OUTPUTS, [enable], "expected one mutable output reference"),
        (MULTIPLE_FORWARD_MUTATIONS, [enable], "expected an unprojected local"),
        (DYNAMIC_FIELD, [enable], "unsupported primal operand"),
        (NESTED_PACKED, [enable], "unsupported primal operand"),
        (PACKED_FIELD, [enable], "expected matching scalar f32 or f64 inputs and result"),
        (MIXED_FIELDS, [enable], "expected a scalar float local"),
        (MIXED_TUPLE, [enable], "expected matching scalar f32 or f64 inputs and result"),
        (MUTABLE_LOOP, [enable], "expected a single fixed array for a reference loop"),
        (MULTIPLE_REVERSE_MUTATIONS, [enable], "expected an unprojected local"),
        (INACTIVE_RECORD_SLICE, [enable], "expected supported Const arguments and a scalar or unit result"),
        (POSITIVE, [], "does not support the autodiff intrinsic"),
        ("fn main() {}", [enable, enable], "-Zautodiff is not supported"),
        ("fn main() {}", ["-Zautodiff=NoTT"], "-Zautodiff is not supported"),
        ("fn main() {}", [enable + ",NoTT,NoTT"], "-Zautodiff is not supported"),
        ("fn main() {}", ["-Zautodiff=NoPostopt"], "-Zautodiff is not supported"),
        ("fn main() {}", [enable + ",NoPostopt", "-Zautodiff=NoPostopt"], "-Zautodiff is not supported"),
        ("fn main() {}", [enable + ",PrintSteps"], "-Zautodiff is not supported"),
        ("fn main() {}", ["-Zautodiff-post-passes=sroa"], "-Zautodiff-post-passes is not supported"),
    ):
        result = subprocess.run([*cmd, *flags, "-Zmir-opt-level=0", "--emit=obj", "-"],
                                env=env, cwd=directory, text=True, input=source, capture_output=True)
        if (not result.returncode or diagnostic not in result.stderr
                or "internal compiler error" in result.stderr):
            print(f"Expected {diagnostic!r} for {flags}", result.returncode,
                  sorted(set(re.findall(r"error\[(E[0-9]{4})\]", result.stderr))))
            failures += 1
    if failures:
        raise SystemExit(f"{failures} unexpected autodiff diagnostics")

// Compare FEAT_FAMINMAX and FEAT_FP8 scaling on every supported NEON shape.
#![feature(
    aarch64_unstable_target_feature,
    faminmax,
    stdarch_neon_fp8,
    stdarch_aarch64_feature_detection
)]
use std::arch::aarch64::*;
use std::hint::black_box;
use std::mem::transmute;

#[target_feature(enable = "neon,fp16,faminmax,fp8")]
unsafe fn compare() {
    macro_rules! probe {
        ($u:ty, $i:ty, $lanes:literal, $min:ident, $max:ident, $scale:ident, $inf:expr, $quiet:expr) => {{
            let inf: $u = $inf;
            let sign = 1 << (<$u>::BITS - 1);
            // Signed zeros, subnormals, normals, infinities and both NaN classes.
            let values = black_box([
                0,
                sign,
                1,
                sign | 1,
                inf - 1,
                sign | (inf - 1),
                inf,
                sign | inf,
                inf | 1,
                inf | $quiet | 2,
                sign | inf | $quiet | 3,
            ]);
            let powers = black_box([
                <$i>::MIN,
                -2048,
                -149,
                -24,
                -1,
                0,
                1,
                24,
                127,
                1024,
                <$i>::MAX,
            ]);
            for k in 0..values.len() {
                for x in values {
                    let a: [$u; $lanes] = [x; $lanes];
                    let b: [$u; $lanes] = std::array::from_fn(|i| values[(k + i) % values.len()]);
                    let n: [$i; $lanes] = std::array::from_fn(|i| powers[(k + i) % powers.len()]);
                    unsafe {
                        let av = transmute(a);
                        let bv = transmute(b);
                        let lo: [$u; $lanes] = transmute($min(av, bv));
                        let hi: [$u; $lanes] = transmute($max(av, bv));
                        let scaled: [$u; $lanes] = transmute($scale(av, transmute(n)));
                        println!("{lo:x?} {hi:x?} {scaled:x?}");
                    }
                }
            }
        }};
    }
    probe!(u16, i16, 4, vamin_f16, vamax_f16, vscale_f16, 0x7c00, 0x200);
    probe!(
        u16,
        i16,
        8,
        vaminq_f16,
        vamaxq_f16,
        vscaleq_f16,
        0x7c00,
        0x200
    );
    probe!(
        u32, i32, 2, vamin_f32, vamax_f32, vscale_f32, 0x7f800000, 0x400000
    );
    probe!(
        u32,
        i32,
        4,
        vaminq_f32,
        vamaxq_f32,
        vscaleq_f32,
        0x7f800000,
        0x400000
    );
    probe!(
        u64,
        i64,
        2,
        vaminq_f64,
        vamaxq_f64,
        vscaleq_f64,
        0x7ff0000000000000,
        0x8000000000000
    );
}

fn main() {
    assert!(std::arch::is_aarch64_feature_detected!("fp16"));
    assert!(std::arch::is_aarch64_feature_detected!("faminmax"));
    assert!(std::arch::is_aarch64_feature_detected!("fp8"));
    unsafe { compare() }
}

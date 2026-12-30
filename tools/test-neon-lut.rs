#![feature(
    stdarch_neon_feat_lut,
    aarch64_unstable_target_feature,
    stdarch_aarch64_feature_detection
)]
use std::arch::aarch64::*;
use std::hint::black_box;
use std::io::Write;
use std::mem::transmute;

#[target_feature(enable = "neon,lut")]
unsafe fn lookup() {
    let mut output = Vec::new();
    for n in 0u8..=255 {
        let table: [u8; 32] = black_box(std::array::from_fn(|i| (i as u8).wrapping_add(n)));
        let index: [u8; 16] = black_box(std::array::from_fn(|i| {
            (i as u8).wrapping_mul(73).wrapping_add(n)
        }));
        let small: [u8; 8] = table[..8].try_into().unwrap();
        let medium: [u8; 16] = table[..16].try_into().unwrap();
        let low: [u8; 8] = index[..8].try_into().unwrap();
        macro_rules! probe {
            ($name:ident,$a:ident,$b:ident,$($lane:literal),+) => {$(
                let bytes:[u8;16]=unsafe { transmute($name::<$lane>(transmute($a),transmute($b))) };
                output.extend_from_slice(&bytes);
            )+};
        }
        probe!(vluti2_lane_s8, small, low, 0, 1);
        probe!(vluti2q_lane_s8, medium, low, 0, 1);
        probe!(vluti2_lane_s16, small, low, 0, 1, 2, 3);
        probe!(vluti2q_lane_s16, medium, low, 0, 1, 2, 3);
        probe!(vluti2_laneq_s8, small, index, 0, 1, 2, 3);
        probe!(vluti2q_laneq_s8, medium, index, 0, 1, 2, 3);
        probe!(vluti2_laneq_s16, small, index, 0, 1, 2, 3, 4, 5, 6, 7);
        probe!(vluti2q_laneq_s16, medium, index, 0, 1, 2, 3, 4, 5, 6, 7);
        probe!(vluti4q_lane_s8, medium, low, 0);
        probe!(vluti4q_laneq_s8, medium, index, 0, 1);
        probe!(vluti4q_lane_s16_x2, table, low, 0, 1);
        probe!(vluti4q_laneq_s16_x2, table, index, 0, 1, 2, 3);
    }
    std::io::stdout().write_all(&output).unwrap();
}
fn main() {
    assert!(std::arch::is_aarch64_feature_detected!("lut"));
    unsafe { lookup() }
}

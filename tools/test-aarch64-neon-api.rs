use core::arch::aarch64::*;
use std::hint::black_box;

macro_rules! verify {
    ($ty:ty, $n:literal, $lanes:literal, $last:literal, $load:ident, $store:ident,
     $seq_load:ident, $seq_store:ident, $dup:ident, $insert:ident, $extract:ident) => {{
        let source: [$ty; 64] = std::array::from_fn(|i| (17 * i + 3) as $ty);
        for skew in 0..16 {
            let mut out = [0 as $ty; 64];
            let mut expected = out;
            // All pointers have their scalar element alignment. The offsets
            // vary alignment with respect to the full vector and its bundle.
            let input = black_box(source.as_ptr().add(skew));
            let output = black_box(out.as_mut_ptr().add(skew));
            let interleaved = $load(input);
            $seq_store(output, interleaved);
            for group in 0..$n {
                for lane in 0..$lanes {
                    expected[skew + group * $lanes + lane] = source[skew + lane * $n + group];
                }
            }
            assert_eq!(out, expected);
            let sequential = $seq_load(input);
            $store(output, sequential);
            for group in 0..$n {
                for lane in 0..$lanes {
                    expected[skew + lane * $n + group] = source[skew + group * $lanes + lane];
                }
            }
            assert_eq!(out, expected);
            let replicated = $dup(input);
            $seq_store(output, replicated);
            for group in 0..$n {
                for lane in 0..$lanes {
                    expected[skew + group * $lanes + lane] = source[skew + group];
                }
            }
            assert_eq!(out, expected);
            let changed = $insert::<$last>(input.add(24), replicated);
            $seq_store(output, changed);
            for group in 0..$n {
                expected[skew + group * $lanes + $last] = source[skew + 24 + group];
            }
            assert_eq!(out, expected);
            $extract::<$last>(output, changed);
            for group in 0..$n {
                expected[skew + group] = source[skew + 24 + group];
            }
            assert_eq!(out, expected);
        }
    }};
}

fn main() {
    unsafe {
        verify!(u16, 2, 8, 7, vld2q_u16, vst2q_u16, vld1q_u16_x2, vst1q_u16_x2,
                vld2q_dup_u16, vld2q_lane_u16, vst2q_lane_u16);
        verify!(u32, 3, 4, 3, vld3q_u32, vst3q_u32, vld1q_u32_x3, vst1q_u32_x3,
                vld3q_dup_u32, vld3q_lane_u32, vst3q_lane_u32);
        verify!(u64, 4, 2, 1, vld4q_u64, vst4q_u64, vld1q_u64_x4, vst1q_u64_x4,
                vld4q_dup_u64, vld4q_lane_u64, vst4q_lane_u64);
        let input: [f32; 8] = std::array::from_fn(|i| f32::from_bits(0x7f80_0001 + i as u32));
        let mut out = [0.0; 8];
        vst1q_f32_x2(out.as_mut_ptr(), vld2q_f32(black_box(input.as_ptr())));
        for i in 0..8 {
            assert_eq!(out[i].to_bits(), input[(i % 4) * 2 + i / 4].to_bits());
        }
    }
    println!("240 integer NEON memory checks and 8 signaling NaN payloads passed");
}

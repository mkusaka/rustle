//! Exercise guarded x86 register-state, transaction, cache and vector operations.
#![feature(simd_x86_clflushopt, stdarch_x86_rtm)]
use std::arch::x86_64::*;
use std::hint::black_box;
use std::mem::transmute;

macro_rules! check_widths {
    ($narrow:path, $medium:path, $wide:path) => {{
        let a = black_box(std::array::from_fn::<_, 4, _>(|i| {
            [13u64 + i as u64, u64::MAX - i as u64]
        }));
        let b = black_box([[0x7f80_88ff_4433_2211u64, 0xfedc_ba98_7654_3210]; 4]);
        let mut expected = [[0u64; 2]; 4];
        unsafe {
            for i in 0..4 {
                expected[i] = transmute::<__m128i, [u64; 2]>($narrow(
                    transmute::<[u64; 2], __m128i>(a[i]),
                    transmute::<[u64; 2], __m128i>(b[i]),
                ));
            }
            let y = $medium(
                _mm256_loadu_si256(a.as_ptr().cast()),
                _mm256_loadu_si256(b.as_ptr().cast()),
            );
            let z = $wide(
                _mm512_loadu_si512(a.as_ptr().cast()),
                _mm512_loadu_si512(b.as_ptr().cast()),
            );
            assert_eq!(transmute::<__m256i, [[u64; 2]; 2]>(y), expected[..2]);
            assert_eq!(transmute::<__m512i, [[u64; 2]; 4]>(z), expected);
        }
    }};
}

fn main() {
    check_rtm();
    check_state();
    if __cpuid(0).eax >= 7 && __cpuid_count(7, 0).ebx & (1 << 23) != 0 {
        let byte = black_box(0xabu8);
        unsafe {
            _mm_clflushopt(&byte);
            _mm_mfence();
        }
        assert_eq!(black_box(byte), 0xab);
    }
    if !is_x86_feature_detected!("avx512f") || !is_x86_feature_detected!("avx2") {
        return;
    }
    if is_x86_feature_detected!("gfni") && is_x86_feature_detected!("avx512bw") {
        check_widths!(
            _mm_gf2p8mul_epi8,
            _mm256_gf2p8mul_epi8,
            _mm512_gf2p8mul_epi8
        );
        check_widths!(
            _mm_gf2p8affine_epi64_epi8::<197>,
            _mm256_gf2p8affine_epi64_epi8::<197>,
            _mm512_gf2p8affine_epi64_epi8::<197>
        );
        check_widths!(
            _mm_gf2p8affineinv_epi64_epi8::<83>,
            _mm256_gf2p8affineinv_epi64_epi8::<83>,
            _mm512_gf2p8affineinv_epi64_epi8::<83>
        );
    }
    if is_x86_feature_detected!("vaes") && is_x86_feature_detected!("aes") {
        check_widths!(_mm_aesenc_si128, _mm256_aesenc_epi128, _mm512_aesenc_epi128);
        check_widths!(
            _mm_aesenclast_si128,
            _mm256_aesenclast_epi128,
            _mm512_aesenclast_epi128
        );
        check_widths!(_mm_aesdec_si128, _mm256_aesdec_epi128, _mm512_aesdec_epi128);
        check_widths!(
            _mm_aesdeclast_si128,
            _mm256_aesdeclast_epi128,
            _mm512_aesdeclast_epi128
        );
    }
}

// The x87 + SSE state components occupy the legacy 512-byte region.
// XSAVE also writes its 64-byte header. No extended components are requested.
#[repr(align(64))]
struct Image([u8; 576]);

#[allow(deprecated)]
fn check_state() {
    macro_rules! round_trip {
        ($save:ident, $restore:ident $(, $mask:literal)? $(; $opt:ident)?) => {{
            let mut image = Image([0; 576]);
            let ptr = image.0.as_mut_ptr();
            let csr = _mm_getcsr();
            $save(ptr $(, $mask)?);
            $($opt(ptr, 3);)?
            // Change only the inexact sticky bit. Restore the unmodified
            // current thread image before any assertion can unwind.
            _mm_setcsr(csr ^ 32);
            $restore(ptr $(, $mask)?);
            let restored = _mm_getcsr();
            _mm_setcsr(csr);
            assert_eq!(restored, csr);
            assert_eq!(&image.0[24..28], &csr.to_le_bytes());
        }};
    }
    unsafe {
        // FXSR is required on x86-64.
        round_trip!(_fxsave, _fxrstor);
        round_trip!(_fxsave64, _fxrstor64);
        if is_x86_feature_detected!("xsave") && _xgetbv(0) & 3 == 3 {
            round_trip!(_xsave, _xrstor, 3);
            round_trip!(_xsave64, _xrstor64, 3);
            if is_x86_feature_detected!("xsaveopt") {
                round_trip!(_xsave, _xrstor, 3; _xsaveopt);
                round_trip!(_xsave64, _xrstor64, 3; _xsaveopt64);
            }
            if is_x86_feature_detected!("xsavec") {
                round_trip!(_xsavec, _xrstor, 3);
                round_trip!(_xsavec64, _xrstor64, 3);
            }
        }
    }
}

fn check_rtm() {
    if __cpuid(0).eax < 7 || __cpuid_count(7, 0).ebx & (1 << 11) == 0 {
        return;
    }
    unsafe {
        assert_eq!(_xtest(), 0);
        // Even when RTM is available the CPU may abort every attempt.
        // A committed transaction and an explicit abort have distinct
        // observable results. Check each when the hardware permits it.
        for _ in 0..32 {
            if _xbegin() == _XBEGIN_STARTED {
                let active = _xtest();
                _xend();
                assert_eq!(active, 1);
                break;
            }
        }
        for _ in 0..32 {
            let status = _xbegin();
            if status == _XBEGIN_STARTED {
                _xabort::<211>();
                _xend();
                panic!("XABORT returned inside a transaction");
            }
            if status & _XABORT_EXPLICIT != 0 {
                assert_eq!(_xabort_code(status), 211);
                break;
            }
        }
        assert_eq!(_xtest(), 0);
    }
}

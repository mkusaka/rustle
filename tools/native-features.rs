// The instruction selector's settings omit features exposed through
// cfg(target_feature), stdarch and asm. Query the execution host directly.
#[cfg(target_arch = "x86_64")]
fn rustle_native_features() -> Vec<&'static str> {
    use std::arch::x86_64::__cpuid;
    use std::is_x86_feature_detected as detected;

    let mut features = Vec::new();
    macro_rules! collect {
        ($($name:tt),+ $(,)?) => {
            $(if detected!($name) { features.push($name); })+
        };
    }

    collect!(
        "adx",
        "aes",
        "apxf",
        "bmi1",
        "bmi2",
        "cmpxchg16b",
        "ermsb",
        "fxsr",
        "gfni",
        "kl",
        "lzcnt",
        "movbe",
        "movrs",
        "pclmulqdq",
        "popcnt",
        "rdrand",
        "rdseed",
        "rtm",
        "sha",
        "sse",
        "sse2",
        "sse3",
        "sse4.1",
        "sse4.2",
        "sse4a",
        "ssse3",
        "tbm",
        "widekl",
        "xsave",
        "xsavec",
        "xsaveopt",
        "xsaves",
    );
    // std checks XCR0 for tile state. Applications still need to request
    // per-process tile data permission on Linux before using AMX.
    if detected!("amx-tile") {
        collect!(
            "amx-avx512",
            "amx-bf16",
            "amx-complex",
            "amx-fp16",
            "amx-fp8",
            "amx-int8",
            "amx-movrs",
            "amx-tile",
        );
    }
    // The pinned std detector checks some extensions (e.g. F16C, VAES)
    // from CPUID alone. Require OS support for their register state too.
    if detected!("avx") {
        collect!(
            "avx",
            "avx2",
            "avxifma",
            "avxneconvert",
            "avxvnni",
            "avxvnniint16",
            "avxvnniint8",
            "f16c",
            "fma",
            "sha512",
            "sm3",
            "sm4",
            "vaes",
            "vpclmulqdq",
            "xop",
        );
        if detected!("avx512f") {
            collect!(
                "avx10.1",
                "avx10.2",
                "avx512bf16",
                "avx512bitalg",
                "avx512bw",
                "avx512cd",
                "avx512dq",
                "avx512f",
                "avx512fp16",
                "avx512ifma",
                "avx512vbmi",
                "avx512vbmi2",
                "avx512vl",
                "avx512vnni",
                "avx512vp2intersect",
                "avx512vpopcntdq",
            );
        }
    }

    // No stable std detector for these bits in the pinned compiler.
    let max = __cpuid(0).eax;
    if max >= 1 && __cpuid(1).edx & 1 != 0 {
        features.push("x87");
    }
    if max >= 7 {
        let leaf = __cpuid(7);
        if leaf.ebx & (1 << 23) != 0 {
            features.push("clflushopt");
        }
        if leaf.ecx & (1 << 27) != 0 {
            features.push("movdiri");
        }
        if leaf.ecx & (1 << 28) != 0 {
            features.push("movdir64b");
        }
    }
    if __cpuid(0x8000_0000).eax >= 0x8000_0001 {
        let ext = __cpuid(0x8000_0001).ecx;
        if ext & 1 != 0 {
            features.push("lahfsahf");
        }
        if ext & (1 << 8) != 0 {
            features.push("prfchw");
        }
        if detected!("avx") && ext & (1 << 16) != 0 {
            features.push("fma4");
        }
    }
    features
}

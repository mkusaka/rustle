"""Exercise cross-target object emission with the staged compiler alone."""
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

matrix = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))
compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])


def check(target, expected, *flags, source=matrix["SOURCE"]):
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--target", target,
           "--crate-name=probe", "--crate-type=lib", "-Cpanic=abort",
           "--emit=obj", "-o", "probe.o", *flags, "-"]
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(cmd, input=source, cwd=cwd, capture_output=True,
                                env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=60)
        obj = Path(cwd) / "probe.o"
        if isinstance(expected, bytes):
            if result.returncode and expected in result.stderr and not obj.exists():
                return
        elif not result.returncode and obj.is_file():
            actual = matrix["signature"](obj.read_bytes())
            if actual and expected[0] == "mach64":
                # Deployment targets can be overridden by the environment.
                if actual[:-1] == expected and actual[-1] > 0:
                    return obj.read_bytes()
            elif actual == expected:
                return obj.read_bytes()
        raise SystemExit(f"Unexpected object or diagnostic for {target} {flags}")


for arch, machine in (("x86_64", 62), ("aarch64", 183), ("riscv64gc", 243)):
    for os_name, abi in (("freebsd", 9), ("hermit", 255), ("openbsd", 12)):
        check(f"{arch}-unknown-{os_name}", ("elf", 2, 1, abi, 0, machine, 5 if machine == 243 else 0))
check("x86_64-unknown-linux-gnuasan", ("elf", 2, 1, 3, 0, 62, 0))
check("x86_64-unknown-linux-gnutsan", ("elf", 2, 1, 3, 0, 62, 0))
check("x86_64-unknown-illumos", ("elf", 2, 1, 6, 0, 62, 0))
check("x86_64-pc-solaris", ("elf", 2, 1, 6, 0, 62, 0))
check("x86_64-unknown-uefi", ("coff", "6486"))
check("aarch64-unknown-uefi", ("coff", "64aa"))
check("x86_64-pc-cygwin", ("coff", "6486"))
for features, flags in (("+c", 5), ("-c", 5), ("-c,-zca", 4)):
    check("riscv64gc-unknown-linux-gnu", ("elf", 2, 1, 0, 0, 243, flags),
          "-Ctarget-feature=" + features)
check("riscv64im-unknown-none-elf", ("elf", 2, 1, 0, 0, 243, 0))
for os_name in ("none", "nuttx"):
    check(f"riscv64imac-unknown-{os_name}-elf", ("elf", 2, 1, 0, 0, 243, 1))
# Even an uncompiled workspace platform contributes cfg to Cargo. Linux
# GNU alone does not imply the 64-bit ABI needed for f128 math symbols.
for target in ("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-gnu_ilp32",
               "aarch64_be-unknown-linux-gnu_ilp32", "x86_64-unknown-linux-gnux32",
               "arm-unknown-linux-gnueabi", "armv7-unknown-linux-gnueabihf"):
    cfg = subprocess.check_output([compiler, f"-Zcodegen-backend={backend}", "--target", target,
                                   "--print=cfg"], env=dict(os.environ, RUSTC_BOOTSTRAP="1"),
                                  timeout=60).splitlines()
    assert (b"target_has_reliable_f128_math" in cfg) == (target == "aarch64-unknown-linux-gnu"), target

# MinGW supports the indirect binary128 ABI, but not half precision
# or the separate libm binary128 interface.
for target in ("x86_64-pc-windows-gnu", "x86_64-uwp-windows-gnu", "x86_64-win7-windows-gnu"):
    cfg = subprocess.check_output([compiler, f"-Zcodegen-backend={backend}", "--target", target,
                                   "--print=cfg"], env=dict(os.environ, RUSTC_BOOTSTRAP="1"),
                                  timeout=60).splitlines()
    actual = {line for line in cfg if line.startswith(b"target_has_reliable_")}
    assert actual == {b"target_has_reliable_f128"}, (target, actual)

# Unsupported binary128 ABIs must not select f128-dependent code during
# platform discovery. Keep the little-endian Linux GNU control distinct.
for target in ("amdgcn-amd-amdhsa", "nvptx64-nvidia-cuda", "powerpc-unknown-linux-gnu",
               "powerpc64-ibm-aix", "powerpc64-unknown-linux-gnu", "powerpc64le-unknown-linux-gnu"):
    cfg = subprocess.check_output([compiler, f"-Zcodegen-backend={backend}", "--target", target,
                                   "--print=cfg"], env=dict(os.environ, RUSTC_BOOTSTRAP="1"),
                                  timeout=60).splitlines()
    for flag in (b"target_has_reliable_f128", b"target_has_reliable_f128_math"):
        assert (flag in cfg) == (target == "powerpc64le-unknown-linux-gnu"), (target, flag)

# A Cargo query for an unselected ABI must not enable object emission.
for target in ("arm64e-apple-darwin", "arm64e-apple-ios", "arm64e-apple-tvos", "arm64_32-apple-watchos",
               "aarch64-unknown-linux-gnu_ilp32", "aarch64_be-unknown-linux-gnu_ilp32"):
    cfg = subprocess.check_output([compiler, f"-Zcodegen-backend={backend}", "--target", target,
                                   "--print=cfg"], env=dict(os.environ, RUSTC_BOOTSTRAP="1"),
                                  timeout=60).splitlines()
    assert b"target_has_reliable_f16b" in cfg, target
    assert (b'target_feature="outline-atomics"' in cfg) == target.endswith("_ilp32"), target
    if target.startswith("arm64"):
        check(target, b"Unrecognized architecture")

check("aarch64-unknown-linux-gnu_ilp32", b"cannot emit AArch64 ILP32")
check("aarch64_be-unknown-linux-gnu_ilp32", b"cannot emit AArch64 ILP32")
for os_name in ("linux-gnu", "linux-musl", "netbsd"):
    check(f"aarch64_be-unknown-{os_name}", ("elf", 2, 2, 0, 0, 183, 0))
for os_name in ("hermit", "none-softfloat"):
    check(f"aarch64_be-unknown-{os_name}", ("elf", 2, 2, 255 if os_name == "hermit" else 0, 0, 183, 0))
    check(f"aarch64_be-unknown-{os_name}", b"requires byte accesses", source=matrix["SOURCE"] + b"""
impl Copy for u32 {}
#[unsafe(no_mangle)] pub unsafe extern "C" fn read(p: *const u32) -> u32 { *p }
""")
    # Register transport must not admit potentially unaligned memory
    # access or extend the scalar path to homogeneous aggregates.
    bf = matrix["SOURCE"] + b"""
#[lang="f16b"] #[repr(transparent)] pub struct BFloat(u16);
impl Copy for BFloat {}
"""
    check(f"aarch64_be-unknown-{os_name}", b"requires byte accesses", source=bf + b"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read(p: *const BFloat) -> BFloat { *p }
""")
    check(f"aarch64_be-unknown-{os_name}", b"unsupported big-endian AArch64", source=bf + b"""
#[repr(C)] pub struct Pair(BFloat, BFloat);
#[unsafe(no_mangle)] pub extern "C" fn pair(x: Pair) -> Pair { x }
""")
check("aarch64_be-unknown-none-softfloat", b"soft-float signatures",
      source=matrix["SOURCE"] + b'#[unsafe(no_mangle)] pub extern "C" fn fp(x: f32) -> f32 { x }')
check("aarch64_be-unknown-hermit", b"unsupported big-endian AArch64",
      source=matrix["SOURCE"] + b'#[unsafe(no_mangle)] pub extern "C" fn fp(x: f64) -> f64 { x }')
check("aarch64_be-unknown-none-softfloat", b"soft-float signatures",
      source=matrix["SOURCE"] + b'#[unsafe(no_mangle)] pub extern "C" fn fp(x: f64) -> f64 { x }')
for signature in (b"x: u128", b"_: f32," * 9 + b"x: u128", b"x: Packed", b"x: Padded", b"x: Large"):
    check("aarch64_be-unknown-linux-gnu", b"unsupported big-endian AArch64",
          source=matrix["SOURCE"] + b'#[repr(C, packed)] pub struct Packed(u16, u16);'
          + b'#[repr(C)] pub struct Padded(u8, u32); #[repr(C)] pub struct Large(u64, u64, u64);'
          + b'#[unsafe(no_mangle)] pub extern "C" fn unsupported('
          + signature + b') {}')
check("aarch64_be-unknown-linux-gnu", b"unsupported big-endian AArch64",
      source=b"#![feature(repr_simd)]\n" + matrix["SOURCE"] + b"""
#[repr(simd)] pub struct Vector([u8; 16]);
#[unsafe(no_mangle)] pub extern "C" fn vector(x: Vector) -> Vector { x }
""")
check("aarch64_be-unknown-linux-gnu", b"supported scalar values up to 64 bits",
      source=matrix["SOURCE"] + b"""
impl Copy for i128 {}
#[unsafe(no_mangle)] pub unsafe extern "C" fn narrow(p: *const i128) -> u64 { *p as u64 }
""")
check("aarch64_be-unknown-linux-gnu", b"big-endian AArch64 requires AOT", "-Cpanic=unwind")
check("aarch64-unknown-none-softfloat", ("elf", 2, 1, 0, 0, 183, 0))
check("s390x-unknown-none-softfloat", ("elf", 2, 2, 0, 0, 22, 0))
check("x86_64-unknown-trusty", ("elf", 2, 1, 0, 0, 62, 0))
check("riscv64gc-unknown-linux-gnu", b"explicit CPU", "-Ctarget-cpu=native")
check("riscv64gc-unknown-linux-gnu", b"requires target feature d", "-Ctarget-feature=-d")
check("aarch64-unknown-illumos", ("elf", 2, 1, 6, 0, 183, 0))
check("aarch64-unknown-none", ("elf", 2, 1, 0, 0, 183, 0))
check("x86_64-unknown-helenos", ("elf", 2, 1, 0, 0, 62, 0))
check("riscv64gc-unknown-managarm-mlibc", ("elf", 2, 1, 0, 0, 243, 5))
check("x86_64-fortanix-unknown-sgx", b"SGX LVI hardening")

# Only Cargo platform discovery is exempt from build-time requirements.
for target, message in (
    ("amdgcn-amd-amdhsa", b"CLIF LTO requires"),
    ("x86_64-fortanix-unknown-sgx", b"SGX LVI hardening"),
    ("x86_64-unknown-linux-gnuasan", b"-Zsanitizer"),
    ("x86_64-unknown-linux-gnumsan", b"-Zsanitizer"),
    ("x86_64-unknown-linux-gnutsan", b"-Zsanitizer"),
):
    query = subprocess.check_output(
        [compiler, f"-Zcodegen-backend={backend}", "--target", target,
         "--crate-name=___", "--crate-type=rlib", "--print=file-names",
         "--print=sysroot", "--print=split-debuginfo", "--print=crate-name",
         "--print=cfg", "-"], input=b"", env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=60)
    assert b"target_arch=" in query, target
    check(target, message, "--emit=link", "--print=link-args")


for target in ("x86_64-unknown-uefi", "x86_64-unknown-none",
               "aarch64-unknown-none-softfloat", "aarch64v8r-unknown-none-softfloat",
               "riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf",
               "riscv64imac-unknown-nuttx-elf", "s390x-unknown-none-softfloat"):
    expected = b"soft-float signatures"
    if target.startswith("riscv64"):
        flags = 0 if target.startswith("riscv64im-") else 1
        expected = ("elf", 2, 1, 0, 0, 243, flags)
    elif target.startswith(("aarch64-", "aarch64v8r-")):
        expected = ("elf", 2, 1, 0, 0, 183, 0)
    check(target, expected, source=matrix["SOURCE"] + b"""
#[unsafe(no_mangle)] pub extern "C" fn second(_a: f64, b: f64) -> f64 { b }
""")
    check(target, expected, source=b"#![feature(f16, f128)]\n" + matrix["SOURCE"] + b"""
#[unsafe(no_mangle)] pub extern "C" fn half(a: f16) -> f16 { a }
#[unsafe(no_mangle)] pub extern "C" fn quad(a: f128) -> f128 { a }
""")
    vector = expected if isinstance(expected, tuple) else b"soft-float signatures"
    check(target, vector, source=b"#![feature(repr_simd)]\n" + matrix["SOURCE"] + b"""
#[repr(simd)] pub struct Pair([u32; 2]);
#[unsafe(no_mangle)] pub fn vector(a: Pair) -> Pair { a }
""")
    cast = expected if isinstance(expected, tuple) else b"values on a soft-float target"
    check(target, cast, source=matrix["SOURCE"] + b"""
#[unsafe(no_mangle)] pub extern "C" fn rounded(a: u64) -> u64 { (a as f64) as u64 }
""")

# The platform must identify the simulator, not the physical device.
for target, cpu, platform in (
    ("aarch64-apple-ios-sim", "0c00000100000000", 7),
    ("aarch64-apple-tvos-sim", "0c00000100000000", 8),
    ("aarch64-apple-watchos-sim", "0c00000100000000", 9),
    ("aarch64-apple-visionos-sim", "0c00000100000000", 12),
    ("x86_64-apple-ios", "0700000103000000", 7),
    ("x86_64-apple-tvos", "0700000103000000", 8),
    ("x86_64-apple-watchos-sim", "0700000103000000", 9),
):
    check(target, ("mach64", cpu, platform))

check("x86_64h-apple-darwin", ("mach64", "0700000108000000", 1))
check("x86_64-apple-darwin", ("mach64", "0700000103000000", 1))


# Named zero-fill sections use different rules on COFF and ELF.
zero_base = matrix["SOURCE"] + b"""
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
"""
# Local function and data addresses must also compile on COFF without
# relying on ELF-only page relocations. Exercise a direct call as well.
for target in ("aarch64-pc-windows-msvc", "aarch64-unknown-uefi"):
    check(target, ("coff", "64aa"), source=zero_base + b"""
static mut WORD: u64 = 7;
#[inline(never)] extern "C" fn local() -> *mut u64 { &raw mut WORD }
#[unsafe(no_mangle)] pub extern "C" fn direct() -> *mut u64 { local() }
#[unsafe(no_mangle)] pub extern "C" fn pointer() -> extern "C" fn() -> *mut u64 { local }
""")

# Check the public emutls descriptor ABI (explicit on big-endian s390x)
# and its template relocation without requiring a target sysroot or NDK.
emutls_source = b"#![feature(thread_local)]\n" + zero_base + b"""
#[thread_local] #[unsafe(no_mangle)] pub static mut SAVED: u64 = 7;
unsafe extern "C" { #[thread_local] static mut FOREIGN: u64; }
#[unsafe(no_mangle)] pub extern "C" fn local() -> *mut u64 { &raw mut SAVED }
#[unsafe(no_mangle)] pub extern "C" fn imported() -> *mut u64 { &raw mut FOREIGN }
"""
obj = check("x86_64-pc-cygwin", ("coff", "6486"), source=emutls_source)
assert b"_tls_index" not in obj
for symbol in (b"__emutls_v.FOREIGN", b"__emutls_v.SAVED", b"__emutls_get_address"):
    assert symbol + b"\0" in obj, symbol

# A public no_mangle Windows TLS definition collides with rustc's shim.
# Use a private definition and an unmangled import to test both paths.
private_tls = emutls_source.replace(b"#[unsafe(no_mangle)] pub static", b"static")
for target, signature, reserved in (
    ("x86_64-pc-windows-gnu", ("coff", "6486"), b".tls$B"),
    ("aarch64-unknown-uefi", ("coff", "64aa"), b".tls$A"),
    ("x86_64-uwp-windows-msvc", ("coff", "6486"), b".tls"),
    ("aarch64-apple-ios-sim", ("mach64", "0c00000100000000", 7), b"__DATA,__thread_data"),
    ("x86_64-apple-watchos-sim", ("mach64", "0700000103000000", 9), b"__DATA,__thread_bss"),
    ("aarch64-pc-windows-msvc", ("coff", "64aa"), b".tls"),
    ("x86_64-apple-darwin", ("mach64", "0700000103000000", 1), b"__DATA,__thread_data"),
    ("aarch64-apple-darwin", ("mach64", "0c00000100000000", 1), b"__DATA,__foo,thread_local_regular"),
):
    obj = check(target, signature, "-Ztls-model=emulated", source=private_tls)
    assert b"_tls_index" not in obj and b"__tlv_bootstrap" not in obj, target
    assert b"__emutls_get_address\0" in obj and b"__emutls_v.FOREIGN\0" in obj, target
    check(target, b"native TLS and zero-fill sections are unsupported", "-Ztls-model=emulated",
          source=private_tls.replace(b"static mut SAVED", b'#[unsafe(link_section="' + reserved + b'")] static mut SAVED'))

for target, machine, abi in (
    ("x86_64-linux-android", 62, 0), ("aarch64-linux-android", 183, 0), ("riscv64-linux-android", 243, 0),
    ("x86_64-unknown-linux-ohos", 62, 0), ("aarch64-unknown-linux-ohos", 183, 0),
    ("x86_64-unknown-openbsd", 62, 12), ("aarch64-unknown-openbsd", 183, 12),
    ("riscv64gc-unknown-openbsd", 243, 12),
    ("s390x-unknown-linux-gnu", 22, 0), ("s390x-unknown-linux-musl", 22, 0),
):
    order = ">" if machine == 22 else "<"
    options = ("-Ztls-model=emulated",) if machine == 22 else ()
    obj = check(target, ("elf", 2, 2 if machine == 22 else 1, abi, 0, machine, 5 if machine == 243 else 0),
                *options, source=emutls_source)
    shoff, = struct.unpack_from(order + "Q", obj, 40)
    stride, count = struct.unpack_from(order + "HH", obj, 58)
    headers = [struct.unpack_from(order + "IIQQQQIIQQ", obj, shoff + i * stride) for i in range(count)]
    assert not any(s[2] & 0x400 for s in headers), target
    table, = (s for s in headers if s[1] == 2)
    strings = headers[table[6]][4]
    symbols = {}
    for at in range(table[4], table[4] + table[5], table[9]):
        name, info, _, section, offset, size = struct.unpack_from(order + "IBBHQQ", obj, at)
        assert info & 15 != 6, target
        symbols[obj[strings + name:].split(b"\0", 1)[0]] = section, offset, size
    assert symbols[b"__emutls_get_address"][0] == symbols[b"__emutls_v.FOREIGN"][0] == 0, target
    section, offset, size = symbols[b"__emutls_v.SAVED"]
    assert size == 32 and headers[section][2] & 1, target
    assert struct.unpack_from(order + "QQQ", obj, headers[section][4] + offset) == (8, 8, 0), target
    assert any(struct.unpack_from(order + "Q", obj, at)[0] == offset + 24
               for s in headers if s[1] == 4 and s[7] == section
               for at in range(s[4], s[4] + s[5], s[9])), target


def elf64_relocations(obj):
    order = ">" if obj[5] == 2 else "<"
    shoff, = struct.unpack_from(order + "Q", obj, 40)
    stride, count = struct.unpack_from(order + "HH", obj, 58)
    headers = [struct.unpack_from(order + "IIQQQQIIQQ", obj, shoff + i * stride) for i in range(count)]
    return {struct.unpack_from(order + "Q", obj, at + 8)[0] & 0xffff_ffff
            for s in headers if s[1] == 4
            for at in range(s[4], s[4] + s[5], s[9])}


# s390x carries the GD literal separately from its resolver call. Check
# both the descriptor access and the call relocation disappear together.
for target in ("s390x-unknown-linux-gnu", "s390x-unknown-linux-musl"):
    for options, expected in (
        (("-Ztls-model=initial-exec",), {49}),
        (("-Ztls-model=local-exec",), {51}),
        (("-Crelocation-model=static",), {49, 51}),
    ):
        obj = check(target, ("elf", 2, 2, 0, 0, 22, 0), *options, source=emutls_source)
        relocations = elf64_relocations(obj)
        assert expected <= relocations and not relocations & {38, 41}, (target, options, relocations)
        assert b"__tls_get_offset" not in obj, target


# Bare-metal objects have no dynamic TLS resolver. Preserve the target's
# floating-point ABI and RVC flags while lowering static TLS accesses.
for target, machine, flags, expected in (
    ("aarch64-unknown-none-softfloat", 183, 0, {549, 551}),
    ("riscv64im-unknown-none-elf", 243, 0, {29, 30, 32}),
    ("riscv64imac-unknown-nuttx-elf", 243, 1, {29, 30, 32}),
    ("s390x-unknown-none-softfloat", 22, 0, {51}),
    ("x86_64-lynx-lynxos178", 62, 0, {23}),
):
    obj = check(target, ("elf", 2, 2 if machine == 22 else 1, 0, 0, machine, flags),
                source=b"#![feature(thread_local)]\n" + zero_base + b"""
#[thread_local] static mut SAVED: u64 = 7;
#[unsafe(no_mangle)] pub extern "C" fn address() -> *mut u64 { &raw mut SAVED }
""")
    relocations = elf64_relocations(obj)
    movw = machine == 183 and {544, 546, 548} <= relocations
    assert movw or expected <= relocations, (target, relocations)
    assert b"__tls_get_addr" not in obj and b"__tls_get_offset" not in obj and 562 not in relocations, target


# LP64 musl uses the same ELF thread-pointer conventions as GNU/Linux.
for arch, machine, models in (
    ("x86_64", 62, {"local-dynamic": {20, 21}, "initial-exec": {22}, "local-exec": {23}}),
    ("aarch64", 183, {"initial-exec": {541, 542}, "local-exec": {549, 551}}),
):
    target = f"{arch}-unknown-linux-musl"
    signature = ("elf", 2, 1, 0, 0, machine, 0)
    for model, expected in models.items():
        obj = check(target, signature, "-Ztls-model=" + model,
                    source=b"#![feature(thread_local)]\n" + zero_base + b"""
#[thread_local] static mut SAVED: u64 = 7;
#[unsafe(no_mangle)] pub extern "C" fn address() -> *mut u64 { &raw mut SAVED }
""")
        relocations = elf64_relocations(obj)
        # AArch64 local-exec also permits MOVZ/MOVK materialization of the offset.
        movw = machine == 183 and model == "local-exec" and {544, 546, 548} <= relocations
        assert (movw or expected <= relocations) and not relocations & {19, 562}, (target, model, relocations)
    obj = check(target, signature, "-Ztls-model=emulated", source=emutls_source)
    assert b"__emutls_get_address\0" in obj and b"__emutls_v.SAVED\0" in obj, target

# R_RISCV_CALL_PLT has the same number as R_X86_64_TLSGD. Include an
# unrelated call to ensure TLS relaxation preserves ordinary calls.
for target in ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl"):
    signature = ("elf", 2, 1, 0, 0, 243, 5)
    for model, expected in (("initial-exec", {21, 24}), ("local-exec", {29, 30, 32})):
        obj = check(target, signature, "-Ztls-model=" + model, source=emutls_source + b"""
unsafe extern "C" { fn external_call(); }
#[unsafe(no_mangle)] pub unsafe extern "C" fn invoke() { external_call(); }
""")
        relocations = elf64_relocations(obj)
        # An external call may use CALL_PLT or a GOT_HI20 + PCREL_LO12_I pair.
        assert 19 in relocations or {20, 24} <= relocations, (target, model, relocations)
        assert expected <= relocations and 22 not in relocations, (target, model, relocations)
        assert b"__tls_get_addr" not in obj and b"external_call" in obj, target
    obj = check(target, signature, "-Ztls-model=emulated", source=emutls_source)
    assert b"__emutls_get_address\0" in obj and b"__emutls_v.SAVED\0" in obj, target

# Hermit has executable TLS by default. Also exercise native overrides on
# emulated targets and the same ELF sequences on the BSD and OE triples.
for target, machine, abi, expected, options in (
    ("x86_64-unknown-hermit", 62, 255, {22}, ()),
    ("aarch64-unknown-hermit", 183, 255, {541, 542}, ()),
    ("riscv64gc-unknown-hermit", 243, 255, {29, 30, 32}, ()),
    ("x86_64-unknown-freebsd", 62, 9, {20, 21}, ("-Ztls-model=local-dynamic",)),
    ("aarch64-unknown-netbsd", 183, 0, {541, 542}, ("-Ztls-model=initial-exec",)),
    ("riscv64gc-unknown-openbsd", 243, 12, {29, 30, 32}, ("-Ztls-model=local-exec",)),
    ("x86_64-linux-android", 62, 0, {23}, ("-Ztls-model=local-exec",)),
    ("aarch64-unknown-linux-ohos", 183, 0, {541, 542}, ("-Ztls-model=initial-exec",)),
    ("riscv64-oe-linux-gnu", 243, 0, {21, 24}, ("-Ztls-model=initial-exec",)),
    ("x86_64-unknown-illumos", 62, 6, {20, 21}, ("-Ztls-model=local-dynamic",)),
    ("x86_64-unknown-redox", 62, 0, {22}, ("-Ztls-model=initial-exec",)),
    ("riscv64gc-unknown-managarm-mlibc", 243, 0, {21, 24}, ("-Ztls-model=initial-exec",)),
    ("aarch64-unknown-l4re-uclibc", 183, 0, {541, 542}, ("-Ztls-model=initial-exec",)),
    ("x86_64-unknown-hurd-gnu", 62, 0, {22}, ("-Ztls-model=initial-exec",)),
    ("aarch64-kmc-solid_asp3", 183, 0, {549, 551}, ()),
    ("riscv64-wrs-vxworks", 243, 0, {21, 24}, ("-Ztls-model=initial-exec",)),
    ("aarch64-unknown-illumos", 183, 6, {541, 542}, ("-Ztls-model=initial-exec",)),
    ("x86_64-pc-solaris", 62, 6, {23}, ("-Ztls-model=local-exec",)),
    ("x86_64-unknown-dragonfly", 62, 0, {22}, ("-Ztls-model=initial-exec",)),
    ("x86_64-pc-qnx", 62, 0, {22}, ("-Ztls-model=initial-exec",)),
    ("x86_64-unknown-none", 62, 0, {22}, ("-Ztls-model=initial-exec",)),
    ("aarch64-unknown-helenos", 183, 0, {541, 542}, ("-Ztls-model=initial-exec",)),
    ("aarch64-unknown-trusty", 183, 0, {541, 542}, ("-Ztls-model=initial-exec",)),
    ("riscv64a23-unknown-linux-gnu", 243, 0, {29, 30, 32}, ("-Ztls-model=local-exec",)),
):
    obj = check(target, ("elf", 2, 1, abi, 0, machine, 5 if machine == 243 else 0), *options,
                source=b"#![feature(thread_local)]\n" + zero_base + b"""
#[thread_local] static mut SAVED: u64 = 7;
#[unsafe(no_mangle)] pub extern "C" fn address() -> *mut u64 { &raw mut SAVED }
""")
    relocations = elf64_relocations(obj)
    movw = machine == 183 and expected == {549, 551} and {544, 546, 548} <= relocations
    assert (movw or expected <= relocations) and b"__emutls_get_address" not in obj, target

# On RV64 Android the default is emulated, but explicit dynamic
# addressing, like Fuchsia's default, uses TLSDESC rather than a GD call.
for target, machine, expected, options in (
    ("x86_64-unknown-fuchsia", 62, {34, 35}, ()),
    ("aarch64-unknown-fuchsia", 183, {562, 563, 564, 569}, ()),
    ("riscv64gc-unknown-fuchsia", 243, {62, 63, 64, 65}, ()),
    ("riscv64-linux-android", 243, {62, 63, 64, 65}, ("-Ztls-model=global-dynamic",)),
):
    obj = check(target, ("elf", 2, 1, 0, 0, machine, 5 if machine == 243 else 0),
                *options, source=emutls_source)
    assert expected <= elf64_relocations(obj) and b"__tls_get_addr" not in obj, target
    assert b"__emutls_get_address" not in obj, target

# Static and PIE relocation allow local-exec for definitions but imports need
# initial-exec. Unikraft selects static relocation by default.
for target, machine, expected in (
    ("x86_64-unknown-linux-gnu", 62, {22, 23}),
    ("x86_64-unikraft-linux-musl", 62, {22, 23}),
    ("aarch64-unknown-linux-gnu", 183, {541, 542}),
    ("riscv64gc-unknown-linux-gnu", 243, {21, 24, 29, 30, 32}),
):
    cases = [((), emutls_source)] if "unikraft" in target else [
        (("-Crelocation-model=static",), emutls_source),
        # The two LLVM versions disagree on whether a public PIE definition
        # is preemptible. Both lower private definitions to local-exec.
        (("-Crelocation-model=pie",), emutls_source.replace(
            b"#[unsafe(no_mangle)] pub static mut SAVED", b"static mut SAVED")),
    ]
    for options, tls_source in cases:
        obj = check(target, ("elf", 2, 1, 0, 0, machine, 5 if machine == 243 else 0),
                    *options, source=tls_source)
        relocations = elf64_relocations(obj)
        assert expected <= relocations and b"__tls_get_addr" not in obj, (target, relocations)
        if machine == 183:
            assert {549, 551} <= relocations or {544, 546, 548} <= relocations, target

# The synthetic import cell and a user definition can collide in either order.
check("x86_64-pc-windows-msvc", b"Duplicate definition of identifier: __imp_SAVED",
      "-Ccodegen-units=1", source=zero_base + b"""
#[unsafe(no_mangle)] pub static mut SAVED: u64 = 7;
#[unsafe(no_mangle)] pub static mut __imp_SAVED: u64 = 19;
""")

# A consumer may reference the import cell from a static Rust archive.
# Validate the COFF address relocation, not just the symbol spelling.
for target, machine, addr64 in (("x86_64-pc-windows-msvc", "6486", 1),
                                ("x86_64-pc-windows-gnu", "6486", 1),
                                ("aarch64-pc-windows-msvc", "64aa", 14)):
    source = zero_base + b"""
#[unsafe(no_mangle)] pub static mut SAVED: u64 = 7;
"""
    obj = check(target, ("coff", machine), source=source)
    symtab, count = struct.unpack_from("<II", obj, 8)
    strings = symtab + 18 * count
    symbols = {}
    index = 0
    while index < count:
        name, value, section, _, kind, aux = struct.unpack_from("<8sIhHBB", obj, symtab + index * 18)
        if name[:4] == bytes(4):
            at = strings + int.from_bytes(name[4:], "little")
            name = obj[at:].split(b"\0", 1)[0]
        symbols[name.rstrip(b"\0")] = index, value, section, kind
        index += 1 + aux
    _, value, section, kind = symbols[b"__imp_SAVED"]
    assert kind == 2 and section > 0, target
    at = 20 + 40 * (section - 1)
    relocs, _, count = struct.unpack_from("<IIH", obj, at + 24)
    assert any(struct.unpack_from("<IIH", obj, relocs + i * 10)
               == (value, symbols[b"SAVED"][0], addr64) for i in range(count)), target
    for kind, imported in (("raw-dylib", True), ("static", False)):
        decl = f'#[link(name="supplier", kind="{kind}")]'.encode()
        obj = check(target, ("coff", machine), source=zero_base + decl + b"""
unsafe extern "C" { static mut SAVED: u64; }
#[unsafe(no_mangle)] pub extern "C" fn address() -> *mut u64 { &raw mut SAVED }
""")
        assert (b"__imp_SAVED\0" in obj) == imported, (target, kind)
    for level in (0, 3):
        obj = check(target, ("coff", machine), f"-Copt-level={level}", source=zero_base + b"""
#[link(name="supplier", kind="raw-dylib")]
unsafe extern "C" { fn fetch() -> u64; }
#[unsafe(no_mangle)] pub extern "C" fn addr() -> unsafe extern "C" fn() -> u64 { fetch }
""")
        assert (b"__imp_fetch\0" in obj) == target.endswith("msvc"), (target, level)

for target, machine in (("x86_64-pc-windows-msvc", "6486"), ("aarch64-pc-windows-msvc", "64aa"),
                        ("x86_64-unknown-uefi", "6486")):
    obj = check(target, ("coff", machine), source=zero_base + b"""
#[unsafe(no_mangle)] #[unsafe(link_section=".bss")] pub static mut EMPTY: u64 = 0;
#[unsafe(no_mangle)] #[unsafe(link_section=".bss.x")] pub static mut VALUE: u64 = 7;
""")
    count, = struct.unpack_from("<H", obj, 2)
    found = {}
    for pos in range(20, 20 + 40 * count, 40):
        name = obj[pos:pos+8].rstrip(b"\0")
        size, data = struct.unpack_from("<II", obj, pos + 16)
        attrs, = struct.unpack_from("<I", obj, pos + 36)
        if name == b".bss" and size:
            found[name] = size == 8 and data == 0 and bool(attrs & 0x80)
        if name == b".bss.x":
            found[name] = size == 8 and attrs & 0x40 and int.from_bytes(obj[data:data+8], "little") == 7
    assert found == {b".bss": True, b".bss.x": True}, (target, found)

# Verify that executable function data was placed in its named section,
# independently of the linker and the host's supported object formats.
for name, machine, abi, flags, order in (
    ("x86_64-unknown-freebsd", 62, 9, 0, "<"),
    ("riscv64gc-unknown-linux-gnu", 243, 0, 5, "<"),
    ("s390x-unknown-linux-gnu", 22, 0, 0, ">"),
):
    obj = check(name, ("elf", 2, 1 if order == "<" else 2, abi, 0, machine, flags),
                source=b"#![feature(thread_local)]\n" + zero_base + b"""
#[unsafe(no_mangle)] #[unsafe(link_section=".bss.custom")] pub static mut EMPTY: u64 = 0;
#[unsafe(link_section=".rustle.custom")] #[unsafe(no_mangle)]
pub extern "C" fn section_word(x: u64) -> u64 { x }
#[thread_local] #[unsafe(no_mangle)] #[unsafe(link_section=".tbss.custom")]
pub static mut TLS_ZERO: u64 = 0;
#[thread_local] #[unsafe(no_mangle)] #[unsafe(link_section=".tdata.custom")]
pub static mut TLS_VALUE: u64 = 7;
#[unsafe(no_mangle)] pub extern "C" fn start() {}
#[unsafe(no_mangle)] #[unsafe(link_section=".init_array.200")]
pub static mut ENTRY: extern "C" fn() = start;
""")
    table, = struct.unpack_from(order + "Q", obj, 40)
    size, count, strings = struct.unpack_from(order + "HHH", obj, 58)
    names, = struct.unpack_from(order + "Q", obj, table + strings * size + 24)
    found = {}
    for pos in range(table, table + count * size, size):
        index, kind, attrs, _, data, length = struct.unpack_from(order + "IIQQQQ", obj, pos)
        section = obj[names+index:obj.index(b"\0", names+index)]
        if section == b".rustle.custom":
            found[section] = kind == 1 and attrs & 6 == 6 and length > 0
        elif section == b".bss.custom":
            found[section] = kind == 8 and attrs & 3 == 3 and length == 8
        elif section == b".tbss.custom":
            found[section] = kind == 8 and attrs & 0x403 == 0x403 and length == 8
        elif section == b".tdata.custom":
            found[section] = (kind == 1 and attrs & 0x403 == 0x403 and length == 8
                              and obj[data:data+8] == struct.pack(order + "Q", 7))
        elif section == b".init_array.200":
            found[section] = kind == 14 and attrs & 3 == 3 and length == 8
        elif section == b".rela.init_array.200":
            found[section] = kind == 4 and length == 24
    assert len(found) == 6 and all(found.values()), (name, found)

for name, cpu in (("x86_64-apple-darwin", "0700000103000000"), ("aarch64-apple-darwin", "0c00000100000000")):
    obj = check(name, ("mach64", cpu, 1), source=b"#![feature(thread_local)]\n" + zero_base + b"""
#[thread_local] #[unsafe(no_mangle)] #[unsafe(link_section="__DATA,__my_tls,thread_local_regular")]
pub static mut TLS_VALUE: u64 = 7;
#[thread_local] #[unsafe(no_mangle)] #[unsafe(link_section="__DATA,__my_tbss,thread_local_zerofill")]
pub static mut TLS_ZERO: u64 = 0;
#[unsafe(no_mangle)] #[unsafe(link_section="__DATA,__my_zero,zerofill")]
pub static mut EMPTY: u64 = 0;
#[unsafe(link_section="__TEXT,__rustle,regular,pure_instructions")] #[unsafe(no_mangle)]
pub extern "C" fn section_word(x: u64) -> u64 { x }
""")
    count, = struct.unpack_from("<I", obj, 16)
    pos = 32
    found = []
    for _ in range(count):
        kind, size = struct.unpack_from("<II", obj, pos)
        if kind == 0x19:  # LC_SEGMENT_64
            sections, = struct.unpack_from("<I", obj, pos + 64)
            for index in range(sections):
                addr = pos + 72 + index * 80
                section = obj[addr:addr+16].rstrip(b"\0")
                length, data = struct.unpack_from("<QI", obj, addr + 40)
                relocs, flags = struct.unpack_from("<II", obj, addr + 60)
                if section == b"__rustle":
                    found.append(obj.startswith(b"__TEXT\0", addr + 16)
                                 and flags & 0x80000400 == 0x80000400 and length > 0)
                elif section == b"__my_tls":
                    found.append(flags & 255 == 17 and length == 8 and
                                 obj[data:data+8] == struct.pack("<Q", 7))
                elif section == b"__my_tbss":
                    found.append(flags & 255 == 18 and length == 8 and data == 0)
                elif section == b"__my_zero":
                    found.append(flags & 255 == 1 and length == 8 and data == 0)
                elif section == b"__thread_vars":
                    # One bootstrap pointer and one template relocation per descriptor.
                    found.append(flags & 255 == 19 and length == 48 and relocs == 4)
        pos += size
    assert len(found) == 5 and all(found), (name, found)

    # Canonical section names imply their native Mach-O types. In
    # particular, __thread_bss must not become ordinary initialized data.
    shorthand = b"#![feature(thread_local)]\n" + zero_base + b"""
#[thread_local] #[unsafe(link_section="__DATA,__thread_data")] static mut A: u64 = 7;
#[thread_local] #[unsafe(link_section="__DATA,__thread_bss")] static mut B: u64 = 0;
#[unsafe(link_section="__DATA,__bss")] #[unsafe(no_mangle)] pub static mut C: u64 = 0;
#[unsafe(link_section=" __DATA , __common ")] #[unsafe(no_mangle)] pub static mut D: u64 = 0;
#[unsafe(link_section="__DATA, __other, zerofill")] #[unsafe(no_mangle)] pub static mut E: u64 = 0;
#[unsafe(link_section="__TEXT, __space, regular, pure_instructions + none + no_dead_strip+")]
#[unsafe(no_mangle)] pub extern "C" fn f(x: u64) -> u64 { x }
#[unsafe(no_mangle)] pub extern "C" fn a() -> *mut u64 { &raw mut A }
#[unsafe(no_mangle)] pub extern "C" fn b() -> *mut u64 { &raw mut B }
"""
    obj = check(name, ("mach64", cpu, 1), source=shorthand)
    code = obj.index(b"__space".ljust(16, b"\0") + b"__TEXT\0")
    attrs, = struct.unpack_from("<I", obj, code + 64)
    assert attrs & 0x90000000 == 0x90000000, name
    for label, kind in ((b"__thread_data", 17), (b"__thread_bss", 18), (b"__bss", 1),
                        (b"__common", 1), (b"__other", 1)):
        start = obj.index(label.ljust(16, b"\0") + b"__DATA\0")
        length, data = struct.unpack_from("<QI", obj, start + 40)
        assert obj[start + 64] == kind and length == 8, (name, label)
        assert (data != 0) == (kind == 17), (name, label)
    check(name, b"requires thread_local_regular", source=shorthand.replace(
        b"__DATA,__thread_data", b"__DATA,__thread_data,regular"))
    check(name, b"nonzero initializer", source=shorthand.replace(b"B: u64 = 0", b"B: u64 = 4"))


    # A regular pointer in __mod_init_func would never run as a
    # constructor. Keep the relocation and the loader's section kind.
    entries = zero_base + b"""
extern "C" fn hook() {}
#[unsafe(no_mangle)] #[unsafe(link_section="__DATA,__mod_init_func")]
pub static mut INIT: extern "C" fn() = hook;
#[unsafe(no_mangle)] #[unsafe(link_section="__DATA,__mod_term_func")]
pub static mut TERM: extern "C" fn() = hook;
#[unsafe(no_mangle)] #[unsafe(link_section="__DATA,__thread_init")]
pub static mut TLS_INIT: extern "C" fn() = hook;
#[unsafe(no_mangle)] #[unsafe(link_section="__TEXT,__literal8")]
pub static mut CONSTANT: u64 = 42;
"""
    obj = check(name, ("mach64", cpu, 1), source=entries)
    for label, kind in ((b"__mod_init_func", 9), (b"__mod_term_func", 10), (b"__thread_init", 21)):
        start = obj.index(label.ljust(16, b"\0") + b"__DATA\0")
        relocations, flags = struct.unpack_from("<II", obj, start + 60)
        assert flags & 255 == kind and relocations == 1, (name, label)
    start = obj.index(b"__literal8".ljust(16, b"\0") + b"__TEXT\0")
    assert obj[start + 64] == 4, name
    check(name, b"requires mod_init_funcs", source=entries.replace(
        b"__DATA,__mod_init_func", b"__DATA,__mod_init_func,regular"))


def check_cfg(target, required, forbidden, *flags):
    result = subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--target", target,
                             "--print", "cfg", *flags], capture_output=True, text=True,
                            env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=60)
    features = {line.split('"')[1] for line in result.stdout.splitlines()
                if line.startswith('target_feature="')}
    if result.returncode or required - features or forbidden & features:
        raise SystemExit(f"Incorrect cfg features for {target} {flags}")


check_cfg("x86_64h-apple-darwin", {"avx2", "fma", "bmi2"}, {"rdrand", "pclmulqdq"})
check_cfg("x86_64h-apple-darwin", {"avx"}, {"avx2"}, "-Ctarget-feature=-avx2")
check_cfg("x86_64-apple-darwin", {"sse4.1", "cmpxchg16b"}, {"avx", "sse4.2"})
check_cfg("x86_64-pc-windows-msvc", {"sse3", "cmpxchg16b", "lahfsahf"}, {"avx"})
check_cfg("x86_64-linux-android", {"popcnt", "sse4.2"}, {"avx"})
check_cfg("aarch64-apple-darwin", {"dotprod", "lse", "fp16", "neon"}, {"sve"})
check_cfg("aarch64-unknown-linux-gnu", {"neon"}, {"dotprod", "lse"})
check_cfg("aarch64-unknown-linux-gnu", {"dotprod", "lse"}, {"sve"}, "-Ctarget-feature=+dotprod,+lse")
check_cfg("aarch64-unknown-linux-gnu", {"rdm"}, {"sve"}, "-Ctarget-feature=+rdm")
check_cfg("aarch64-unknown-linux-gnu", {"neon"}, {"rdm"}, "-Ctarget-cpu=apple-m1", "-Ctarget-feature=-rdm")
check("aarch64-unknown-linux-gnu", b"requires feature neon", "-Ctarget-feature=-neon")

# A direct call must not require an ELF GOT relocation in Windows ARM64 COFF.
check("aarch64-pc-windows-msvc", ("coff", "64aa"), source=matrix["SOURCE"] + b"""
unsafe extern "C" { fn imported(n: u64) -> u64; }
#[unsafe(no_mangle)] pub extern "C" fn caller(n: u64) -> u64 { unsafe { imported(n) } }
""")

# Exercise both register banks and a packed pair of f32s even when
# the optional cross-compiler emulator probes are unavailable.
for target, header in (
    ("aarch64-unknown-linux-gnu", ("elf", 2, 1, 0, 0, 183, 0)),
    ("aarch64-apple-darwin", ("mach64", "0c00000100000000", 1)),
    ("aarch64-pc-windows-msvc", ("coff", "64aa")),
):
    check(target, header, source=matrix["SOURCE"] + b"""
#[repr(C)] pub struct Floats { a: f32, b: f32 }
#[repr(C)] pub struct Ints { a: u64, b: u64 }
#[unsafe(no_mangle)] pub extern "C" fn receive(
    _: u64, _: u64, _: u64, _: u64, _: u64, _: u64, _: u64,
    _: f32, _: f32, _: f32, _: f32, _: f32, _: f32, _: f32,
    pair: Floats, _: Ints, _: f32, _: u64,
) -> f32 { pair.b }
""")

# Exercise a representative of every distinct supported feature combination.
# The portable audit uses only the checked-in table, with no LLVM invocation.
known = set()
profiles = Path(__file__).with_name("aarch64-presets.txt").read_text().splitlines()
mapped = {f for row in profiles for f in row.split(": ")[1].split()}
for row in profiles:
    names, flags = row.split(": ")
    cpus = names.split()
    known.update(cpus)
    enabled = set(flags.split())
    flag = "-Ctarget-cpu=" + cpus[0]
    check_cfg("aarch64-unknown-linux-gnu", enabled, mapped - enabled, flag)
    check("aarch64-unknown-linux-gnu", ("elf", 2, 1, 0, 0, 183, 0), flag)
listing = subprocess.check_output(
    [compiler, f"-Zcodegen-backend={backend}", "--target=aarch64-unknown-linux-gnu",
     "--print=target-cpus"], text=True, env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=60)
if {s.split()[0] for s in listing.splitlines()[1:] if s.strip()} - {"native"} != known:
    raise SystemExit("Unexpected AArch64 CPU list")
check_cfg("aarch64-unknown-linux-gnu", {"fp16", "lse"}, {"dotprod", "i8mm"},
          "-Ctarget-cpu=apple-m2", "-Ctarget-feature=-dotprod,-i8mm")
check("aarch64-unknown-linux-gnu", b"unsupported AArch64 target CPU", "-Ctarget-cpu=has_lse")

for target, expected in (
    ("aarch64-unknown-linux-gnu", ("elf", 2, 1, 0, 0, 183, 0)),
    ("aarch64-apple-darwin", ("mach64", "0c00000100000000", 1)),
    ("aarch64-pc-windows-msvc", ("coff", "64aa")),
):
    check(target, expected, source=matrix["SOURCE"] + b"""
unsafe extern "C" { fn sink(first: i32, ...) -> u64; }
#[unsafe(no_mangle)] pub extern "C" fn send(n: i32, d: f64) -> u64 {
    unsafe { sink(1, d, n, 3i32) }
}
""")

rv64 = "riscv64gc-unknown-linux-gnu"
profiles = Path(__file__).with_name("riscv64-presets.txt").read_text().splitlines()
mapped = {f for row in profiles for f in row.split(": ")[1].split()} - {"-"}
for row in profiles:
    names, flags = row.split(": ")
    enabled = set(flags.split()) - {"-"}
    check_cfg(rv64, enabled, mapped - enabled, "-Ctarget-cpu=" + names.split()[0])
check(rv64, b"unsupported RV64 target CPU", "-Ctarget-cpu=generic-rv32")
check(rv64, b"unsupported RV64 target CPU", "-Ctarget-cpu=has_zbb")

# Count-leading-zeros should lower to the Zbb instruction when enabled.
# Ignore the selected source and destination registers in the encoding.
rv_source = b"#![feature(intrinsics, rustc_attrs)]\n" + matrix["SOURCE"] + b"""
#[rustc_intrinsic] pub const fn ctlz<T>(x: T) -> u32;
#[unsafe(no_mangle)] pub extern "C" fn count(x: u64) -> u32 { ctlz(x) }
"""


def has_clz(data):
    # Walk only executable ELF64 sections, skipping compressed instructions.
    def read(start, width):
        return int.from_bytes(data[start:start + width], "little")

    for i in range(read(60, 2)):
        header = read(40, 8) + i * read(58, 2)
        if read(header + 8, 8) & 4:
            pos = read(header + 24, 8)
            end = pos + read(header + 32, 8)
            while pos + 2 <= end:
                word = read(pos, 4)
                if pos + 4 <= end and word & 0xfff0707f == 0x60001013:
                    return True
                pos += 4 if word & 3 == 3 else 2
    return False


for cpu, override, expected in (("generic-rv64", "", False), ("sifive-p550", "", True),
                                 ("generic-rv64", "+zbb", True), ("sifive-p550", "-zbb", False)):
    flags = ["-Ctarget-cpu=" + cpu]
    if override:
        flags.append("-Ctarget-feature=" + override)
    data = check(rv64, ("elf", 2, 1, 0, 0, 243, 5), *flags, source=rv_source)
    if has_clz(data) != expected:
        raise SystemExit(f"Unexpected RV64 clz selection for {cpu} {override}")

# A non-leaf call must save and reload the protected return address.
nested = matrix["SOURCE"] + b"""
unsafe extern "C" { fn checkpoint(); }
#[unsafe(no_mangle)] pub unsafe extern "C" fn outer() { unsafe { checkpoint() } }
"""
for arch, machine, flags, push, pop in (
    ("aarch64", 183, 0, "5e8600f8", "5e8e5ff8"),
    ("riscv64gc", 243, 5, "9381810023bc11fe", "83b081ff938181ff"),
):
    signature = ("elf", 2, 1, 0, 0, machine, flags)
    target = f"{arch}-unknown-fuchsia"
    # Cargo has not supplied -Cpanic=abort at platform discovery time.
    query = subprocess.check_output(
        [compiler, f"-Zcodegen-backend={backend}", "--target", target,
         "--crate-name=___", "--crate-type=rlib", "--print=file-names",
         "--print=sysroot", "--print=split-debuginfo", "--print=crate-name",
         "--print=cfg", "-"], input=b"", env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=60)
    assert b'target_os="fuchsia"' in query.splitlines(), target
    protected = check(target, signature, source=nested)
    plain = check(f"{arch}-unknown-linux-gnu", signature, source=nested)
    for opcode in (bytes.fromhex(push), bytes.fromhex(pop)):
        assert opcode in protected and opcode not in plain, (arch, opcode.hex())
    check(target, b"Fuchsia shadow call stack requires panic=abort", "-Cpanic=unwind")

# The direct-call PAuth subset signs with the B key. Never silently emit
# ordinary unsigned code for operations outside that subset.
pauth = "aarch64-unknown-linux-pauthtest"
obj = check(pauth, ("elf", 2, 1, 0, 0, 183, 0), source=nested)
for marker in (bytes.fromhex("7f2303d5"), bytes.fromhex("ff0f5fd6"),
               b"zRB\0", b"aeabi_pauthabi\0", b".note.gnu.property\0"):
    assert marker in obj
check(pauth, b"PAuth test requires AOT", "-Cpanic=unwind")
check(pauth, b"PAuth test requires AOT", "-Crelocation-model=pic")
for body in (
    b'fn address() -> extern "C" fn(u32) -> u32 { rustle_identity }',
    b'fn through(f: extern "C" fn(u32) -> u32, x: u32) -> u32 { f(x) }',
):
    check(pauth, b"PAuth test requires direct calls", source=matrix["SOURCE"] +
          b'#[unsafe(no_mangle)] pub extern "C" ' + body)

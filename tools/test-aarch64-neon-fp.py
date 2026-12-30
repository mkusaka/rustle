"""Compare Arm NEON intrinsics bit for bit with the pinned LLVM backend."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def cases():
    for ty, scalar in (("f16", "h"), ("f32", "s"), ("f64", "d")):
        for q in ("", "q"):
            for op in ("max", "min", "maxnm", "minnm", "mulx", "recps", "rsqrts"):
                yield f"v{op}{q}_{ty}", 2
            for op in ("recpe", "rsqrte"):
                yield f"v{op}{q}_{ty}", 1
            if q or ty != "f64":
                for op in ("add", "min", "max", "minnm", "maxnm"):
                    yield f"vp{op}{q}_{ty}", 2
                    if (op, ty) != ("add", "f16"):
                        yield f"v{op}v{q}_{ty}", 1
        for op in ("mulx", "recps", "rsqrts", "recpe", "rsqrte", "recpx"):
            yield f"v{op}{scalar}_{ty}", 2 if op in ("mulx", "recps", "rsqrts") else 1
    for ty in ("f16", "f32", "f64"):
        for q in ("", "q"):
            if ty != "f64" or q:
                for rotation in ("90", "270"):
                    yield f"vcadd{q}_rot{rotation}_{ty}", 2
                for rotation in ("", "_rot90", "_rot180", "_rot270"):
                    yield f"vcmla{q}{rotation}_{ty}", 3
            if ty != "f16":
                for width in (32, 64):
                    for mode in ("x", "z"):
                        yield f"vrnd{width}{mode}{q}_{ty}", 1
            else:
                for op in ("vfmlal", "vfmlsl"):
                    for half in ("low", "high"):
                        yield f"{op}{q}_{half}_f16", 3
    for suffix in ("", "h", "q"):
        for op in ("abd", "cage", "cagt", "cale", "calt"):
            yield f"v{op}{suffix}_f16", 2
        for width in ((16, 32, 64) if suffix == "h" else (16,)):
            for mode in ("a", "m", "n", "p"):
                for sign in ("s", "u"):
                    yield f"vcvt{mode}{suffix}_{sign}{width}_f16", 1
    for width, scalar in ((16, "h"), (32, "s"), (64, "d")):
        variants = [("", width), ("q", width), (scalar, width)]
        if width == 16:
            variants.extend([("h", 32), ("h", 64)])
        for suffix, bits in variants:
            for sign in ("s", "u"):
                for scale in (1, width // 2, width):
                    for pair in (f"f{width}_{sign}{bits}", f"{sign}{bits}_f{width}"):
                        yield f"vcvt{suffix}_n_{pair}::<{scale}>", 1
    yield "vabsd_s64", 1
    for sign in ("s", "u"):
        yield f"vqmovnd_{sign}64", 1
        for width, suffix in ((32, "s"), (64, "d")):
            for op in ("qadd", "qsub", "qrshl", "qshl", "rshl"):
                if width == 32 and op in ("qshl", "rshl"):
                    continue
                yield f"v{op}{suffix}_{sign}{width}", 2
    yield "__jcvt", 1
    yield "vcvtx_f32_f64", 1
    for op in ("max", "min", "maxnm", "minnm"):
        yield f"v{op}h_f16", 2
    for op in ("recpe", "rsqrte"):
        for q in ("", "q"):
            yield f"v{op}{q}_u32", 1


def fixture(names):
    # Copy only the low bytes required by each operand, even for scalar
    # variants. Every result occupies a zero-padded 16-byte record.
    source = r"""
#![feature(stdarch_neon_f16, stdarch_neon_fcma, stdarch_neon_ftts)]
use std::arch::aarch64::*;
use std::io::Write;
unsafe fn read<T:Copy>(x: &u128) -> T {
    assert!(size_of::<T>() <= 16);
    unsafe { std::ptr::read_unaligned(std::ptr::from_ref(x).cast()) }
}
fn emit<T:Copy>(out: &mut Vec<u8>, x: T) {
    assert!(size_of::<T>() <= 16);
    let mut record = [0u8;16];
    unsafe { std::ptr::copy_nonoverlapping(std::ptr::from_ref(&x).cast(),record.as_mut_ptr(),size_of::<T>()); }
    out.extend_from_slice(&record);
}
fn main() {
    assert!(std::arch::is_aarch64_feature_detected!("fp16"));
    assert!(std::arch::is_aarch64_feature_detected!("fcma"));
    assert!(std::arch::is_aarch64_feature_detected!("frintts"));
    assert!(std::arch::is_aarch64_feature_detected!("fhm"));
    assert!(std::arch::is_aarch64_feature_detected!("jsconv"));
    unsafe { exercise() };
}
#[target_feature(enable = "fp16,fcma,frintts,fhm,jsconv")]
unsafe fn exercise() {
    let edge = [0u64, 1, 0x8000000080000000, 0x7f800000ff800000, 0x7fc123457fa12345,
                0x7ff0000000000000, 0xfff0000000000000, 0x7ff8000000000123,
                0x7ff0000000000123, 0x8000000000000000, 0x3f800000bf800000, 0x3ff0000000000000,
                0x7c00fc007e007d00, 0x3c00bc0000018000];
    let mut out = vec![];
    let mut seed = 4129u128;
    for i in 0..512 {
        let mut next = |k: usize| {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
            if i < edge.len()*edge.len() { seed << 64 | u128::from(edge[k%edge.len()]) } else { seed }
        };
        let x = std::hint::black_box(next(i));
        let y = std::hint::black_box(next(i/edge.len()));
        let z = std::hint::black_box(next(i+7));
        unsafe {
"""
    for name, arity in names:
        operands = ", ".join(f"read(&{reg})" for reg in "xyz"[:arity])
        source += f"emit(&mut out, {name}({operands}));\n"
    return source + "}} std::io::stdout().write_all(&out).unwrap(); }"


def main(compiler, plugin):
    names = list(cases())
    native = os.uname().machine == "aarch64"
    prefix = os.environ.get("QEMU_AARCH64_LD_PREFIX", os.environ.get("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    runner = [] if native else ["qemu-aarch64", "-cpu", "max", "-L", prefix]
    linker = "gcc" if native else "aarch64-linux-gnu-gcc"
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "neon.rs"
        source.write_text(fixture(names))
        for level in (0, 3):
            outputs = []
            for backend in ("llvm", plugin):
                command = [compiler, "--target=aarch64-unknown-linux-gnu", "--edition=2024",
                           f"-Clinker={linker}", "-Clink-arg=-fuse-ld=bfd", f"-Copt-level={level}",
                           f"-Zcodegen-backend={backend}", source, "-o", "neon"]
                # LLVM combines scalar f16 conversions into an unselectable
                # v4f32 intrinsic in this fixture on the pinned nightly.
                if backend == "llvm" and level == 3:
                    command.append("-Cno-vectorize-slp")
                subprocess.run(command, cwd=folder, check=True, timeout=300)
                outputs.append(subprocess.check_output([*runner, "./neon"], cwd=folder, timeout=120))
            expected, actual = outputs
            if len(expected) != 512 * len(names) * 16 or len(expected) != len(actual):
                raise SystemExit("Unexpected NEON output size")
            if expected != actual:
                offset = next(i for i, pair in enumerate(zip(expected, actual)) if pair[0] != pair[1])
                row, column = divmod(offset // 16, len(names))
                start = offset & ~15
                raise SystemExit(f"O{level} {names[column][0]} input {row}: "
                                 f"{expected[start:start+16].hex()} != {actual[start:start+16].hex()}")
            print(f"O{level} {len(names)} NEON operations, 512 input sets passed")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

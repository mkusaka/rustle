"""Check Darwin AArch64 unnamed SIMD arguments using a stack-reading callee."""
from itertools import product
from pathlib import Path
import runpy
import struct
import sys

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
VALUES = [0x123456789abcdef0, 0x0102030405060708090a0b0c0d0e0f10,
          0x7ff8000012345678, 0xfffe0001111222233334444555566667,
          0x1234, 0xbead, 0x7e60, 0x8000]


def fixture(prefixes=None):
    src = ["#![feature(repr_simd,simd_ffi,f128,f16)]\n" + mixed["SOURCE"].decode() + """
#[repr(simd)] pub struct Short([f32; 2]);
#[repr(simd)] pub struct Long([f64; 2]);
impl Copy for Short {}
impl Copy for Long {}
#[repr(simd)] pub struct Mono([f128; 1]);
#[repr(transparent)] pub struct Wrapped(Mono);
#[repr(simd)] pub struct OneD([f64; 1]);
#[repr(simd)] pub struct OneS([f32; 1]);
#[repr(simd)] pub struct TwoH([f16; 2]);
impl Copy for f128 {}
impl Copy for f16 {}
#[repr(C)] pub struct One(f16);
#[repr(C)] pub struct Two(f16, f16);
#[repr(C)] pub struct Three(f16, f16, f16);
#[repr(C)] pub struct Full(f16, f16, f16, f16);
#[repr(C)] pub struct Pair(Short, Short);
#[repr(C)] pub struct Wide(Long, Long);
#[repr(C)] pub struct Quad(f128, f128);
#[repr(C)] pub struct Triple(Long, Long, Long);
#[repr(C)] pub struct Four(f128, f128, f128, f128);
#[repr(C)] pub struct Single(Short);
#[repr(C)] pub struct SingleWide(Long);
#[repr(C)] pub struct SingleQuad(f128);
#[repr(C, packed)] pub struct PackedWide(Long, Long);
#[repr(C, packed)] pub struct PackedQuad(f128, f128);
#[repr(C, align(16))] pub struct Aligned(Short, Short);
#[repr(C, align(32))] pub struct AlignedWide(Long, Long);
#[repr(C, align(32))] pub struct AlignedQuad(f128, f128);
#[repr(C, align(16))] pub struct AlignedDouble(f64, f64);
#[repr(C, align(16))] pub struct AlignedFloat(f32, f32, f32, f32);
"""]
    cases = []
    if prefixes is None:
        prefixes = product((1, 7, 8, 9), (0, 6, 7, 8, 9))
    for gp, fp in prefixes:
        sig = ",".join([f"g{i}:u64" for i in range(gp)] + [f"f{i}:f64" for i in range(fp)])
        key = f"send_{gp}_{fp}"
        tail = [("s", 8, [VALUES[0]]), ("v", 16, [VALUES[1]]),
                ("word", 8, [mixed["LAST"]]), ("d", 8, [VALUES[2]]),
                ("Pair(s,s)", 8, [VALUES[0]]*2), ("s", 8, [VALUES[0]]),
                ("Wide(v,v)", 16, [VALUES[1]]*2), ("word", 8, [mixed["LAST"]]),
                ("word", 8, [mixed["LAST"]]), ("Quad(q,q)", 16, [VALUES[3]]*2),
                ("Triple(v,v,v)", 16, [VALUES[1]]*3),
                ("Four(q,q,q,q)", 16, [VALUES[3]]*4), ("word", 8, [mixed["LAST"]])]
        word32 = int.from_bytes(struct.pack("<f", mixed["LAST"]), "little")
        # The high 23 fraction bits of d preserve the quiet NaN flag.
        floats = word32 | (0x7fc00000 << 32)
        tail.extend([("Single(s)", 8, [VALUES[0]]),
                     ("SingleWide(v)", 16, [VALUES[1]]),
                     ("SingleQuad(q)", 16, [VALUES[3]]),
                     ("PackedWide(v,v)", 16, [VALUES[1]]*2),
                     ("PackedQuad(q,q)", 16, [VALUES[3]]*2),
                     ("Aligned(s,s)", 8, [VALUES[0]]*2),
                     ("AlignedWide(v,v)", 16, [VALUES[1]]*2),
                     ("AlignedQuad(q,q)", 16, [VALUES[3]]*2),
                     ("AlignedDouble(d,d)", 8, [VALUES[2]]*2),
                     ("AlignedFloat(word as f32,d as f32,word as f32,d as f32)", 8, [floats]*2)])
        # Ignore the unused high bits in a partial stack word.
        tail.extend([("Mono([q])", 16, [VALUES[3]]), ("OneD([d])", 8, [VALUES[2]]),
                     ("Wrapped(Mono([q]))", 16, [VALUES[3]]),
                     ("OneS([word as f32])", 8, [word32]),
                     ("TwoH([h0,h1])", 8, [VALUES[4] | (VALUES[5] << 16)])])
        masks = {"OneS([word as f32])": 0xffffffff, "TwoH([h0,h1])": 0xffffffff}
        for n, ty in enumerate(("One", "Two", "Three", "Full"), 1):
            arg = ty + "(" + ",".join(f"h{i}" for i in range(n)) + ")"
            masks[arg] = (1 << (16 * n)) - 1
            tail.append((arg, 8, [sum(VALUES[i + 4] << (16 * i) for i in range(n))]))
        tail.append(("word", 8, [mixed["LAST"]]))
        args = ",".join(["word"] * gp + ["d"] * fp + [a for a, _, _ in tail])
        src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {key}(
    sink:unsafe extern "C" fn({sig}, ...)->u64,word:u64,s:Short,v:Long,d:f64,q:f128,h0:f16,h1:f16,h2:f16,h3:f16
)->u64 {{unsafe{{sink({args})}}}}
""")
        # The pinned Rust va_arg intrinsic only accepts scalar types.
        # Inspect each defined word of the incoming stack independently.
        offset = 8 * (max(gp - 8, 0) + max(fp - 8, 0))
        for arg, width, values in tail:
            # Standalone 128-bit arguments align to 16 bytes. Members
            # of unnamed homogeneous records start at the next word.
            alignment = width if arg in ("v", "Mono([q])", "Wrapped(Mono([q]))") else 8
            offset = (offset + alignment - 1) // alignment * alignment
            for value in values:
                for shift in range(0, width * 8, 64):
                    expected = (value >> shift) & ((1 << 64) - 1)
                    # ldr x0,[sp,#offset]; ret
                    code = struct.pack("<II", 0xf94003e0 | ((offset // 8) << 10), 0xd65f03c0)
                    cases.append((key, arg, offset, code, expected, masks.get(arg, -1)))
                    offset += 8
    return "\n".join(src).encode(), cases


def check(compiler, target, engine, source, cases):
    senders = mixed["compile_code"](compiler, target, engine, source)
    for name, arg, offset, code, expected, mask in cases:
        value = mixed["execute"](senders[name], code, VALUES, "u64") & mask
        if value != expected:
            raise AssertionError((target, engine, name, arg, offset, hex(value), hex(expected)))


def main(compiler, plugin):
    source, cases = fixture()
    for target in ("aarch64-apple-darwin", "aarch64-apple-ios-sim"):
        for engine in ("llvm", plugin):
            check(compiler, target, engine, source, cases)
        print(f"{target} passed {len(cases)} variadic vector stack words per backend")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

"""Check Darwin AArch64 unnamed SIMD arguments using a stack-reading callee."""
from itertools import product
from pathlib import Path
import runpy
import struct
import subprocess
import sys

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
VALUES = [0x123456789abcdef0, 0x0102030405060708090a0b0c0d0e0f10,
          0x7ff8000012345678, 0xfffe0001111222233334444555566667,
          0x1234, 0xbead, 0x7e60, 0x8000]


def fixture():
    src = ["#![feature(repr_simd,simd_ffi,f128,f16)]\n" + mixed["SOURCE"].decode() + """
#[repr(simd)] pub struct Short([f32; 2]);
#[repr(simd)] pub struct Long([f64; 2]);
impl Copy for Short {}
impl Copy for Long {}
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
"""]
    cases = []
    for gp, fp in product((1, 7, 8, 9), (0, 6, 7, 8, 9)):
        sig = ",".join([f"g{i}:u64" for i in range(gp)] + [f"f{i}:f64" for i in range(fp)])
        key = f"send_{gp}_{fp}"
        tail = [("s", 8, [VALUES[0]]), ("v", 16, [VALUES[1]]),
                ("word", 8, [mixed["LAST"]]), ("d", 8, [VALUES[2]]),
                ("Pair(s,s)", 8, [VALUES[0]]*2), ("s", 8, [VALUES[0]]),
                ("Wide(v,v)", 16, [VALUES[1]]*2), ("word", 8, [mixed["LAST"]]),
                ("word", 8, [mixed["LAST"]]), ("Quad(q,q)", 16, [VALUES[3]]*2),
                ("Triple(v,v,v)", 16, [VALUES[1]]*3),
                ("Four(q,q,q,q)", 16, [VALUES[3]]*4), ("word", 8, [mixed["LAST"]])]
        # Ignore the unused high bits in a partial stack word.
        masks = {}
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
            alignment = width if len(values) == 1 else 8
            offset = (offset + alignment - 1) // alignment * alignment
            for value in values:
                for shift in range(0, width * 8, 64):
                    expected = (value >> shift) & ((1 << 64) - 1)
                    # ldr x0,[sp,#offset]; ret
                    code = struct.pack("<II", 0xf94003e0 | ((offset // 8) << 10), 0xd65f03c0)
                    cases.append((key, arg, offset, code, expected, masks.get(arg, -1)))
                    offset += 8
    return "\n".join(src).encode(), cases


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    source, cases = fixture()
    for target in ("aarch64-apple-darwin", "aarch64-apple-ios-sim"):
        for engine in ("llvm", plugin):
            senders = mixed["compile_code"](compiler, objdump, target, engine, source)
            for name, arg, offset, code, expected, mask in cases:
                value = mixed["execute"](senders[name], code, VALUES, "u64") & mask
                if value != expected:
                    raise AssertionError((target, engine, name, arg, offset, hex(value), hex(expected)))
        print(f"{target} passed {len(cases)} variadic vector stack words per backend")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

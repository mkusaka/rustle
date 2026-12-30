"""Exercise the pinned core::arch structured NEON loads and stores under QEMU."""
from itertools import product
from pathlib import Path
import os
import subprocess
import sys
import tempfile


def fixture():
    lines = ["#![feature(stdarch_neon_f16)]", "use core::arch::aarch64::*; use std::io::Write; fn main(){unsafe{",
             "let mut out = std::io::stdout().lock();",
             "#[repr(align(16))] struct Aligned<const N:usize>([u8;N]); let input = Aligned(std::hint::black_box(core::array::from_fn::<u8, 96, _>(|i| i as u8))); let src = &input.0;"]
    cases = []
    for n, q, ty in product((2, 3, 4), ("", "q"), ("s8", "s16", "s32", "s64", "f16", "f32", "f64")):
        width = int(ty[1:])//8
        size = 16 if q else 8
        count = size*n
        lanes = size//width
        p = f"{n}{q}"
        lines.append("{ let a = src.as_ptr().add(8).cast();")
        words = [bytes(range(i, i+width)) for i in range(8, 8+count, width)]
        seq = b"".join(words)
        interleaved = b"".join(words[i*n+j] for j in range(n) for i in range(lanes))
        dup = b"".join(w*lanes for w in words[:n])
        loads = [(f"vld1{q}_{ty}_x{n}(a)", seq),
                 (f"vld{p}_{ty}(a)", interleaved),
                 (f"vld{p}_dup_{ty}(a)", dup)]
        stores = [(f"vst1{q}_{ty}_x{n}", seq),
                  (f"vst{p}_{ty}", b"".join(words[j*lanes+i] for i in range(lanes) for j in range(n)))]
        lines.append(f"let base = vld1{q}_{ty}_x{n}(a);")
        for lane in sorted({0, lanes-1}):
            patched = words.copy()
            patched[lane::lanes] = words[:n]
            loads.append((f"vld{p}_lane_{ty}::<{lane}>(a, base)", b"".join(patched)))
            stores.append((f"vst{p}_lane_{ty}::<{lane}>", b"".join(words[lane::lanes])))
        for expr, expected in loads:
            lines.append(f"let r: [u8;{count}] = core::mem::transmute({expr}); out.write_all(&r).unwrap();")
            cases.append((expr, expected))
        for func, expected in stores:
            lines.append(f"let mut buf = Aligned([255u8;80]); let dst = &mut buf.0; {func}(dst.as_mut_ptr().add(8).cast(), base);")
            lines.append("out.write_all(dst).unwrap();")
            cases.append((func, b"\xff"*8 + expected + b"\xff"*(72-len(expected))))
        lines.append("}")
    lines.append("}}")
    return "\n".join(lines).encode(), cases


def main(compiler, plugin):
    source, cases = fixture()
    guest_lib = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    with tempfile.TemporaryDirectory() as cwd:
        for backend in (plugin, "llvm"):
            for level in ("0", "3"):
                subprocess.run([compiler, "--edition=2024", "-Zcodegen-backend="+backend,
                                "--target=aarch64-unknown-linux-gnu", "-Cpanic=abort",
                                "-Clinker=aarch64-linux-gnu-gcc", "-Copt-level="+level,
                                "-o", "probe", "-"], cwd=cwd, input=source, check=True, timeout=300)
                data = subprocess.check_output(["qemu-aarch64", "-L", guest_lib, "./probe"], cwd=cwd, timeout=30)
                pos = 0
                for name, expected in cases:
                    got = data[pos:pos+len(expected)]
                    if got != expected:
                        raise AssertionError((name, got.hex(), expected.hex()))
                    pos += len(expected)
                if len(data) != pos:
                    raise AssertionError("unexpected output size")
                print("control" if backend == "llvm" else "candidate", level, len(cases), flush=True)


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

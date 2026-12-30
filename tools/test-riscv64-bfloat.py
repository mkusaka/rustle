"""Compare all bfloat16 payloads through RV64 Rust calls, C calls and callbacks."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

LIB = """#![feature(f16b)]
use core::num::f16b;
#[inline(never)]
pub fn identity(x: f16b) -> f16b { x }
#[inline(never)]
pub extern "C" fn pick(_: f16b, _: f16b, _: f16b, _: f16b, _: f16b, _: f16b, _: f16b, _: f16b, x: f16b) -> f16b { x }
#[inline(never)]
pub extern "C" fn widen(x: f16b) -> f32 { x.into() }
#[repr(C)]
pub struct Pair(pub f16b, pub f16b);
#[inline(never)]
pub extern "C" fn flip(x: Pair) -> Pair { Pair(x.1, x.0) }
#[inline(never)]
pub extern "C" fn apply(x: f16b, f: extern "C" fn(f16b) -> f16b) -> f16b { f(x) }
"""

MAIN = """#![feature(f16b)]
use core::num::f16b;
use std::hint::black_box;
use bf::{identity, pick, widen, Pair, flip, apply};
#[inline(never)]
extern "C" fn invert(x: f16b) -> f16b { f16b::from_bits(!x.to_bits()) }
fn main() {
    for bits in 0..=u16::MAX {
        let x = f16b::from_bits(black_box(bits));
        let y = f16b::from_bits(!bits);
        assert_eq!(identity(x).to_bits(), bits);
        assert_eq!(apply(x, black_box(invert)).to_bits(), !bits);
        assert_eq!(pick(y, y, y, y, y, y, y, y, x).to_bits(), bits);
        assert_eq!(widen(x).to_bits(), u32::from(bits) << 16);
        let Pair(a, b) = flip(Pair(x, y));
        assert_eq!([a.to_bits(), b.to_bits()], [!bits, bits]);
    }
}
"""


def main(compiler, plugin):
    triple = "riscv64gc-unknown-linux-gnu"
    native = f"host: {triple}" in subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    prefix = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
    runner = [] if native else ["qemu-riscv64", "-L", prefix]
    gcc = "gcc" if native else "riscv64-linux-gnu-gcc"
    flags = [compiler, "--target", triple, "--edition=2024", f"-Clinker={gcc}",
             "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1"]
    backends = {"stock": "llvm", "rustle": plugin}
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=240, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "bf.rs").write_text(LIB)
        Path(tmp, "main.rs").write_text(MAIN)
        for backend in backends.values():
            cfg = subprocess.check_output([*flags, f"-Zcodegen-backend={backend}", "--print=cfg"],
                                          text=True, **opts)
            if "target_has_reliable_f16b" in cfg.splitlines():
                raise AssertionError("unexpected RV64 reliable f16b cfg")
        for level in (0, 3):
            for label, producer in backends.items():
                rlib = f"libbf_{label}.rlib"
                subprocess.run([*flags, f"-Zcodegen-backend={producer}", f"-Copt-level={level}",
                                "--crate-type=rlib", "bf.rs", "-o", rlib], check=True, **opts)
                # The stock RV64 compiler can require __truncsfbf2 in
                # callers constructing f16b values, even from raw bits.
                # Use a Rustle caller and a provider-side callback for
                # the opposite direction. Keep the unreliable cfg off.
                subprocess.run([*flags, f"-Zcodegen-backend={plugin}", f"-Copt-level={level}",
                                "--extern", f"bf={rlib}", "main.rs", "-o", "probe"], check=True, **opts)
                subprocess.run([*runner, "./probe"], check=True, **opts)
                print(f"RV64 bfloat16 O{level}: Rustle caller, {label} library passed", flush=True)


if __name__ == "__main__":
    main(*(Path(a).resolve(strict=True) for a in sys.argv[1:]))

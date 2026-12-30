"""Exercise ordinary C and Rust AAPCS64 and RV64 tail transfers and stack reuse."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

SOURCE = """
#![no_std]
#![feature(explicit_tail_calls)]
#![allow(incomplete_features)]
use core::hint::black_box;
#[repr(C)]
pub struct Triple { x: u64, y: u64, z: u64 }
#[repr(C)]
pub struct Pair { x: f64, y: f64 }
unsafe extern "C" {
    fn c_add(x: u64, y: u64) -> u64;
    fn c_triple(x: u64, y: u64) -> Triple;
    fn c_pair(x: Pair, y: f64) -> Pair;
    fn c_ten(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64, h: u64, i: u64, j: u64) -> u64;
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn direct(x: u64, y: u64) -> u64 {
    unsafe { become c_add(y, x) }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn indirect(x: u64, y: u64) -> u64 {
    let callee = black_box(c_add as unsafe extern "C" fn(u64, u64) -> u64);
    unsafe { become callee(y, x) }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn triple(x: u64, y: u64) -> Triple {
    unsafe { become c_triple(y, x) }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pair(x: Pair, y: f64) -> Pair {
    unsafe { become c_pair(x, y) }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn swap_stack(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64,
                                    h: u64, i: u64, j: u64) -> u64 {
    unsafe { become c_ten(j, i, h, g, f, e, d, c, b, a) }
}
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn even(n: u64, sum: u64) -> u64 {
    if n == 0 { return sum }
    become odd(n.wrapping_sub(1), sum.wrapping_add(2))
}
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn odd(n: u64, sum: u64) -> u64 {
    if n == 0 { return sum }
    let callee = black_box(even as extern "C" fn(u64, u64) -> u64);
    become callee(n.wrapping_sub(1), sum.wrapping_add(3))
}
#[inline(never)]
fn rust_direct(n: u64, sum: u64) -> u64 {
    if n == 0 { return sum }
    become rust_indirect(n.wrapping_sub(1), sum.wrapping_add(1))
}
#[inline(never)]
fn rust_indirect(n: u64, sum: u64) -> u64 {
    if n == 0 { return sum }
    let callee = black_box(rust_direct as fn(u64, u64) -> u64);
    become callee(n.wrapping_sub(1), sum.wrapping_add(3))
}
#[unsafe(no_mangle)]
pub extern "C" fn rust_call(n: u64) -> u64 { rust_direct(n, 7) }
"""

CALLER = """
typedef unsigned long U;
typedef struct { U x, y, z; } Triple;
typedef struct { double x, y; } Pair;
U c_add(U x, U y) { return 2 * x + y; }
Triple c_triple(U x, U y) { return (Triple){x, y, 2 * x + y}; }
Pair c_pair(Pair p, double y) { return (Pair){p.x + y, p.y - y}; }
U c_ten(U a, U b, U c, U d, U e, U f, U g, U h, U i, U j) {
    return a == 10 && b == 9 && c == 8 && d == 7 && e == 6 && f == 5 &&
           g == 4 && h == 3 && i == 2 && j == 1;
}
extern U direct(U,U), indirect(U,U), even(U,U), odd(U,U), rust_call(U);
extern U swap_stack(U,U,U,U,U,U,U,U,U,U);
extern Triple triple(U, U);
extern Pair pair(Pair, double);
int main(void) {
    if (direct(10,16) != 42 || indirect(10,16) != 42) return 1;
    Triple t = triple(10,16);
    if (t.x != 16 || t.y != 10 || t.z != 42) return 2;
    Pair p = pair((Pair){1.25, 3.5}, 0.5);
    if (p.x != 1.75 || p.y != 3.0) return 3;
    if (!swap_stack(1,2,3,4,5,6,7,8,9,10)) return 4;
    if (even(400000, 42) != 1000042 || odd(3, 34) != 42) return 5;
    if (rust_call(400000) != 800007) return 6;
    return 0;
}
"""


MUSL_MAIN = """
unsafe extern "C" { fn check_calls() -> i32; }
fn main() { assert_eq!(unsafe { check_calls() }, 0); }
"""


def main(compiler, plugin, arch="aarch64", musl=False):
    target = {"aarch64": "aarch64-unknown-linux-gnu", "riscv64": "riscv64gc-unknown-linux-gnu"}[arch]
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = f"{arch}-linux-gnu-"
        guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}", "-L", guest_lib]
    if musl:
        target = target.removesuffix("-gnu") + "-musl"
        rustc.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
        runner = [f"qemu-{arch}"] if prefix else []
    gcc = prefix + "gcc"
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)

        def run(*args):
            return subprocess.check_output(args, cwd=work, env=dict(os.environ, LC_ALL="C"),
                                           text=True, timeout=180)

        (work / "calls.rs").write_text(SOURCE)
        if musl:
            # Use rustc's target libraries for the final link. The C file
            # contains no header or library dependencies.
            (work / "caller.c").write_text(CALLER.replace("int main(void)", "int check_calls(void)"))
            (work / "main.rs").write_text(MUSL_MAIN)
            run(gcc, "-ffreestanding", "-fPIC", "-c", "caller.c")
        else:
            (work / "caller.c").write_text(CALLER)
        for level in ("0", "3"):
            extra = []
            if (musl or arch == "aarch64") and level == "3":
                extra = ["-Zstack-protector=all", "-Apartial_stack_protector",
                         "-Zallow-partial-mitigations=stack-protector"]
            run(*rustc, "--target=" + target, "--edition=2024", "--crate-type=lib", "-Clinker=" + gcc,
                "-Ccodegen-units=1", "-Copt-level=" + level, "-Cpanic=abort", "--emit=obj", "calls.rs", *extra)
            if musl:
                run(prefix + "ar", "crs", "libcalls.a", "caller.o", "calls.o")
                run(*rustc, "--target=" + target, "--edition=2024", "-Clinker=" + gcc,
                    "-Clink-arg=-fuse-ld=bfd", "-Lnative=.", "-lstatic=calls", "main.rs", "-o", "probe")
                if "INTERP" in run(prefix + "readelf", "-lW", "probe"):
                    raise SystemExit("expected a statically linked musl executable")
            else:
                run(gcc, "-fuse-ld=bfd", "-fPIE", "-pie", "caller.c", "calls.o", "-o", "probe")
            run(*runner, "./probe")
            print(f"{target} O{level} C and Rust sibling calls, mixed returns and stack reuse passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--musl", action="store_true", help="test static musl on both AArch64 and RV64")
    args = parser.parse_args()
    for arch in (("aarch64", "riscv64") if args.musl else ("aarch64",)):
        main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), arch=arch, musl=args.musl)

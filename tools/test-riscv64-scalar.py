"""Compare RV64 scalar stdarch wrappers with the pinned compiler on QEMU."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile


SOURCE = """
#![feature(riscv_ext_intrinsics)]
use core::arch::riscv64::*;
use std::hint::black_box;
fn main() {
    for seed in [0, 1, !0u64, 1 << 63, 1 << 31, 0x1234_5678_9abc_def0] {
        let x = black_box(seed);
        let y = black_box(!seed.rotate_left(13));
        let (a, b) = (x as u32, y as u32);
        unsafe {
            println!("{:x?}", [aes64es(x, y), aes64esm(x, y), aes64ds(x, y), aes64dsm(x, y),
                               aes64im(x), aes64ks1i::<0>(x), aes64ks1i::<10>(x), aes64ks2(x, y),
                               sha512sig0(x), sha512sig1(x), sha512sum0(x), sha512sum1(x)]);
            println!("{:x?}", [sha256sig0(a), sha256sig1(a), sha256sum0(a), sha256sum1(a),
                               sm3p0(a), sm3p1(a), sm4ed::<0>(a, b), sm4ed::<1>(a, b),
                               sm4ed::<2>(a, b), sm4ed::<3>(a, b), sm4ks::<0>(a, b),
                               sm4ks::<1>(a, b), sm4ks::<2>(a, b), sm4ks::<3>(a, b)]);
        }
    }
}
"""


INVALID = """
#![feature(link_llvm_intrinsics)]
#![allow(internal_features)]
unsafe extern "llvm-intrinsic" {
    #[link_name="llvm.riscv.sm4ed"]
    fn bad(x: u32, y: u32, selector: u32) -> u32;
}
#[unsafe(no_mangle)]
pub fn broken(x: u32) -> u32 { unsafe { bad(x, x, 4) } }
"""


def main(compiler, plugin, target):
    native = "host: riscv64gc-unknown-linux-gnu" in subprocess.check_output([compiler, "-vV"], text=True)
    gcc = "gcc" if native else "riscv64-linux-gnu-gcc"
    runner = ["qemu-riscv64", "-cpu", "rv64,zknd=true,zkne=true,zknh=true,zksed=true,zksh=true"]
    flags = [compiler, "--edition=2024", "--target=" + target, "-Cpanic=abort", "-Ccodegen-units=1",
             "-Clinker=" + gcc, "-Clink-arg=-fuse-ld=bfd"]
    if target.endswith("-musl"):
        flags.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
    elif not native:
        runner += ["-L", os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))]
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=180, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "ops.rs").write_text(SOURCE)
        reference = None
        for backend in ("llvm", plugin):
            for level in (0, 3):
                for extra in ([], ["-Ctarget-feature=+zknd,+zkne,+zknh,+zksed,+zksh"]):
                    subprocess.run([*flags, f"-Zcodegen-backend={backend}", f"-Copt-level={level}",
                                    *extra, "ops.rs"], check=True, **opts)
                    actual = subprocess.check_output([*runner, "./ops"], **opts)
                    if reference is None:
                        reference = actual
                    if len(actual.splitlines()) != 12 or reference != actual:
                        raise SystemExit(f"{target} O{level} {backend} {extra}: scalar stdarch results differ")
                print(f"{target} {backend} O{level} scalar stdarch local and global passed", flush=True)


        for selector in ("4", "x"):
            Path(tmp, "invalid.rs").write_text(INVALID.replace("bad(x, x, 4)", f"bad(x, x, {selector})"))
            result = subprocess.run([*flags, f"-Zcodegen-backend={plugin}", "--emit=obj", "--crate-type=lib",
                                     "invalid.rs"], capture_output=True, text=True, **opts)
            if (result.returncode != 1 or "requires a constant byte selector in 0..=3" not in result.stderr
                    or "internal compiler error" in result.stderr):
                raise SystemExit(f"Expected invalid selector rejection: {result.stderr}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl"),
                        default="riscv64gc-unknown-linux-gnu")
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.target)

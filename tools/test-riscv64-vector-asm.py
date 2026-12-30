"""Execute explicitly enabled RISC-V vector assembly locally and globally."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile


SOURCE = """
#![cfg_attr(local, feature(riscv_target_feature))]
#[cfg(local)]
use core::arch::asm;
#[cfg(local)]
#[target_feature(enable = "EXT")]
#[inline(never)]
unsafe fn first(x: u64) -> u64 {
    let y: u64;
    unsafe {
        asm!("vsetivli zero, 1, eWIDTH, m1, ta, ma",
             "vmv.v.x v8, {x}",
             "vadd.vi v8, v8, 1",
             "vmv.x.s {y}, v8",
             x = in(reg) x, y = lateout(reg) y, out("v8") _,
             options(nomem, nostack));
    }
    y
}
#[cfg(global)]
core::arch::global_asm!(
    ".text", ".global first", "first:", "vsetivli zero, 1, eWIDTH, m1, ta, ma",
    "vmv.v.x v8, a0", "vadd.vi v8, v8, 1", "vmv.x.s a0, v8", "ret"
);
#[cfg(global)]
unsafe extern "C" { fn first(x: u64) -> u64; }

fn main() {
    for x in [0, 41, 1 << 63, 1 << 31, u64::MAX] {
        // vmv.x.s sign-extends results narrower than XLEN.
        let expected = x.wrapping_add(1) as iWIDTH as u64;
        assert_eq!(unsafe { first(core::hint::black_box(x)) }, expected);
    }
}
"""


FLOAT = """
#![cfg_attr(local, feature(riscv_target_feature))]

#[cfg(local)]
#[target_feature(enable = "EXT")]
#[inline(never)]
unsafe fn double(x: fWIDTH) -> fWIDTH {
    let y: fWIDTH;
    unsafe {
        core::arch::asm!("vsetivli zero, 1, eWIDTH, m1, ta, ma",
                         "vfmv.s.f v8, {x}",
                         "vfadd.vf v8, v8, {x}",
                         "vfmv.f.s {y}, v8",
                         x = in(freg) x, y = lateout(freg) y, out("v8") _,
                         options(nomem, nostack));
    }
    y
}
#[cfg(global)]
core::arch::global_asm!(
    ".text", ".global double", "double:", "vsetivli zero, 1, eWIDTH, m1, ta, ma",
    "vfmv.s.f v8, fa0", "vfadd.vf v8, v8, fa0", "vfmv.f.s fa0, v8", "ret"
);
#[cfg(global)]
unsafe extern "C" { fn double(x: fWIDTH) -> fWIDTH; }

fn main() {
    for x in [0.0, -0.0, 1.25, -2.5, fWIDTH::MIN_POSITIVE, fWIDTH::INFINITY] {
        assert_eq!(unsafe { double(core::hint::black_box(x)) }.to_bits(), (x + x).to_bits());
    }
}
"""


def main(compiler, plugin, target):
    native = "host: riscv64gc-unknown-linux-gnu" in subprocess.check_output([compiler, "-vV"], text=True)
    gcc = "gcc" if native else "riscv64-linux-gnu-gcc"
    runner = ["qemu-riscv64", "-cpu", "rv64,v=true,vext_spec=v1.0"]
    flags = [compiler, "--edition=2024", "--target=" + target, "-O", "-Cpanic=abort", "-Ccodegen-units=1",
             "-Clinker=" + gcc, "-Clink-arg=-fuse-ld=bfd"]
    if target.endswith("-musl"):
        flags.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
    elif not native:
        runner += ["-L", os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))]
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=180, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        for extension, width, source in (
            ("v", 64, SOURCE), ("zve64x", 64, SOURCE), ("zve32x", 32, SOURCE),
            ("zve32f", 32, FLOAT), ("zve64f", 32, FLOAT), ("zve64d", 64, FLOAT),
        ):
            Path(tmp, "vector.rs").write_text(source.replace("EXT", extension).replace("WIDTH", str(width)))
            for backend in ("llvm", plugin):
                for scope in ("local", "global"):
                    extra = ["-Ctarget-feature=+" + extension] if scope == "global" else []
                    subprocess.run([*flags, f"-Zcodegen-backend={backend}", "--cfg", scope,
                                    *extra, "vector.rs"], check=True, **opts)
                    subprocess.run([*runner, "./vector"], check=True, **opts)
            print(f"{target} {extension} local and global vector assembly passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl"),
                        default="riscv64gc-unknown-linux-gnu")
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.target)

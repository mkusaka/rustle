"""Compare enabled RV64 CPU flags, then execute cfg-selected native paths."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

TARGETS = ("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl")
MAPPED = set("b zba zbb zbc zbkb zbkx zbs zcb zfa zfh zfhmin zicond zihintntl zihintpause".split())
SOURCE = """
#![feature(riscv_ext_intrinsics)]
#[cfg(target_feature="zihintpause")]
core::arch::global_asm!(".text", ".globl hint", "hint:", "pause", "ret");
#[cfg(target_feature="zihintpause")]
unsafe extern "C" { fn hint(); }
fn main() {
    #[cfg(target_feature="zihintpause")]
    unsafe { hint(); }
    #[cfg(target_feature="zihintntl")]
    unsafe { core::arch::asm!("ntl.p1"); }
    let x = core::hint::black_box(0x0100_0200_0304_0005usize);
    #[cfg(target_feature="b")]
    let v = unsafe { core::arch::riscv64::orc_b(x) };
    #[cfg(not(target_feature="b"))]
    let v = usize::from_le_bytes(x.to_le_bytes().map(|b| if b == 0 { 0 } else { 255 }));
    assert_eq!(v, 0xff00_ff00_ffff_00ff);
    #[cfg(target_feature="zbkx")]
    unsafe {
        let out: usize;
        core::arch::asm!("xperm8 {out}, {x}, {index}", out = out(reg) out, x = in(reg) x,
                         index = in(reg) 0x0807_0605_0403_0201usize);
        assert_eq!(out, x >> 8);
    }
}
"""


def main(compiler, backend, target):
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
    base = [compiler, "--target=" + target, "-Awarnings"]

    def query(plugin, *args):
        return subprocess.check_output([*base, f"-Zcodegen-backend={plugin}", *args],
                                       text=True, env=env, timeout=60)

    def check(cpu, *extra):
        flags = ["-Ctarget-cpu=" + cpu, *extra]
        values = []
        for plugin in ("llvm", backend):
            text = query(plugin, *flags, "--print=cfg")
            values.append(set(re.findall(r'^target_feature="([^"]+)"$', text, re.M)))
        unexpected = values[1] & {"v", "zkn", "zks", "zkne", "zksed"}
        delta = (values[0] ^ values[1]) & MAPPED
        if delta or unexpected:
            raise AssertionError(f"{flags} differing flags {delta}, unsupported defaults {unexpected}")
        return flags

    table = Path(__file__).with_name("riscv64-presets.txt").read_text()
    cpus = [name for row in table.splitlines() for name in row.split(": ")[0].split()]
    listing = query(backend, "--print=target-cpus")
    actual = {line.split()[0] for line in listing.splitlines()[1:] if line.strip()} - {"native"}
    if len(cpus) != 37 or actual != set(cpus):
        raise AssertionError("Unexpected RV64 CPU list")
    for cpu in cpus:
        check(cpu)
    modes = [check("sifive-p450"), check("sifive-s76"), check("syntacore-scr7"),
             check("syntacore-scr7", "-Ctarget-feature=-zbkx"),
             check("sifive-p450", "-Ctarget-feature=-zbb,-zihintpause,-zihintntl")]
    native = "host: riscv64gc-unknown-linux-gnu" in query(backend, "-vV")
    gcc = "gcc" if native else "riscv64-linux-gnu-gcc"
    runner = ["qemu-riscv64", "-cpu", "rv64,zba=true,zbb=true,zbs=true,zbkx=true"]
    if not native and not target.endswith("-musl"):
        guest_lib = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
        runner += ["-L", guest_lib]
    if target.endswith("-musl"):
        base.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
    with tempfile.TemporaryDirectory() as temp:
        Path(temp, "cpu.rs").write_text(SOURCE)
        for flags in modes:
            for plugin in ("llvm", backend):
                subprocess.run([*base, f"-Zcodegen-backend={plugin}", *flags, "-Clinker=" + gcc,
                                "-Clink-arg=-fuse-ld=bfd", "-O", "--edition=2024", "cpu.rs"],
                               cwd=temp, env=env, check=True, timeout=120)
                subprocess.run([*runner, "./cpu"], cwd=temp, env=env, check=True, timeout=60)
    print(f"{target} {len(cpus)} CPU names, {len(MAPPED)} flags and cfg-selected code passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=TARGETS, default=TARGETS[0])
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.target)

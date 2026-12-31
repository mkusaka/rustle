"""Verify scalar floating-point CLIF leaf selection and integer archive compatibility."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

DEP = """
#![no_std]
#[unsafe(no_mangle)] pub extern "C" fn int_leaf(x: u64) -> u64 { x * 7 + 3 }
#[unsafe(no_mangle)] pub extern "C" fn fp_affine(x: f32, y: f32) -> f32 {
    -(x + 3.5) * (y - 0.25) / 2.0
}
#[unsafe(no_mangle)] pub extern "C" fn fp_norm(x: f64, y: f64, z: f64) -> f64 {
    (x - y).abs() / z + 0.5
}
#[unsafe(no_mangle)] pub extern "C" fn fp_div(x: f32, y: f32) -> f32 { x / y }
#[unsafe(no_mangle)] pub extern "C" fn fp_sign(x: f64) -> f64 { -x }
#[unsafe(no_mangle)] pub fn fp_rust(x: f32) -> f32 { -x * 0.25 }
#[unsafe(no_mangle)] pub extern "C" fn fp_cast(x: f32) -> f64 { x as f64 }
#[unsafe(no_mangle)] #[inline(never)] pub extern "C" fn fp_keep(x: f64) -> f64 { x + 1.0 }
"""
APP = """
use std::hint::black_box as b;
use dep::*;
fn main() {
    assert_eq!(int_leaf(b(5)), 38);
    assert_eq!(fp_affine(b(4.5), b(2.25)), -8.0);
    assert_eq!(fp_norm(b(-4.0), b(2.0), b(4.0)), 2.0);
    assert_eq!(fp_div(b(1.0), b(-0.0)), f32::NEG_INFINITY);
    assert_eq!(fp_div(b(-0.0), b(4.0)).to_bits(), (-0.0f32).to_bits());
    assert!(fp_div(b(0.0), b(0.0)).is_nan());
    for bits in [0, 0x8000000000000000, 1, 0x7ff8000000001234, 0xfff0000000000000] {
        assert_eq!(fp_sign(b(f64::from_bits(bits))).to_bits(), bits ^ (1 << 63));
    }
    assert_eq!(fp_rust(b(2.0)), -0.5);
    assert_eq!(fp_cast(b(1.25)), 1.25);
    assert_eq!(fp_keep(b(11.5)), 12.5);
}
"""
LEAVES = {"fp_affine", "fp_norm", "fp_div", "fp_sign", "fp_rust"}
KEEP = {"fp_cast", "fp_keep"}


def check(compiler, plugin, target, legacy=None):
    arch = target.split("-")[0].replace("riscv64gc", "riscv64")
    host = subprocess.check_output([compiler, f"-Zcodegen-backend={plugin}", "-vV"], text=True)
    musl = target.endswith("-musl")
    prefix, runner = "", []
    if f"host: {target.replace('-musl', '-gnu')}" not in host:
        prefix = arch + "-linux-gnu-"
        runner = ["qemu-" + arch]
        if not musl:
            guest = os.environ.get("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu")
            runner.extend(["-L", os.environ.get(f"QEMU_{arch.upper()}_LD_PREFIX", guest)])
    cmd = [compiler, "--edition=2024", "--target=" + target, "-Copt-level=3", "-Ccodegen-units=1",
           "-Clinker=" + prefix + "gcc", "-Clink-arg=-fuse-ld=bfd", "-Cpanic=abort"]
    if musl:
        cmd.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
    if arch == "x86_64":
        cmd.append("-Clinker-features=-lld")
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        opts = dict(cwd=work, env=dict(os.environ, LC_ALL="C", RUSTC_BOOTSTRAP="1", RUSTLE_TRACE="1"),
                    timeout=180, capture_output=True)

        def run(*args):
            result = subprocess.run(args, **opts)
            if result.returncode:
                raise RuntimeError(result.stderr.decode())
            return result

        (work / "dep.rs").write_text(DEP)
        (work / "app.rs").write_text(APP)
        run(*cmd, f"-Zcodegen-backend={plugin}", "--crate-type=rlib", "-Clinker-plugin-lto", "dep.rs")
        archive = (work / "libdep.rlib").read_bytes()
        members = run(prefix + "ar", "t", "libdep.rlib").stdout.decode().splitlines()
        member, = (m for m in members if m.endswith(".o"))
        obj = run(prefix + "ar", "p", "libdep.rlib", member).stdout
        if obj[:6] != b"\x7fELF\x02\x01" or archive.count(obj) != 1 or b".rustle.clif.v3" not in obj:
            raise SystemExit(f"{target} missing native producer or legacy integer summary")
        if b".rustle.clif.fp.v1" not in obj:
            raise SystemExit(f"{target} missing scalar FP summary section")
        (work / "dep.o").write_bytes(obj)
        run(prefix + "objcopy", "--dump-section=.rustle.clif.fp.v1=fp.bin", "dep.o", "copy.o")
        payload = (work / "fp.bin").read_bytes()
        if (not all(name.encode() + b"\0" in payload for name in LEAVES)
                or any(name.encode() + b"\0" in payload for name in KEEP | {"int_leaf"})):
            raise SystemExit(f"{target} unexpected FP summaries {payload!r}")
        consumers = [plugin] + ([legacy] if legacy else [])
        for consumer in consumers:
            for mode in ("off", "thin", "fat"):
                args = [*cmd, f"-Zcodegen-backend={consumer}", "-Clto=" + mode, "app.rs"]
                built = run(*args, "--extern=dep=libdep.rlib", "-o", "app")
                run(*runner, "./app")
                names = set(run(prefix + "nm", "--defined-only", "app").stdout.decode().split())
                imports = mode != "off" and consumer == plugin
                if (("int_leaf" in names) != (mode == "off") or not KEEP <= names
                        or LEAVES.intersection(names) != (set() if imports else LEAVES)):
                    raise SystemExit(f"{target} {mode} unexpected leaf retention: {names & (LEAVES | KEEP)}")
                for name in LEAVES:
                    marker = f"rustle-clif: imported scalar FP leaf {name}".encode()
                    if (marker in built.stderr) != imports:
                        raise SystemExit(f"{target} {mode} missing or unexpected trace for {name}")
                print(f"{target} {mode} {consumer.name} FP values and leaf selection passed", flush=True)
                if not imports:
                    continue
                # Keep the native member, symbol table and archive metadata intact.
                # An integer opcode in this typed stream must be diagnosed.
                pos = payload.index(b"fp_affine\0") + len(b"fp_affine\0") + 3
                malformed = payload[:pos] + b"\x01" + payload[pos + 1:]
                (work / "libbad.rlib").write_bytes(archive.replace(obj, obj.replace(payload, malformed)))
                bad = subprocess.run([*args, "--extern=dep=libbad.rlib", "-o", "bad"], **opts)
                if (bad.returncode != 1 or b"invalid CLIF expression" not in bad.stderr
                        or b"panicked" in bad.stderr or b"internal compiler error" in bad.stderr
                        or (work / "bad").exists()):
                    raise SystemExit(f"{target} expected typed FP rejection: {bad.stderr!r}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("targets", nargs="+")
    parser.add_argument("--legacy", type=Path)
    args = parser.parse_args()
    for target in args.targets:
        check(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), target,
              args.legacy.resolve(strict=True) if args.legacy else None)

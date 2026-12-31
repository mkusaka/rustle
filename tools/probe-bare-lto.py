"""Verify native CLIF LTO on freestanding AArch64 and RV64 targets."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

DEP = """
#![no_std]
#[unsafe(no_mangle)]
pub extern "C" fn soft_leaf(x: u64) -> u64 { x * 7 + 3 }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn soft_keep(x: u64) -> u64 { x * 2 }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn soft_double(x: f64) -> f64 { x * 1.5 }
"""
APP = """
#![no_std]
#[panic_handler]
fn halt(_: &core::panic::PanicInfo<'_>) -> ! { loop { core::hint::spin_loop() } }
#[unsafe(no_mangle)]
pub extern "C" fn run(n: u64) -> usize {
    usize::from(dep::soft_leaf(n) != 38 || dep::soft_keep(n) != 10
        || dep::soft_double(n as f64) != 7.5)
}
"""


BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0].decode()
BARE_DEP = BASE + """
#[unsafe(no_mangle)]
pub extern "C" fn soft_leaf(x: u64) -> u64 { x }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn soft_keep(x: u64) -> u64 { x }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn soft_double(x: f64) -> f64 { x }
"""
BARE_APP = """
#![feature(no_core)]
#![no_core]
extern crate dep;
#[unsafe(no_mangle)]
pub extern "C" fn run(n: u64) -> u64 { dep::soft_keep(dep::soft_leaf(n)) }
#[unsafe(no_mangle)]
pub extern "C" fn echo(_unused: f64, x: f64) -> f64 { dep::soft_double(x) }
"""
BARE_ARM = """
    mov x0, #5
    bl run
    cmp x0, #5
    b.ne fail
    mov x0, #0
    ldr x1, =0xfff8123412341234
    bl echo
    ldr x1, =0xfff8123412341234
    cmp x0, x1
    b.ne fail
    mov x0, #0
    b exit
fail: mov x0, #1
exit: mov x8, #93
    svc #0
"""
BARE_RV = """
    li a0, 5
    call run
    li a1, 5
    bne a0, a1, fail
    li a0, 0
    li a1, 0xfff8123412341234
    call echo
    li a1, 0xfff8123412341234
    bne a0, a1, fail
    li a0, 0
    j exit
fail: li a0, 1
exit: li a7, 93
    ecall
"""


def check(compiler, plugin, target, libs=None):
    arm = target.startswith("aarch64")
    im = target == "riscv64im-unknown-none-elf"
    hard = "softfloat" not in target if arm else target.startswith("riscv64gc")
    arch = "aarch64" if arm else "riscv64"
    prefix = arch + "-linux-gnu-"
    asm = [] if arm else ["-march=rv64im", "-mabi=lp64"]
    runner = ["qemu-" + arch]
    if not arm and hard:
        asm = ["-march=rv64gc", "-mabi=lp64d"]
    elif not arm:
        runner += ["-cpu", "sifive-e51" + (",a=false,c=false" if im else "")]
    entry = ("mov x0, #5; bl run; mov x8, #93; svc #0" if arm else
             "li a0, 5; call run; li a7, 93; ecall")
    cmd = [compiler, "--target=" + target, f"-Zcodegen-backend={plugin}", "--edition=2024",
           "-Cpanic=abort", "-Copt-level=3", "-Ccodegen-units=1"]
    required = {"soft_keep", "soft_double"}
    if libs:
        for crate in ("core", "compiler_builtins"):
            path, = libs.rglob(f"lib{crate}-*.rlib")
            cmd.append(f"-Ldependency={path.parent}")
            for file in (path, path.with_suffix(".rmeta")):
                if file.exists():
                    cmd.extend(["--extern", f"{crate}={file}"])
        required.add("__muldf3")
    else:
        entry = BARE_ARM if arm else BARE_RV
        if arm and hard:
            entry = entry.replace("bl echo", "fmov d0, xzr; fmov d1, x1; mov x1, #0; bl echo; fmov x0, d0")
        elif hard:
            entry = entry.replace("call echo", "fmv.d.x fa0, zero; fmv.d.x fa1, a1; li a1, 0; call echo; fmv.x.d a0, fa0")
    with tempfile.TemporaryDirectory() as folder:
        opts = dict(cwd=folder, env=dict(os.environ, RUSTC_BOOTSTRAP="1", RUSTLE_TRACE="1"),
                    capture_output=True, timeout=180)

        def run(*args, **kwargs):
            result = subprocess.run(args, **opts, **kwargs)
            if result.returncode:
                raise RuntimeError(f"{args[0]} exited {result.returncode}: {result.stderr.decode()}")
            return result.stdout

        root = Path(folder)
        (root / "dep.rs").write_text(DEP if libs else BARE_DEP)
        (root / "app.rs").write_text("#![no_main]\n" + (APP if libs else BARE_APP))
        run(prefix + "as", *asm, "-o", "entry.o", "-",
            input=f".text\n.globl _start\n_start: {entry}\n".encode())
        run(*cmd, "--crate-type=rlib", "-Clinker-plugin-lto", "dep.rs")
        archive = (root / "libdep.rlib").read_bytes()
        members = run(prefix + "ar", "t", "libdep.rlib").decode().splitlines()
        member, = (m for m in members if m.endswith(".o"))
        obj = run(prefix + "ar", "p", "libdep.rlib", member)
        machine = 183 if arm else 243
        if (obj[:6] != b"\x7fELF\x02\x01" or obj[18:20] != machine.to_bytes(2, "little")
                or b".rustle.clif.v3" not in obj or archive.count(obj) != 1
                or (not arm and obj[48] & 15 != (5 if hard else int(not im)))):
            raise RuntimeError(f"{target} expected one native CLIF producer object")
        invalid = {"machine": obj[:18] + b"\x3e\x00" + obj[20:]}
        if not arm:
            for name, bit in [("float-abi", 4), ("rve", 8)] + ([("rvc", 1)] if im else []):
                invalid[name] = obj[:48] + bytes([obj[48] ^ bit]) + obj[49:]
        for mode in ("off", "thin", "fat"):
            flags = [*cmd, "-Clto=" + mode, "--crate-type=bin", "app.rs",
                     "-Clinker=" + prefix + "ld", "-Clinker-flavor=ld",
                     "-Crelocation-model=static", "-Clink-arg=-static", "-Clink-arg=entry.o", "-Clink-arg=--no-relax"]
            built = subprocess.run([*flags, "--extern=dep=libdep.rlib", "-o", "probe"], **opts)
            if built.returncode:
                raise RuntimeError(built.stderr.decode())
            traced = b"rustle-clif: inlined a CLIF LTO leaf" in built.stderr
            if traced != (mode != "off"):
                raise RuntimeError(f"{target} {mode}: wrong import trace: {built.stderr.decode()}")
            image = (root / "probe").read_bytes()
            if image[:6] != b"\x7fELF\x02\x01" or b".interp\x00" in image:
                raise RuntimeError(f"{target} {mode} expected a freestanding ELF executable")
            run(*runner, "./probe")
            names = run(prefix + "nm", "--defined-only", "probe").decode().split()
            if (("soft_leaf" in names) != (mode == "off")
                    or not required.issubset(names)):
                raise RuntimeError(f"{target} {mode} unexpected retained symbols: {names[:40]}")
            print(f"{target} {mode} native execution and CLIF leaf selection passed", flush=True)
            if mode == "off":
                continue
            for name, bad in invalid.items():
                (root / "libinvalid.rlib").write_bytes(archive.replace(obj, bad))
                failed = subprocess.run([*flags, "--extern=dep=libinvalid.rlib", "-o", "wrong"], **opts)
                if (failed.returncode != 1 or (root / "wrong").exists()
                        or b"ELF64 objects for the selected target" not in failed.stderr
                        or b"internal compiler error" in failed.stderr or b"panicked" in failed.stderr):
                    raise RuntimeError(f"{target} {mode} expected {name} rejection: {failed.stderr}")
            print(f"{target} {mode} rejected {', '.join(invalid)}", flush=True)


if __name__ == "__main__":
    compiler, plugin, target, *libs = sys.argv[1:]
    if target == "--all" and libs:
        raise SystemExit("Use one target at a time with a local runtime directory")
    targets = (runpy.run_path(str(Path(__file__).with_name("probe-bare-asm.py")))["TARGETS"]
               if target == "--all" else [target])
    for triple in targets:
        check(Path(compiler).resolve(strict=True), Path(plugin).resolve(strict=True),
              triple, Path(libs[0]).resolve(strict=True) if libs else None)

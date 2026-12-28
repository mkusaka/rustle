#!/usr/bin/env python3
"""Exercise inline, naked and global assembly symbol linkage across Cargo crates."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
environment = runpy.run_path(str(ROOT / "tools/check-portable-edits.py"))["environment"]

LIB = r"""
use std::arch::{asm, global_asm, naked_asm};

extern "C" fn plain(x: u32) -> u32 { x + 1 }
#[inline(always)]
extern "C" fn private(x: u32) -> u32 { x + 2 }
#[inline(always)]
pub extern "C" fn shared(x: u32) -> u32 { x + 3 }
#[unsafe(export_name = "helper=extra")]
static EXTRA: u32 = 4;

#[unsafe(export_name = "helper-export=entry")]
pub extern "C" fn helper_export(mut x: u32) -> u32 {
    unsafe { asm!("add {0:e}, 5", inout(reg) x, options(nostack)); }
    x
}

trait Operation { extern "C" fn apply(x: u32) -> u32; }
struct AddSix;
impl Operation for AddSix {
    #[inline(never)]
    extern "C" fn apply(x: u32) -> u32 { x + 6 }
}

#[inline(never)]
fn generic<T: Operation>() -> extern "C" fn(u32) -> u32 {
    let callback;
    unsafe { asm!("lea {}, [rip + {}]", out(reg) callback, sym T::apply) }
    callback
}

global_asm!(
    ".text",
    ".globl via_plain",
    "via_plain: jmp {plain}",
    ".globl via_inline",
    "via_inline: jmp {private}",
    ".globl via_shared",
    "via_shared: jmp {shared}",
    plain = sym plain, private = sym private, shared = sym shared,
);
unsafe extern "C" {
    fn via_plain(x: u32) -> u32;
    fn via_inline(x: u32) -> u32;
    fn via_shared(x: u32) -> u32;
    fn absent_provider();
}

#[unsafe(naked)]
extern "C" fn naked(x: u32) -> u32 {
    naked_asm!("jmp {}", sym private)
}

// The linker must not need an unused native dependency.
#[allow(dead_code)]
fn unused() { unsafe { absent_provider() } }

#[inline(never)]
pub fn exercise(x: u32) -> [u32; 6] {
    let callback: extern "C" fn(u32) -> u32;
    let extra: u32;
    let generic_callback = generic::<AddSix>();
    assert_eq!(generic_callback(x), x + 6);
    // All tail jumps preserve the exact C signature. The address computations
    // only access a function entry and the aligned, immutable u32 above.
    unsafe {
        asm!("lea {}, [rip + {}]", out(reg) callback, sym private);
        asm!("mov {0:e}, dword ptr [rip + {1}]", out(reg) extra, sym EXTRA);
        [via_plain(x), via_inline(x), naked(x), callback(x), via_shared(x), extra]
    }
}
"""
APP = r"""
std::arch::global_asm!(".text", ".globl via_dep", "via_dep: jmp {}", sym helper::shared);
unsafe extern "C" { fn via_dep(x: u32) -> u32; }

fn main() {
    let x = std::hint::black_box(39);
    // A wrapper would give the right result but the wrong exported address.
    let callback: extern "C" fn(u32) -> u32;
    unsafe {
        std::arch::asm!("lea {}, [rip + {}]", out(reg) callback, sym helper::helper_export);
    }
    assert!(std::ptr::fn_addr_eq(callback, helper::helper_export as extern "C" fn(u32) -> u32));
    assert_eq!(callback(x), x + 5);
    assert_eq!(helper::exercise(x), [40, 41, 41, 41, 42, 4]);
    // via_dep tail-jumps to helper::shared with the same calling convention.
    println!("{}", unsafe { via_dep(x) });
}
"""


def project(root):
    for folder, name, source, filename in (
        (root / "helper", "helper", LIB, "lib.rs"),
        (root, "asm_probe", APP, "main.rs"),
    ):
        (folder / "src").mkdir(parents=True)
        manifest = f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2024"\n'
        if folder == root:
            manifest += '[dependencies]\nhelper={path="helper"}\n'
        (folder / "Cargo.toml").write_text(manifest)
        (folder / "src" / filename).write_text(source)


def fingerprint(root):
    return {file.relative_to(root): hashlib.sha256(file.read_bytes()).digest()
            for file in root.rglob("*") if file.is_file() and "target" not in file.relative_to(root).parts}


def alias_collisions(host, env):
    # Obtain a real CGU prefix instead of depending on a rustc crate hash.
    # Reserve its first two aliases on opposite sides of the ELF merge.
    source = r"""
#![no_std]
#[inline(always)]
extern "C" fn add(x: u32) -> u32 { x.wrapping_add(7) }
core::arch::global_asm!(".text", ".globl probe", "probe: jmp {}", sym add);
"""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)

        def run(*args):
            return subprocess.run(args, cwd=root, env=env, check=True, timeout=60,
                                  text=True, stdout=subprocess.PIPE).stdout

        def compile_symbols():
            run(host / "bin/rustc", "--edition=2024", "--crate-type=rlib", "--emit=obj",
                "-Cpanic=abort", "-Ccodegen-units=1", "-Cincremental=cache",
                "-Copt-level=3", "alias.rs", "-o", "alias.o")
            return {line.split()[-1] for line in run("nm", "-g", "--defined-only",
                                                     "alias.o").splitlines()}

        (root / "alias.rs").write_text(source)
        alias, = [name for name in compile_symbols() if name.startswith("__rustle_asm_")]
        prefix = alias.removesuffix("_0")
        (root / "alias.rs").write_text(source + f"""
#[unsafe(export_name = "{prefix}_0")]
pub extern "C" fn reserved() -> u32 {{ 17 }}
core::arch::global_asm!(".text", ".globl {prefix}_1", "{prefix}_1: ret");
""")
        expected = {f"{prefix}_{i}" for i in range(3)}
        for _ in range(2):
            if not expected.issubset(compile_symbols()):
                raise SystemExit("Missing assembly alias or user definition")
            (root / "main.c").write_text(
                "extern unsigned probe(unsigned); int main(void) { return probe(35) != 42; }")
            run("gcc", "main.c", "alias.o", "-o", "probe")
            run(root / "probe")


def local_assembly(host, env):
    # Local assembly definitions and same-CGU Rust imports must bind to
    # each other, never to external definitions of the same name.
    source = r"""
#![no_std]
core::arch::global_asm!(
    ".text", ".byte 0x90", ".local increment", ".type increment,@function",
    "increment: lea eax, [rdi + 1]", "ret",
    ".section .rodata", ".long 99", ".local step", ".type step,@object",
    "step: .long 6",
);
unsafe extern "C" { fn increment(x: u32) -> u32; static step: u32; }
#[unsafe(no_mangle)]
pub extern "C" fn apply(x: u32) -> u32 {
    unsafe { increment(x).wrapping_add(step) }
}
"""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "local.rs").write_text(source)
        (root / "main.c").write_text(
            "unsigned increment(unsigned x) { return x; } const unsigned step = 0; "
            "extern unsigned apply(unsigned); int main(void) { return apply(35) != 42; }")
        for opt in ("0", "3"):
            subprocess.run([host / "bin/rustc", "--edition=2024", "--crate-type=rlib", "--emit=obj",
                            "-Cpanic=abort", "-Ccodegen-units=1", "-Copt-level=" + opt,
                            "local.rs", "-o", "local.o"], cwd=root, env=env, check=True, timeout=60)
            subprocess.run(["gcc", "main.c", "local.o", "-o", "probe"],
                           cwd=root, env=env, check=True, timeout=60)
            subprocess.run([root / "probe"], cwd=root, env=env, check=True, timeout=10)


def check(host, product):
    env = environment(host, product, False)
    env.update(CARGO_PROFILE_DEV_CODEGEN_UNITS="2", CARGO_PROFILE_RELEASE_CODEGEN_UNITS="2",
               CARGO_INCREMENTAL="0")
    alias_collisions(host, env)
    local_assembly(host, env)
    cargo = host / "bin/cargo"
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        project(root)
        subprocess.run([cargo, "generate-lockfile", "--offline"], cwd=root, env=env,
                       check=True, capture_output=True, timeout=60)
        original = fingerprint(root)
        failed = []
        for profile in ("dev", "release"):
            proc = subprocess.run(
                [cargo, "rustle", "run", "--offline", "--locked", "--profile", profile],
                cwd=root, env=env, text=True, capture_output=True, timeout=300)
            traces = [json.loads(line[8:]) for line in proc.stderr.splitlines()
                      if line.startswith("rustle: {")]
            if (proc.returncode or proc.stdout != "42\n" or len(traces) < 2 or
                    any(t["backend"] != "cranelift" or t["llvm"] or t["llvm_items"] for t in traces)):
                if not env.get("CI"):
                    print(proc.stderr[-2500:])
                failed.append(profile)
            else:
                print(f"{profile} assembly linkage passed", flush=True)
            if fingerprint(root) != original:
                raise SystemExit("Cargo changed the test project")
        if failed:
            raise SystemExit(f"Assembly linkage failed for {', '.join(failed)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    args = parser.parse_args()
    check(args.host.resolve(strict=True), args.portable.resolve(strict=True))

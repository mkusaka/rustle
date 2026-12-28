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
static EXTRA: u32 = 4;

#[unsafe(no_mangle)]
pub extern "C" fn helper_export(x: u32) -> u32 { x + 5 }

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


def check(host, product):
    env = environment(host, product, False)
    env.update(CARGO_PROFILE_DEV_CODEGEN_UNITS="2", CARGO_PROFILE_RELEASE_CODEGEN_UNITS="2",
               CARGO_INCREMENTAL="0")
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

#!/usr/bin/env python3
"""Check per-symbol visibility in standalone ELF objects and linked DSOs."""
import argparse
import ctypes
import os
from pathlib import Path
import subprocess
import tempfile

LIB = """#![no_std]
#![feature(linkage)]
static mut RUSTLE_PRIVATE: u32 = 42;
#[inline(never)]
fn rustle_local_fn() -> u32 { unsafe { RUSTLE_PRIVATE } }
#[inline(never)]
pub fn rustle_vis_func() -> u32 { rustle_local_fn() }
#[linkage = "weak"]
pub fn rustle_weak_fn() -> u32 { 5 }
#[linkage = "weak"]
pub static RUSTLE_WEAK_DATA: u32 = 17;
pub static RUSTLE_VIS_DATA: u32 = 9;
#[unsafe(no_mangle)]
pub extern "C" fn c_api() -> u32 { rustle_vis_func() }
#[unsafe(no_mangle)]
pub static C_API_DATA: u32 = 13;
"""


def inspect(obj, mode):
    visibility = "DEFAULT" if mode == "interposable" else mode.upper()
    table = subprocess.check_output(["readelf", "-Ws", obj], text=True)
    dso = obj.with_suffix(".so")
    subprocess.run(["gcc", "-shared", "-Wl,-z,defs", obj, "-o", dso], check=True)
    library = ctypes.CDLL(str(dso))
    # Private functions are internalized by rustc with a single CGU.
    # A private static can also use a hidden global in Cranelift.
    for marker, kind, expected in (
        ("rustle_vis_func", "FUNC", visibility), ("RUSTLE_VIS_DATA", "OBJECT", visibility),
        ("c_api", "FUNC", "DEFAULT"), ("C_API_DATA", "OBJECT", "DEFAULT"),
        ("rustle_weak_fn", "FUNC", "WEAK"), ("RUSTLE_WEAK_DATA", "OBJECT", "WEAK"),
        ("rustle_local_fn", "FUNC", "LOCAL"), ("RUSTLE_PRIVATE", "OBJECT", "PRIVATE"),
    ):
        rows = [line.split() for line in table.splitlines() if marker in line
                and len(line.split()) == 8 and line.split()[3] == kind]
        if len(rows) != 1 or rows[0][6] == "UND":
            raise SystemExit(f"missing unique {mode} definition for {marker}")
        binding, vis = rows[0][4:6]
        if expected == "PRIVATE":
            valid = binding == "LOCAL" or vis == "HIDDEN"
        elif expected in ("LOCAL", "WEAK"):
            valid = binding == expected and vis == "DEFAULT"
        else:
            valid = binding == "GLOBAL" and vis == expected
        if not valid:
            raise SystemExit(f"wrong {mode} binding or visibility for {marker}: {binding} {vis}")
        exported = hasattr(library, rows[0][-1])
        if exported != (expected not in ("HIDDEN", "LOCAL", "PRIVATE")):
            raise SystemExit(f"wrong {mode} dynamic export for {marker}")
    if library.c_api() != 42 or ctypes.c_uint32.in_dll(library, "C_API_DATA").value != 13:
        raise SystemExit(f"wrong {mode} linked result")


def check(compiler, backend):
    cmd = [compiler.resolve(strict=True)]
    if backend:
        cmd.append(f"-Zcodegen-backend={backend.resolve(strict=True)}")
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")
    with tempfile.TemporaryDirectory() as folder:
        for mode in ("protected", "hidden", "interposable"):
            obj = Path(folder) / f"{mode}.o"
            subprocess.run([*cmd, "--edition=2024", "--crate-type=lib", "--emit=obj",
                            "-Ccodegen-units=1", "-Crelocation-model=pic", "-Cpanic=abort",
                            f"-Zdefault-visibility={mode}", "-o", obj, "-"],
                           cwd=folder, env=env, input=LIB, text=True, check=True, timeout=120)
            inspect(obj, mode)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rustc", type=Path)
    parser.add_argument("backend", type=Path, nargs="?", help="omit for the compiler's default backend")
    args = parser.parse_args()
    check(args.rustc, args.backend)

"""Check verbatim ELF names in Rust, assembly and foreign function tables."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile


# pulp 0.22.3 generates a global_asm! block and a table of foreign pointers
# with SOH-prefixed link names. Also cover sym references in both directions.
SOURCE = r'''
#![feature(abi_vectorcall)]
use std::arch::{asm, global_asm};

unsafe extern "C" {
    #[link_name = "\x01exact_add"] fn add(value: i32) -> i32;
    #[link_name = "\x01exact_data"] static DATA: i32;
    fn nested(value: i32) -> i32;
}
unsafe extern "vectorcall" {
    #[link_name = "\x01exact_vec"] fn vector() -> i32;
}

#[unsafe(export_name = "\x01exact_rust")]
pub extern "C" fn from_rust(x: i32) -> i32 { x * 2 }

global_asm!(
    ".text",
    ".global exact_add",
    "exact_add:",
    "add edi, dword ptr [rip + {data}]",
    "jmp {rust}",
    ".global exact_vec",
    "exact_vec:",
    "mov eax, 31",
    "ret",
    ".global nested",
    "nested:",
    "jmp {add}",
    ".pushsection .rodata",
    ".p2align 2",
    ".global exact_data",
    "exact_data: .long 11",
    ".popsection",
    data = sym DATA,
    rust = sym from_rust,
    add = sym add,
);

static TABLE: [unsafe extern "C" fn(i32) -> i32; 2] = [add, nested];

fn main() {
    unsafe {
        for function in std::hint::black_box(&TABLE) {
            assert_eq!(function(10), 42);
        }
        assert_eq!(DATA, 11);
        assert_eq!(vector(), 31);
        let p: *const i32;
        asm!("lea {}, [rip + {data}]", out(reg) p, data = sym DATA);
        assert_eq!(p, &raw const DATA);
    }
}
'''

# Stripping all markers instead of just the first changes the external ABI.
RAW = r'''
unsafe extern "C" {
    #[link_name = "\x01\x01double_marker"] static VALUE: i32;
}
#[unsafe(no_mangle)]
pub fn pointer() -> *const i32 { &raw const VALUE }
'''


def main(compiler, backend):
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cdebuginfo=0",
           "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-"]
    with tempfile.TemporaryDirectory() as folder:
        def build(source, *args):
            subprocess.run([*cmd, *args], cwd=folder, env=env, text=True, check=True,
                           input=source, timeout=120)

        for level in ("0", "3"):
            build(SOURCE, "-Copt-level=" + level, "-Ccodegen-units=4", "-o", "symbols")
            subprocess.run(["./symbols"], cwd=folder, env=env, check=True, timeout=30)

        build(RAW, "--crate-type=lib", "--emit=obj", "-o", "raw.o")
        names = subprocess.check_output(["nm", "-u", "raw.o"], cwd=folder)
        if b"\x01double_marker" not in names.split():
            raise SystemExit("expected exactly one remaining SOH in the raw ELF name")


if __name__ == "__main__":
    main(*sys.argv[1:])

"""Verify GNU custom code sections through relocation, assembly and execution."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")

with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.run(args, cwd=tmp, env=env, check=True, timeout=120,
                              text=True, stdout=subprocess.PIPE).stdout

    Path(tmp, "custom.rs").write_text("""
#![no_std]
#![allow(improper_ctypes_definitions)]
#![feature(patchable_function_entry, rustc_attrs, fn_align)]
#![allow(internal_features)]
use core::arch::{asm, x86_64::__m256i};
unsafe extern "C" { fn plus(x: u64) -> u64; }
#[unsafe(no_mangle)]
#[unsafe(link_section = "scalar_code")]
pub unsafe extern "C" fn first(x: u64) -> u64 { unsafe { plus(x) } }
#[unsafe(no_mangle)]
#[unsafe(link_section = "scalar_code")]
#[rustc_align(128)]
pub extern "C" fn second(x: u64) -> u64 { x ^ 2 }
#[unsafe(no_mangle)]
#[unsafe(link_section = ".fast.simd")]
#[rustc_align(256)]
#[patchable_function_entry(prefix_nops = 3, entry_nops = 5, section = "wide_records")]
#[target_feature(enable = "avx2")]
pub unsafe extern "C" fn wide(mut x: __m256i) -> __m256i {
    unsafe { asm!("vpaddq {0}, {0}, {0}", inout(ymm_reg) x); }
    x
}
#[unsafe(no_mangle)]
pub extern "C" fn ordinary(x: u64) -> u64 { x ^ 4 }
""")
    Path(tmp, "caller.c").write_text("""
typedef long vec __attribute__((vector_size(32)));
extern vec wide(vec);
extern unsigned long first(unsigned long), second(unsigned long), ordinary(unsigned long);
unsigned long plus(unsigned long x) { return x + 1; }
__attribute__((target("avx2"))) static int vector_test(void) {
    vec result = wide((vec){1, 2, 3, 4});
    return result[0] != 2 || result[1] != 4 || result[2] != 6 || result[3] != 8;
}
int main(void) {
    return first(41) != 42 || second(40) != 42 || ordinary(46) != 42 ||
           (__builtin_cpu_supports("avx2") && vector_test());
}
""")
    for sections, level in (("yes", "0"), ("no", "3")):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
            "-Ccodegen-units=1", "-Copt-level=" + level, "-Cpanic=abort",
            "-Zfunction-sections=" + sections, "-Zpatchable-function-entry=7,1",
            "--emit=obj,asm", "custom.rs")
        run("as", "--fatal-warnings", "custom.s", "-o", "roundtrip.o")
        for obj in ("custom.o", "roundtrip.o"):
            run("gcc", "-fuse-ld=bfd", "-Wl,--gc-sections", "caller.c", obj, "-o", "probe")
            run("./probe")
            funcs = {fields[-1]: (fields[-3], int(fields[0], 16))
                     for line in run("objdump", "-t", "probe").splitlines()
                     if len(fields := line.split()) >= 6 and fields[2] == "F"}
            for name, expected in (("first", "scalar_code"), ("second", "scalar_code"),
                                   ("wide", ".fast.simd"), ("ordinary", ".text")):
                if funcs[name][0] != expected:
                    raise SystemExit(f"Incorrect section for {name} from {obj}")
            if funcs["second"][1] % 128 or funcs["wide"][1] % 256:
                raise SystemExit(f"Misaligned scalar or vector public entry in {obj}")
            run("objcopy", "--dump-section", "wide_records=table", "--dump-section",
                ".fast.simd=code", "probe")
            start = funcs["wide"][1] - 3
            if Path(tmp, "table").read_bytes() != start.to_bytes(8, "little"):
                raise SystemExit("Expected a single patch record at the public vector ABI entry")
            base = int(next(line.split()[3] for line in run("objdump", "-h", "probe").splitlines()
                            if len(line.split()) > 3 and line.split()[1] == ".fast.simd"), 16)
            if Path(tmp, "code").read_bytes()[start - base:start - base + 8] != b"\x90" * 8:
                raise SystemExit("Incorrect prefix or entry padding at the vector ABI wrapper")

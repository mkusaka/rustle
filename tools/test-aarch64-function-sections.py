"""Exercise AArch64 #[link_section] alongside aligned and patchable entry points."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = """
#![no_std]
#![feature(patchable_function_entry, rustc_attrs, fn_align)]
#![allow(internal_features)]
unsafe extern "C" { fn plus(x: u64) -> u64; }
#[unsafe(no_mangle)]
#[unsafe(link_section = "scalar_code")]
pub unsafe extern "C" fn first(x: u64) -> u64 { unsafe { plus(x) } }
#[unsafe(no_mangle)]
#[unsafe(link_section = "scalar_code")]
#[rustc_align(128)]
pub extern "C" fn second(x: u64) -> u64 { x ^ 2 }
#[unsafe(no_mangle)]
#[unsafe(link_section = ".fast.arithmetic")]
#[rustc_align(256)]
#[patchable_function_entry(prefix_nops = 3, entry_nops = 5, section = "fast_records")]
pub extern "C" fn fast(x: u64) -> u64 { x ^ 3 }
#[unsafe(no_mangle)]
pub extern "C" fn ordinary(x: u64) -> u64 { x ^ 4 }
"""

CALLER = """
extern unsigned long first(unsigned long), second(unsigned long), fast(unsigned long), ordinary(unsigned long);
unsigned long plus(unsigned long x) { return x + 1; }
int main(void) {
    return first(41) != 42 || second(40) != 42 || fast(41) != 42 || ordinary(46) != 42;
}
"""


def main(compiler, plugin):
    target = "aarch64-unknown-linux-gnu"
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    if "(rustle-aarch64-pfe-v1)" not in report:
        raise SystemExit("Expected the staged ARM64 patchable function entry backend")
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = "aarch64-linux-gnu-"
        guest_lib = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
        runner = ["qemu-aarch64", "-L", guest_lib]
    gcc = prefix + "gcc"
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)

        def run(*args):
            return subprocess.check_output(args, cwd=work, env=dict(os.environ, LC_ALL="C"),
                                           text=True, timeout=180)

        (work / "custom.rs").write_text(SOURCE)
        (work / "caller.c").write_text(CALLER)
        for sections, level in (("yes", "0"), ("no", "3")):
            run(*rustc, "--target=" + target, "--edition=2024", "--crate-type=lib", "-Clinker=" + gcc,
                "-Ccodegen-units=1", "-Copt-level=" + level, "-Cpanic=abort",
                "-Zfunction-sections=" + sections, "-Zpatchable-function-entry=7,1",
                "--emit=obj", "custom.rs")
            run(gcc, "-fuse-ld=bfd", "-no-pie", "-Wl,--gc-sections", "caller.c", "custom.o", "-o", "probe")
            run(*runner, "./probe")
            funcs = {fields[-1]: (fields[-3], int(fields[0], 16))
                     for line in run(prefix + "objdump", "-t", "probe").splitlines()
                     if len(fields := line.split()) >= 6 and fields[2] == "F"}
            for name, expected in (("first", "scalar_code"), ("second", "scalar_code"),
                                   ("fast", ".fast.arithmetic"), ("ordinary", ".text")):
                if funcs[name][0] != expected:
                    raise SystemExit(f"Incorrect ARM64 section for {name}: {funcs[name][0]}")
            if funcs["second"][1] % 128 or funcs["fast"][1] % 256:
                raise SystemExit("Misaligned ARM64 entry in a custom section")
            run(prefix + "objcopy", "--dump-section", "fast_records=table", "--dump-section",
                ".fast.arithmetic=code", "probe")
            start = funcs["fast"][1] - 3 * 4
            if (work / "table").read_bytes() != start.to_bytes(8, "little"):
                raise SystemExit("Expected a patch record pointing to the first ARM64 NOP")
            base = int(next(row.split()[3] for row in run(prefix + "objdump", "-h", "probe").splitlines()
                            if len(row.split()) > 3 and row.split()[1] == ".fast.arithmetic"), 16)
            if (work / "code").read_bytes()[start - base:start - base + 32] != (0xd503201f).to_bytes(4, "little") * 8:
                raise SystemExit("Missing ARM64 NOPs in a custom section")
    print("AArch64 custom and shared function sections, relocations, alignment and patch records passed")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

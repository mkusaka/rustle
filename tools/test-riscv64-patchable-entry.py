"""Check RV64 GNU/Linux patch entries with GC, custom sections and unwinding."""
import os
from pathlib import Path
import re
import runpy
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
#[patchable_function_entry(entry_nops = 0)]
#[rustc_align(128)]
pub extern "C" fn second(x: u64) -> u64 { x ^ 2 }
#[unsafe(no_mangle)]
#[unsafe(link_section = ".fast.arithmetic")]
#[rustc_align(256)]
#[patchable_function_entry(prefix_nops = 3, entry_nops = 5, section = "fast_records")]
pub extern "C" fn fast(x: u64) -> u64 { x ^ 3 }
#[unsafe(no_mangle)]
#[patchable_function_entry(prefix_nops = 1, entry_nops = 0, section = "start_records")]
pub extern "C" fn ordinary(x: u64) -> u64 { x ^ 4 }
#[unsafe(no_mangle)]
pub extern "C" fn discarded() {}
"""

CALLER = """
extern unsigned long first(unsigned long), second(unsigned long), fast(unsigned long), ordinary(unsigned long);
unsigned long plus(unsigned long x) { return x + 1; }
int main(void) {
    return first(41) != 42 || second(40) != 42 || fast(41) != 42 || ordinary(46) != 42;
}
"""


def main(compiler, plugin):
    target = "riscv64gc-unknown-linux-gnu"
    native = f"host: {target}" in subprocess.check_output([compiler, "-vV"], text=True)
    prefix = "" if native else "riscv64-linux-gnu-"
    root = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
    runner = [] if native else ["qemu-riscv64", "-L", root]
    gcc = prefix + "gcc"
    flags = [compiler, "--target", target, "--edition=2024", "-Ccodegen-units=1",
             f"-Clinker={gcc}", "-Clink-arg=-fuse-ld=bfd"]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "pad.rs").write_text(SOURCE)
        (work / "call.c").write_text(CALLER)
        unwind = runpy.run_path(str(Path(__file__).with_name("test-aarch64-patchable-entry.py")))["UNWIND"]
        (work / "unwind.rs").write_text(unwind)

        def run(*args):
            return subprocess.check_output(args, cwd=work, timeout=120, text=True,
                                           env=dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C"))

        def section(name):
            data = work / "bytes"
            data.unlink(missing_ok=True)
            run(prefix + "objcopy", "--dump-section", name + "=bytes", "probe")
            return data.read_bytes()

        for label, backend in (("LLVM", "llvm"), ("Rustle", plugin)):
            for opt, sections, feature, nop in (
                (0, "yes", "+c", bytes.fromhex("0100")),
                (3, "no", "-c,-zca", bytes.fromhex("13000000")),
            ):
                width = len(nop)
                command = [*flags, f"-Zcodegen-backend={backend}", f"-Copt-level={opt}",
                           f"-Ctarget-feature={feature}", "-Zpatchable-function-entry=7,2,default_records"]
                # Test GC with separate function sections. When Rust functions
                # share .text, their link-order records stay with the section.
                run(*command, f"-Zfunction-sections={sections}", "-Cforce-unwind-tables=yes",
                    "-Cpanic=abort", "--crate-type=lib", "--emit=obj=pad.o", "pad.rs")
                run(gcc, "-fuse-ld=bfd", "-no-pie", "-Wl,--gc-sections", "call.c", "pad.o", "-o", "probe")
                run(*runner, "./probe")
                symbols = {row[-1]: (row[-3], int(row[0], 16))
                           for line in run(prefix + "objdump", "-t", "probe").splitlines()
                           if len(row := line.split()) >= 6 and row[2] == "F"}
                bases = {row[1]: int(row[3], 16)
                         for line in run(prefix + "objdump", "-h", "probe").splitlines()
                         if len(row := line.split()) > 4 and row[0].isdigit()}
                frames = [(int(lo, 16), int(hi, 16)) for lo, hi in re.findall(
                    r"\bFDE\b.*?\bpc=([a-f0-9]+)\.\.([a-f0-9]+)", run("readelf", "--debug-dump=frames", "probe"))]
                for name, code, table, left, right, align in (
                    ("first", "scalar_code", "default_records", 2, 5, 1),
                    ("second", "scalar_code", None, 0, 0, 128),
                    ("fast", ".fast.arithmetic", "fast_records", 3, 5, 256),
                    ("ordinary", ".text", "start_records", 1, 0, 1),
                ):
                    actual, address = symbols[name]
                    # With a prefix, the pinned LLVM backend aligns the
                    # beginning of the patch region. Rustle aligns the
                    # public function as for its AArch64 entries.
                    start = address - left * width
                    aligned = start if label == "LLVM" else address
                    if actual != code or aligned % align:
                        raise AssertionError(f"{label} {feature} {name} section or alignment")
                    offset = start - bases[code]
                    data = section(code)
                    if table is None:
                        if data[offset:offset + width] == nop:
                            raise AssertionError(f"{label} unexpectedly padded {name}")
                        continue
                    records = section(table)
                    entries = [int.from_bytes(records[i:i + 8], "little") for i in range(0, len(records), 8)]
                    if start not in entries or (sections == "yes" and entries != [start]):
                        raise AssertionError(f"{label} {feature} {name} wrong table {entries} vs {start}")
                    if data[offset:offset + width * (left + right)] != nop * (left + right):
                        raise AssertionError(f"{label} {feature} {name} missing NOPs")
                    if label == "Rustle" and right and (address, address + right * width) not in frames:
                        raise AssertionError(f"missing entry FDE for {name}")
                run(*command, "unwind.rs", "-o", "unwind")
                run(*runner, "./unwind")
                print(f"RV64 {label} O{opt} {feature} checked patch records, code and unwind", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

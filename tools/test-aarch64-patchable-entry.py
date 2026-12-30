"""Check ARM64 ELF patch entries, GC, stack walking and attribute overrides."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


SOURCE = """
#![no_std]
#![feature(patchable_function_entry)]
#[unsafe(no_mangle)]
pub extern "C" fn answer(x: u64) -> u64 { x ^ 1 }
#[unsafe(no_mangle)]
#[patchable_function_entry(prefix_nops = 2, entry_nops = 6, section = "own")]
pub extern "C" fn extra(x: u64) -> u64 { x ^ 2 }
#[unsafe(no_mangle)]
#[patchable_function_entry(entry_nops = 0)]
pub extern "C" fn disabled(x: u64) -> u64 { x ^ 3 }
#[unsafe(no_mangle)]
pub extern "C" fn discarded() {}
"""

CALLER = """
extern unsigned long answer(unsigned long), extra(unsigned long), disabled(unsigned long);
int main(void) { return answer(43) != 42 || extra(40) != 42 || disabled(41) != 42; }
"""

UNWIND = """
#[inline(never)]
fn unwind() { panic!() }
#[inline(never)]
fn drop_on_unwind(flag: &mut bool) {
    struct Guard<'a>(&'a mut bool);
    impl Drop for Guard<'_> { fn drop(&mut self) { *self.0 = true; } }
    let _guard = Guard(flag);
    unwind();
}
fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    let mut dropped = false;
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| drop_on_unwind(&mut dropped)));
    assert!(result.is_err() && dropped);
}
"""


def main(compiler, plugin):
    target = "aarch64-unknown-linux-gnu"
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    if "(rustle-aarch64-pfe-v1)" not in report:
        raise SystemExit("Expected a staged AArch64 patchable entry backend")
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = "aarch64-linux-gnu-"
        guest_lib = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
        runner = ["qemu-aarch64", "-L", guest_lib]
    gcc = prefix + "gcc"
    rustc += ["--target=" + target, "--edition=2024", "-Ccodegen-units=1",
              "-Clinker=" + gcc, "-Clink-arg=-fuse-ld=bfd", "-Cdebuginfo=2"]
    nop = (0xd503201f).to_bytes(4, "little")
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)

        def run(*args):
            return subprocess.check_output(args, cwd=work, env=dict(os.environ, LC_ALL="C"),
                                           text=True, timeout=180)

        def section(name):
            data = work / "section"
            data.unlink(missing_ok=True)
            run(prefix + "objcopy", "--dump-section", name + "=section", "probe")
            return data.read_bytes()

        (work / "pad.rs").write_text(SOURCE)
        (work / "caller.c").write_text(CALLER)
        (work / "unwind.rs").write_text(UNWIND)
        for level, spec, table, before, after in (
            ("0", "5", "__patchable_function_entries", 0, 5),
            ("3", "8,3,custom", "custom", 3, 5),
            ("3", "5,5", "__patchable_function_entries", 5, 0),
        ):
            run(*rustc, "-Copt-level=" + level, "-Cpanic=abort", "-Cforce-unwind-tables=yes",
                "-Zfunction-sections=yes", "--crate-type=lib", "--emit=obj=pad.o",
                "-Zpatchable-function-entry=" + spec, "pad.rs")
            run(gcc, "-fuse-ld=bfd", "-no-pie", "-Wl,--gc-sections", "caller.c", "pad.o", "-o", "probe")
            run(*runner, "./probe")
            symbols = {row.split()[2]: int(row.split()[0], 16)
                       for row in run(prefix + "nm", "probe").splitlines() if len(row.split()) == 3}
            text_addr = int(next(row.split()[3] for row in run(prefix + "objdump", "-h", "probe").splitlines()
                                 if len(row.split()) > 3 and row.split()[1] == ".text"), 16)
            text = section(".text")
            frames = [(int(lo, 16), int(hi, 16)) for lo, hi in re.findall(
                r"\bFDE\b.*?\bpc=([a-f0-9]+)\.\.([a-f0-9]+)", run("readelf", "--debug-dump=frames", "probe"))]
            for name, record, left, right in (("answer", table, before, after), ("extra", "own", 2, 6)):
                public = symbols[name]
                start = public - 4 * left
                if section(record) != start.to_bytes(8, "little"):
                    raise SystemExit(f"Incorrect ARM64 patch address or linker GC in {record} for {spec}")
                offset = start - text_addr
                if text[offset:offset + 4 * (left + right)] != nop * (left + right):
                    raise SystemExit(f"Incorrect ARM64 patch instructions for {name} under {spec}")
                body = public + 4 * right
                if ((right and (public, body) not in frames)
                        or not any(lo == body and hi > lo for lo, hi in frames)):
                    raise SystemExit(f"Missing ARM64 entry or body FDE for {name} under {spec}")
            off = symbols["disabled"] - text_addr
            if text[off:off + 4] == nop:
                raise SystemExit("Unexpected ARM64 patching on excluded function")
        run(*rustc, "-Zpatchable-function-entry=13,4", "unwind.rs", "-o", "unwind")
        run(*runner, "./unwind")
    print("AArch64 patchable entries: three layouts, overrides, GC, FDEs and panic cleanup passed")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

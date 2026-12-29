"""Exercise patchable ELF function entries and verify CFI across padded calls."""
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
rustc = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=1",
         "-Cdebuginfo=2", "-Zfunction-sections=yes", "-Zemit-stack-sizes"]

with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.run(args, cwd=tmp, env=env, check=True, timeout=120,
                              text=True, stdout=subprocess.PIPE).stdout

    Path(tmp, "pad.rs").write_text("""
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
""")
    Path(tmp, "caller.c").write_text("""
extern unsigned long answer(unsigned long), extra(unsigned long), disabled(unsigned long);
int main(void) { return answer(43) != 42 || extra(40) != 42 || disabled(41) != 42; }
""")
    for level, spec, section, prefix, entry in (
        ("0", "5", "__patchable_function_entries", 0, 5),
        ("3", "8,3,custom", "custom", 3, 5),
    ):
        run(*rustc, "-Copt-level=" + level, "-Cpanic=abort", "-Cforce-unwind-tables=yes", "--crate-type=lib", "--emit=obj,asm",
            "-Zpatchable-function-entry=" + spec, "pad.rs")
        run("as", "--fatal-warnings", "pad.s", "-o", "assembled.o")
        for obj in ("pad.o", "assembled.o"):
            run("gcc", "-fuse-ld=bfd", "-Wl,--gc-sections", "caller.c", obj, "-o", "probe")
            run("./probe")
            symbols = {line.split()[2]: int(line.split()[0], 16)
                       for line in run("gcc-nm", "probe").splitlines() if len(line.split()) == 3}
            text_addr = int(next(line.split()[3] for line in run("objdump", "-h", "probe").splitlines()
                                 if len(line.split()) > 3 and line.split()[1] == ".text"), 16)
            run("objcopy", "--dump-section", ".text=text.bin", "probe")
            code = Path(tmp, "text.bin").read_bytes()
            frames = [(int(a, 16), int(b, 16)) for a, b in
                      re.findall(r"\bFDE\b.*?\bpc=([a-f0-9]+)\.\.([a-f0-9]+)",
                                 run("readelf", "--debug-dump=frames", "probe"))]
            for name, table, before, after in (("answer", section, prefix, entry), ("extra", "own", 2, 6)):
                Path(tmp, "records").unlink(missing_ok=True)
                run("objcopy", "--dump-section", table + "=records", "probe")
                records = Path(tmp, "records").read_bytes()
                public = symbols[name]
                start = public - before
                # The pre-prologue must unwind to the caller without
                # shifting CLIF's body or covering the patchable prefix.
                if (public, public + after) not in frames or not any(
                        lo == public + after and hi > lo for lo, hi in frames):
                    raise SystemExit(f"Missing entry or body FDE for {name} in {obj}")
                if start.to_bytes(8, "little") != records:
                    raise SystemExit(f"Incorrect {table} record or linker GC for {name} in {obj}")
                offset = start - text_addr
                if code[offset:offset + before + after] != b"\x90" * (before + after):
                    raise SystemExit(f"Incorrect padding for {name} in {obj}")
            if code[symbols["disabled"] - text_addr] == 0x90:
                raise SystemExit("Unexpected padding for disabled function")

    Path(tmp, "unwind.rs").write_text("""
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
""")
    run(*rustc, "-Zpatchable-function-entry=13,4", "-Clinker=gcc", "-Clinker-features=-lld",
        "-Clink-arg=-fuse-ld=bfd", "unwind.rs")
    run("./unwind")

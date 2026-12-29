#!/usr/bin/env python3
"""Check interrupt symbol addresses and diagnostics without executing any handler."""
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

HEADER = """#![no_std]
#![feature(abi_x86_interrupt)]
"""
SYMBOLS = """
#[unsafe(naked)]
#[unsafe(no_mangle)]
pub extern "x86-interrupt" fn handler_one(_: u64) {
    core::arch::naked_asm!("nop")
}
#[unsafe(naked)]
#[unsafe(no_mangle)]
pub extern "x86-interrupt" fn handler_two(_: u64, _: u64) {
    core::arch::naked_asm!("nop", "nop")
}
unsafe extern "x86-interrupt" {
    fn handler_import(frame: u64);
}
#[unsafe(no_mangle)]
pub static LOCAL: extern "x86-interrupt" fn(u64) = handler_one;
#[unsafe(no_mangle)]
pub static TWO: extern "x86-interrupt" fn(u64, u64) = handler_two;
#[unsafe(no_mangle)]
pub static FOREIGN: unsafe extern "x86-interrupt" fn(u64) = handler_import;
"""

ORDINARY = """
#[repr(C)]
pub struct Frame([u64; 5]);
#[unsafe(no_mangle)]
pub extern "x86-interrupt" fn basic(_: *const u8) {}
#[unsafe(no_mangle)]
#[unsafe(link_section = ".text.exception")]
pub extern "x86-interrupt" fn exception(mut frame: Frame, error: u64) {
    unsafe { core::ptr::write_volatile(&raw mut frame.0[0], error); }
}
#[repr(transparent)]
pub struct ErrorCode(u64);
#[unsafe(no_mangle)]
pub extern "x86-interrupt" fn wrapped(mut frame: Frame, error: ErrorCode) {
    unsafe { core::ptr::write_volatile(&raw mut frame.0[0], error.0); }
}
#[unsafe(no_mangle)]
pub extern "x86-interrupt" fn signed(mut frame: Frame, error: i64) {
    unsafe { core::ptr::write_volatile(&raw mut frame.0[0], error as u64); }
}
#[unsafe(no_mangle)]
pub static VECTOR: extern "x86-interrupt" fn(Frame, u64) = exception;
#[unsafe(no_mangle)]
pub extern "x86-interrupt" fn divergent(_: u64) -> ! { loop {} }
"""
OPTED_OUT = """
#![feature(instrument_fn)]
#[unsafe(no_mangle)]
#[instrument_fn = "off"]
pub extern "x86-interrupt" fn excluded(_: *const u8) {}
"""
SAFE = ("-Cno-redzone=yes",)
INSTRUMENT = ("-Zinstrument-xray=always", "-Zinstrument-mcount=yes",
              "-Zinstrument-mcount=fentry", "--cfg=rustle_native_trace")
REJECT = (
    (ORDINARY, (), "-Cno-redzone=yes"),
    *((ORDINARY, (*SAFE, flag), "does not support entry instrumentation") for flag in INSTRUMENT),
    (ORDINARY, (*SAFE, "-Cpanic=unwind"), "-Cpanic=abort"),
    (ORDINARY, (*SAFE, "-Ctarget-feature=+avx"), "baseline ISA"),
    ('#[unsafe(no_mangle)] pub extern "x86-interrupt" fn big(_: [u64; 6]) {}',
     SAFE, "1..=40 byte frame"),
    ('#[unsafe(no_mangle)] pub extern "x86-interrupt" fn bad(_: u64, _: u32) {}',
     SAFE, "optional u64"),
    ('#[unsafe(no_mangle)] pub extern "x86-interrupt" fn floating(_: u64, _: f64) {}',
     SAFE, "optional u64"),
    ('#[repr(transparent)] pub struct Restricted(core::num::NonZeroU64); '
     '#[unsafe(no_mangle)] pub extern "x86-interrupt" fn restricted(_: u64, _: Restricted) {}',
     SAFE, "optional u64"),
    (SYMBOLS + "pub fn call() { handler_one(0); }", (), "cannot be called"),
    (SYMBOLS + "pub fn call_ptr() { unsafe { FOREIGN(0) } }", (), "cannot be called"),
)


def check_entry(dump, symbol, error):
    code = dump.split(f"<{symbol}>:\n", 1)[1].split("\n\n", 1)[0]
    saved = re.findall(r"\bpush\s+%(\w+)", code)
    restored = re.findall(r"\bpop\s+%(\w+)", code)
    expected = set("rax rbx rcx rdx rsi rdi rbp r8 r9 r10 r11 r12 r13 r14 r15".split())
    if len(saved) != 15 or set(saved) != expected or restored != saved[::-1]:
        raise SystemExit(f"Unbalanced interrupted registers in {symbol}")
    patterns = [r"mov\s+%rsp,%rbp", r"and\s+\$0xfffffffffffffff0,%rsp",
                r"sub\s+\$0x210,%rsp", r"fxsave64\s+\(%rsp\)", r"\bfninit\b",
                r"\$0x1f80,0x200\(%rsp\)", r"ldmxcsr\s+0x200\(%rsp\)", r"\bcld\b"]
    if error:
        patterns.append(r"mov\s+0x78\(%rbp\),%rsi")
    offset = "80" if error else "78"
    patterns.extend([rf"lea\s+0x{offset}\(%rbp\),%rdi", r"\bcall\b",
                     r"fxrstor64\s+\(%rsp\)", r"mov\s+%rbp,%rsp", r"pop\s+%rax"])
    if error:
        patterns.append(r"add\s+\$0x8,%rsp")
    elif re.search(r"add\s+\$0x8,%rsp", code):
        raise SystemExit("Unexpected error code removal")
    patterns.append(r"\biretq\b")
    if not re.search(".*?".join(patterns), code, re.S) or re.search(r"\bretq?\b", code):
        raise SystemExit(f"Unexpected interrupt entry sequence in {symbol}")



def check(compiler, backend):
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
           "-Ccodegen-units=1", "-Cpanic=abort", "--emit=obj"]
    with tempfile.TemporaryDirectory() as folder:
        def build(source, output, level=0, flags=()):
            return subprocess.run([*cmd, f"-Copt-level={level}", *flags, "-o", output, "-"],
                                  input=HEADER + source, text=True, capture_output=True,
                                  cwd=folder, env=env, timeout=120)

        def inspect(flag, obj):
            return subprocess.check_output(["readelf", "-W", flag, obj], text=True,
                                           cwd=folder, env=env, timeout=30)

        for level in (0, 3):
            obj = f"handler-{level}.o"
            if build(SYMBOLS, obj, level).returncode:
                raise SystemExit("Could not emit x86-interrupt address relocations")
            symbols = [line.split() for line in inspect("-s", obj).splitlines()]
            relocs = inspect("-r", obj)
            for name, size in (("handler_one", 1), ("handler_two", 2), ("handler_import", 0)):
                rows = [row for row in symbols if len(row) == 8 and row[-1] == name]
                if len(rows) != 1 or (rows[0][6] == "UND") != (size == 0):
                    raise SystemExit(f"Unexpected definition for {name}")
                if size and rows[0][2:5] != [str(size), "FUNC", "GLOBAL"]:
                    raise SystemExit(f"Unexpected generated body for {name}")
                if not any("R_X86_64_64" in line and name in line.split()
                           for line in relocs.splitlines()):
                    raise SystemExit(f"Missing address relocation for {name}")

            obj = f"ordinary-{level}.o"
            tables = "yes" if level == 0 else "no"
            if build(ORDINARY, obj, level, (*SAFE, f"-Cforce-unwind-tables={tables}")).returncode:
                raise SystemExit("Could not emit ordinary x86-interrupt entries")
            if ".text.exception" not in inspect("-S", obj):
                raise SystemExit("Interrupt link_section was lost")
            if not re.search(r"R_X86_64_64\s+\w+\s+exception\s", inspect("-r", obj)):
                raise SystemExit("Interrupt pointer did not resolve to the public entry")
            frames = inspect("-wf", obj)
            for marker in ('"zRS"', "r16 (rip) at cfa-40", "r7 (rsp) at cfa-16",
                           "r6 (rbp) at cfa-160", "r6 (rbp) at cfa-168"):
                if (marker in frames) != (tables == "yes"):
                    raise SystemExit(f"Unexpected interrupt frame metadata for {marker}")
            dump = subprocess.check_output(["objdump", "-dr", obj], text=True,
                                           cwd=folder, env=env, timeout=30)
            for name in ("basic", "divergent"):
                check_entry(dump, name, False)
            for name in ("exception", "wrapped", "signed"):
                check_entry(dump, name, True)

        for index, flag in enumerate(INSTRUMENT):
            obj = f"excluded-{index}.o"
            if build(OPTED_OUT, obj, flags=(*SAFE, flag)).returncode:
                raise SystemExit(f"Interrupt instrumentation opt-out failed for {flag}")
            metadata = inspect("-r", obj) + inspect("-S", obj)
            if any(marker in metadata for marker in ("xray_instr_map", "mcount", "__fentry__",
                                                       "__rustle_trace_v1")):
                raise SystemExit(f"Unexpected callback on opted-out interrupt handler for {flag}")
            dump = subprocess.check_output(["objdump", "-dr", obj], text=True,
                                           cwd=folder, env=env, timeout=30)
            check_entry(dump, "excluded", False)

        for index, (source, flags, message) in enumerate(REJECT):
            obj = Path(folder) / f"invalid-{index}.o"
            result = build(source, obj, flags=flags)
            if (result.returncode != 1 or obj.exists() or message not in result.stderr
                    or "internal compiler error" in result.stderr or "panicked at" in result.stderr):
                raise SystemExit(f"Expected clean rejection of interrupt case {index}")


if __name__ == "__main__":
    check(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

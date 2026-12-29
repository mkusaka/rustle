"""Check optional CFI, exception propagation and cleanup in the same backend."""
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
           "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]
    (root / "leaf.rs").write_text("""#![no_std]
#[unsafe(no_mangle)]
pub extern "C" fn leaf(x: u32) -> u32 { x ^ 3 }
""")
    for panic in ("abort", "unwind"):
        for tables in ("no", "yes"):
            subprocess.run([*cmd, "--crate-type=lib", "--emit=obj", "leaf.rs",
                            f"-Cpanic={panic}", f"-Cforce-unwind-tables={tables}"],
                           cwd=root, env=env, check=True)
            frames = subprocess.check_output(["readelf", "-wf", "leaf.o"], cwd=root, text=True)
            if (" FDE " in frames) != (tables == "yes"):
                raise SystemExit(f"Unexpected unwind tables for {panic}/{tables}")

    (root / "wrappers.rs").write_text("""#![no_std]
#[unsafe(no_mangle)]
pub extern "C" fn wrappers() {
    unsafe {
        core::arch::asm!("pause", options(nostack, nomem));
        core::arch::asm!("lfence", "nop", options(nostack, nomem));
    }
}
""")
    (root / "driver.c").write_text("void wrappers(void); int main(void) { wrappers(); return 0; }\n")
    for tables, force in (("no", "no"), ("no", "yes"), ("yes", "no"), ("yes", "yes")):
        subprocess.run([*cmd, f"-Cforce-frame-pointers={force}", "--crate-type=lib", "--emit=obj", "wrappers.rs", "-Cpanic=abort",
                        "-Ccodegen-units=1", f"-Cforce-unwind-tables={tables}"],
                       cwd=root, env=env, check=True)
        subprocess.run(["gcc", "-fuse-ld=bfd", "-no-pie", "driver.c", "wrappers.o", "-o", "probe"],
                       cwd=root, check=True)
        subprocess.run([root / "probe"], check=True, timeout=30)
        dump = subprocess.check_output(["objdump", "-d", "-Mintel", "probe"], cwd=root, text=True)
        info = subprocess.check_output(["readelf", "-wf", "probe"], cwd=root, text=True)
        functions = re.findall(r"(?m)^([0-9a-f]+) <[^>]+>:\n((?:[ \t]+[0-9a-f]+:.*\n)+)", dump)
        frames = {int(pc, 16): rows for pc, rows in re.findall(
            r"\bFDE\b[^\n]*pc=([0-9a-f]+)\.\.[0-9a-f]+(.*?)(?:\n\n|\Z)", info, re.S)}
        for instruction in ("pause", "lfence"):
            [(pc, code)] = [(int(addr, 16), body) for addr, body in functions
                            if instruction in body and re.search(r"\blea\s+rsp,\[rsp-0x8\]", body)]
            if bool(re.search(r"\bmov\s+rbp,rsp", code)) != (force == "yes" and instruction == "pause"):
                raise SystemExit("Unexpected frame pointer policy for ordinary asm")
            if tables == "no" or instruction == "lfence":
                if pc in frames:
                    raise SystemExit("Unexpected CFI for disabled or unrecognized asm")
                continue
            rows = frames.get(pc, "")
            if (re.findall(r"DW_CFA_def_cfa_offset: (\d+)", rows) != ["16", "24", "32", "24", "16"]
                    or "DW_CFA_def_cfa: r7 (rsp) ofs 8" not in rows
                    or "DW_CFA_offset: r6 (rbp) at cfa-16" not in rows
                    or "DW_CFA_offset: r3 (rbx) at cfa-24" not in rows
                    or "DW_CFA_restore: r3 (rbx)" not in rows
                    or "DW_CFA_restore: r6 (rbp)" not in rows):
                raise SystemExit("Incorrect RSP-relative asm frame")

    # Force both kinds of compiler-generated leaf helpers in a single CGU.
    # Check their linked addresses, since a linked program also has CRT frames.
    (root / "helpers.rs").write_text("""#![no_std]
#![feature(core_intrinsics)]
#![allow(internal_features)]
use core::intrinsics::{atomic_cxchg, AtomicOrdering::SeqCst};

#[unsafe(no_mangle)]
#[target_feature(enable = "cmpxchg16b")]
pub unsafe extern "C" fn update(ptr: *mut u128) -> bool {
    unsafe { atomic_cxchg::<_, { SeqCst }, { SeqCst }>(ptr, 0, 42).1 }
}
""")
    (root / "helpers.c").write_text("""
#include <cpuid.h>
extern _Bool update(unsigned __int128 *);
int main(void) {
    unsigned a, b, c, d;
    _Alignas(16) unsigned __int128 value = 0;
    if (!__get_cpuid(1, &a, &b, &c, &d) || !(c & bit_CMPXCHG16B)) return 0;
    return !update(&value) || value != 42;
}
""")
    for tables, frame in (("no", "no"), ("yes", "non-leaf"), ("no", "yes"), ("yes", "always")):
        subprocess.run([*cmd, "--crate-type=lib", "--emit=obj", "helpers.rs", "-Cpanic=abort",
                        "-Zunstable-options", f"-Cforce-frame-pointers={frame}",
                        "-Ccodegen-units=1", "-Ctarget-feature=-cmpxchg16b",
                        "-Zstack-protector=all", "-Apartial_stack_protector",
                        "-Zallow-partial-mitigations=stack-protector", f"-Cforce-unwind-tables={tables}"],
                       cwd=root, env=env, check=True)
        subprocess.run(["gcc", "-fuse-ld=bfd", "-no-pie", "helpers.c", "helpers.o", "-o", "helpers"],
                       cwd=root, check=True)
        subprocess.run([root / "helpers"], check=True, timeout=30)
        names = subprocess.check_output(["nm", "helpers"], cwd=root, text=True)
        info = subprocess.check_output(["readelf", "-wf", "helpers"], cwd=root, text=True)
        frames = {int(pc, 16): rows for pc, rows in re.findall(
            r"\bFDE\b[^\n]*pc=([0-9a-f]+)\.\.[0-9a-f]+(.*?)(?:\n\n|\Z)", info, re.S)}
        for pattern in ("cx16_[0-9a-f]+", "ssp_[0-9a-f]+_save", "ssp_[0-9a-f]+_check"):
            addrs = re.findall(rf"(?m)^([0-9a-f]+) [tT] __rustle_{pattern}$", names)
            if not addrs or any((int(pc, 16) in frames) != (tables == "yes") for pc in addrs):
                raise SystemExit(f"Incorrect helper table policy for {pattern} with tables={tables}")
        dump = subprocess.check_output(["objdump", "-d", "-Mintel", "helpers"], cwd=root, text=True)
        expected = frame in ("yes", "always")
        for pc, symbol in re.findall(r"(?m)^([0-9a-f]+) [tT] (__rustle_cx16_[0-9a-f]+)$", names):
            code = dump.split(f"<{symbol}>:\n", 1)[1].split("\n\n", 1)[0]
            for instruction in (r"push\s+rbp", r"mov\s+rbp,rsp", r"pop\s+rbp"):
                if bool(re.search(instruction, code)) != expected:
                    raise SystemExit(f"Incorrect CX16 leaf frame with frame-pointers={frame}")
            if tables == "yes":
                rows = frames[int(pc, 16)]
                slot = 24 if expected else 16
                if f"DW_CFA_offset: r3 (rbx) at cfa-{slot}" not in rows:
                    raise SystemExit("Incorrect CX16 RBX save location")
                if expected and not all(rule in rows for rule in (
                    "DW_CFA_offset: r6 (rbp) at cfa-16", "DW_CFA_def_cfa_register: r6 (rbp)",
                    "DW_CFA_def_cfa: r7 (rsp) ofs 8", "DW_CFA_restore: r6 (rbp)",
                )):
                    raise SystemExit("Incomplete CX16 frame description")

    # Exercise a variadic tail jump and a returning, realigned SysV adapter.
    (root / "calls.rs").write_text("""#![no_std]
#[repr(C, align(32))]
struct Aligned([u64; 4]);
unsafe extern "C" {
    fn sum(first: u64, ...) -> u64;
    fn last(value: Aligned) -> u64;
}
#[unsafe(no_mangle)]
pub extern "C" fn calls(x: u64) -> u64 {
    unsafe { sum(x, 1u64).wrapping_add(last(Aligned([0, 0, 0, x]))) }
}
""")
    (root / "calls.c").write_text("""
#include <stdarg.h>
struct __attribute__((aligned(32))) Aligned { unsigned long words[4]; };
extern unsigned long calls(unsigned long);
unsigned long sum(unsigned long first, ...) {
    va_list args;
    va_start(args, first);
    unsigned long second = va_arg(args, unsigned long);
    va_end(args);
    return first + second;
}
unsigned long last(struct Aligned value) { return value.words[3]; }
int main(void) { return calls(20) != 41; }
""")
    for tables in ("no", "yes"):
        subprocess.run([*cmd, "--crate-type=lib", "--emit=obj", "calls.rs", "-Cpanic=abort",
                        "-Ccodegen-units=1", f"-Cforce-unwind-tables={tables}"],
                       cwd=root, env=env, check=True)
        subprocess.run(["gcc", "-fuse-ld=bfd", "-no-pie", "-Wno-psabi", "calls.c", "calls.o",
                        "-o", "calls"], cwd=root, check=True)
        subprocess.run([root / "calls"], check=True, timeout=30)
        names = subprocess.check_output(["nm", "calls"], cwd=root, text=True)
        info = subprocess.check_output(["readelf", "-wf", "calls"], cwd=root, text=True)
        addrs = re.findall(r"(?m)^([0-9a-f]+) [tT] __rustle_varargs_[0-9a-f]+$", names)
        frames = {int(pc, 16): rows for pc, rows in re.findall(
            r"\bFDE\b[^\n]*pc=([0-9a-f]+)\.\.[0-9a-f]+(.*?)(?:\n\n|\Z)", info, re.S)}
        if len(addrs) != 2 or any((int(pc, 16) in frames) != (tables == "yes") for pc in addrs):
            raise SystemExit(f"Incorrect call adapter frame coverage with tables={tables}")
        if tables == "yes":
            rows = [frames[int(pc, 16)] for pc in addrs]
            if (sum("DW_CFA_def_cfa_register: r6 (rbp)" in r for r in rows) != 1
                    or sum("DW_CFA_restore: r6 (rbp)" in r for r in rows) != 1):
                raise SystemExit("Expected exactly one realigned call adapter")

    # Keep both helpers reachable without executing AVX on a baseline host.
    # Each transfer is a leaf even when its caller can unwind. The wide entry
    # still calls its private body and can require an exception frame.
    (root / "tails.rs").write_text("""#![feature(explicit_tail_calls)]
#![allow(incomplete_features, improper_ctypes_definitions)]
use std::arch::x86_64::__m256i;

#[inline(never)]
extern "C" fn finish(a: u64, _: u64, _: u64, _: u64, _: u64, _: u64, b: u64) -> u64 {
    a ^ b
}
#[unsafe(no_mangle)]
pub extern "C" fn ordinary(a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64) -> u64 {
    if a == 0 { return g; }
    become finish(a, b, c, d, e, f, g)
}
#[inline(never)]
extern "C-unwind" fn target(x: __m256i) -> __m256i { x }
#[unsafe(no_mangle)]
pub extern "C-unwind" fn wide(x: __m256i) -> __m256i { become target(x) }
fn main() {
    std::hint::black_box(ordinary as *const ());
    std::hint::black_box(wide as *const ());
}
""")
    for panic in ("abort", "unwind"):
        for tables in ("no", "yes", "default"):
            ibt = tables != "default"
            flags = ["-Zcf-protection=branch", f"-Cforce-unwind-tables={tables}"] if ibt else []
            subprocess.run([*cmd, "tails.rs", "-Ctarget-feature=+avx", "-Ccodegen-units=1",
                            f"-Cpanic={panic}", *flags], cwd=root, env=env, check=True)
            names = subprocess.check_output(["nm", "-S", "tails"], cwd=root, text=True)
            info = subprocess.check_output(["readelf", "-wf", "tails"], cwd=root, text=True)
            frames = {(int(lo, 16), int(hi, 16)): rows for lo, hi, rows in re.findall(
                r"\bFDE\b[^\n]*pc=([0-9a-f]+)\.\.([0-9a-f]+)(.*?)(?:\n\n|\Z)", info, re.S)}
            for symbol in ("__rustle_tail_exit_[0-9a-f]+", "__rustle_wide_tail_[0-9a-f]+", "wide"):
                [(addr, size, name)] = re.findall(
                    rf"(?m)^([0-9a-f]+) ([0-9a-f]+) [tT] ({symbol})$", names)
                start = int(addr, 16)
                end = start + int(size, 16)
                code = subprocess.check_output(["objdump", "-d", f"--disassemble={name}", "tails"],
                                               cwd=root, text=True)
                if bool(re.search(rf"<{name}>:\n[^\n]+\bendbr64\b", code)) != ibt:
                    raise SystemExit(f"Unexpected IBT entry for {name}")
                needed = tables != "no" or (name == "wide" and panic == "unwind")
                if not needed:
                    if any(start <= lo < end for lo, _ in frames):
                        raise SystemExit(f"Unexpected optional tail frame for {name}")
                    continue
                if (start, end) not in frames:
                    raise SystemExit(f"Incomplete tail frame for {name} with {panic}/{tables}")
                if name.startswith("__rustle_wide_tail_"):
                    rows = frames[start, end]
                    if ("DW_CFA_def_cfa: r6 (rbp) ofs 16" not in rows
                            or "DW_CFA_def_cfa: r7 (rsp) ofs 8" not in rows
                            or "DW_CFA_restore: r6 (rbp)" not in rows):
                        raise SystemExit("Missing frame transition at wide tail exit")

    (root / "catch.rs").write_text("""
use std::sync::atomic::{AtomicBool, Ordering};
static DROPPED: AtomicBool = AtomicBool::new(false);
struct Guard;
impl Drop for Guard {
    fn drop(&mut self) { DROPPED.store(true, Ordering::SeqCst); }
}
#[inline(never)]
fn raise() { panic!("expected") }
#[inline(never)]
fn pass() { raise() }
#[inline(never)]
extern "C" fn caught() -> bool {
    std::panic::catch_unwind(|| { let _guard = Guard; pass(); }).is_err()
}
fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    assert!(caught());
    assert!(DROPPED.load(Ordering::SeqCst));
}
""")
    subprocess.run([*cmd, "catch.rs", "-Cforce-unwind-tables=no", "-Cpanic=unwind"],
                   cwd=root, env=env, check=True)
    subprocess.run([root / "catch"], cwd=root, env=env, check=True, timeout=30)

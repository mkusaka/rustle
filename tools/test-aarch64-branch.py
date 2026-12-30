"""Check GNU/Linux ARM64 branch protection on direct and reassembled objects."""
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

SOURCE = """
#![feature(no_core, lang_items, rustc_attrs)]
#![allow(internal_features)]
#![no_core]
#![feature(asm_unwind)]
#[lang = "pointee_sized"] pub trait PointeeSized {}
#[lang = "meta_sized"] pub trait MetaSized: PointeeSized {}
#[lang = "sized"] pub trait Sized: MetaSized {}
#[lang = "copy"] pub trait Copy {}
impl Copy for u64 {}
#[lang = "panic_cannot_unwind"]
#[rustc_nounwind]
fn panic_cannot_unwind() -> ! { loop {} }
#[rustc_builtin_macro] macro_rules! global_asm { () => {} }
#[rustc_builtin_macro] macro_rules! asm { () => {} }
#[unsafe(no_mangle)]
pub extern "C-unwind" fn wrapped(mut n: u64) -> u64 {
    unsafe {
        asm!("add {n}, {n}, #4", n = inout(reg) n, options(nostack, preserves_flags));
        asm!("nop", options(may_unwind));
    }
    n
}
global_asm!(".pushsection .data.extra, \\"aw\\"", ".globl extra", "extra:", ".long 5", ".popsection");
unsafe extern "C" { fn callback(x: u64) -> u64; }
#[unsafe(no_mangle)]
pub extern "C" fn dispatch(x: u64) -> u64 {
    unsafe {
        match x {
            0 => callback(7), 1 => callback(3), 2 => callback(1), 3 => callback(4),
            4 => callback(6), 5 => callback(2), 6 => callback(8), 7 => callback(5),
            _ => 99,
        }
    }
}
#[unsafe(no_mangle)]
pub extern "C" fn leaf(x: u64) -> u64 { x }
#[unsafe(no_mangle)]
pub extern "C" fn outer(x: u64) -> u64 { unsafe { callback(callback(x)) } }
"""

CALLER = """
#include <unwind.h>
/* No Rust runtime is linked. Only plain C cleanup semantics are needed. */
extern _Unwind_Reason_Code __gcc_personality_v0(int, _Unwind_Action, _Unwind_Exception_Class,
    struct _Unwind_Exception *, struct _Unwind_Context *);
_Unwind_Reason_Code rust_eh_personality(int v, _Unwind_Action action, _Unwind_Exception_Class cls,
    struct _Unwind_Exception *exc, struct _Unwind_Context *ctx) {
    return __gcc_personality_v0(v, action, cls, exc, ctx);
}
extern unsigned long dispatch(unsigned long);
extern unsigned extra;
extern unsigned long wrapped(unsigned long);
extern unsigned long outer(unsigned long), leaf(unsigned long);
unsigned long callback(unsigned long x) { return x * 2; }
int main(void) {
    unsigned long (*volatile indirect)(unsigned long) = outer;
    const unsigned long expected[] = {14, 6, 2, 8, 12, 4, 16, 10, 99};
    for (unsigned long i = 0; i < sizeof expected / sizeof *expected; ++i)
        if (dispatch(i) != expected[i]) return 1;
    if (dispatch(~0ul) != 99) return 2;
    return extra != 5 || wrapped(extra) != 9 || leaf(extra) != 5 || indirect(extra) != 20;
}
"""


def main(compiler, plugin):
    target = "aarch64-unknown-linux-gnu"
    control = plugin == "--llvm-control"
    rustc = [compiler, "-Zcodegen-backend=" + ("llvm" if control else str(Path(plugin).resolve(strict=True)))]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    if not control and "(rustle-aarch64-branch-v1)" not in report.split():
        raise SystemExit("Missing ARM64 branch protection marker")
    runner, prefix = [], ""
    if f"host: {target}" not in report:
        prefix = "aarch64-linux-gnu-"
        guest_lib = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
        runner = ["qemu-aarch64", "-L", guest_lib]
    gcc = prefix + "gcc"
    rustc.extend(["--edition=2024", "--crate-type=lib", "-Cpanic=abort", "-Cforce-unwind-tables=yes",
                  "-Ccodegen-units=1", "-Clinker=" + gcc, "-O"])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        options = dict(cwd=tmp, env=dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C"), timeout=120)

        def run(*args):
            return subprocess.check_output(args, text=True, **options)

        (root / "branch.rs").write_text(SOURCE)
        (root / "main.c").write_text(CALLER)
        for mode, mask in (("", 0), ("bti", 1), ("pac-ret", 2), ("bti,pac-ret,leaf", 3)):
            flags = ["-Zbranch-protection=" + mode] if mode else []
            emit = "--emit=obj" if control else "--emit=obj,asm"
            run(*rustc, "--target=" + target, *flags, emit, "branch.rs")
            objects = ["branch.o"]
            if not control:
                run(prefix + "as", "--fatal-warnings", "branch.s", "-o", "rebuilt.o")
                objects.append("rebuilt.o")
            for obj in objects:
                header = run("readelf", "-SW", obj)
                if (".note.gnu.property" in header) != bool(mask):
                    raise SystemExit(f"Unexpected GNU property presence for {mode!r}")
                if mask:
                    run(prefix + "objcopy", "--dump-section", ".note.gnu.property=note", obj, "copy.o")
                    expected = struct.pack("<8I", 4, 16, 5, 0x00554E47, 0xC0000000, 4, mask, 0)
                    if (root / "note").read_bytes() != expected:
                        raise SystemExit(f"Unexpected GNU property for {mode} in {obj}")
                wrappers = []
                if not control:
                    names = run(prefix + "nm", "--defined-only", obj).split()
                    wrappers = [name for name in names if name.startswith("wrapped__inline_asm_")]
                    if len(wrappers) != 2:
                        raise SystemExit("Expected two AArch64 inline assembly wrappers")
                for fn in ("outer", "leaf", *wrappers):
                    asm = run(prefix + "objdump", "-d", "--disassemble=" + fn, obj)
                    words = re.findall(r"^\s*[0-9a-f]+:\s+([0-9a-f]{8})\b", asm, re.M)
                    if not words:
                        raise SystemExit(f"Missing {fn} in {obj}")
                    if mask & 1 and words[0] not in ("d503245f", "d503233f"):
                        raise SystemExit(f"Missing BTI landing for {fn} in {obj}")
                    if mask & 2 and (fn != "leaf" or "leaf" in mode):
                        if "d503233f" not in words[:2] or not set(words) & {"d50323bf", "d65f0bff"}:
                            raise SystemExit(f"Missing A-key signing or authentication for {fn} in {obj}")
                    if not mask and words[0] in ("d503245f", "d503233f"):
                        raise SystemExit("Unrequested branch protection")
                if mask & 2 and not control:
                    cfi = run("readelf", "-wf", obj)
                    if "DW_OP_lit1" not in cfi or "r34" not in cfi:
                        raise SystemExit("Missing signed return address unwind state")
                if mask & 1 and "Cranelift version: 0.137." in report:
                    # JTSequence clamps an out-of-range index to its last
                    # table entry. The default block needs BTI j too.
                    asm = run(prefix + "objdump", "-d", "--disassemble=dispatch", obj)
                    if len(re.findall(r"^\s*[0-9a-f]+:\s+d503249f\b", asm, re.M)) < 9:
                        raise SystemExit(f"Missing BTI jump-table landing in {obj}")
                run(gcc, "-mbranch-protection=standard", "-fuse-ld=bfd", "main.c", obj, "-o", "probe")
                run(*runner, "./probe")
            print(f"AArch64 branch protection {mode or 'default'} passed")
        # BTI remains the public entry. Prefix NOPs precede that point
        # and the table must not identify BTI itself as a patchable NOP.
        for mode, before, after in (("bti", 0, 3), ("bti,pac-ret,leaf", 1, 2),
                                    ("bti", 3, 0), ("pac-ret", 0, 3)):
            run(*rustc, "--target=" + target, "-Zbranch-protection=" + mode,
                f"-Zpatchable-function-entry={before + after},{before}",
                "--emit=obj=pad.o", "branch.rs")
            run(gcc, "-fuse-ld=bfd", "-no-pie", "main.c", "pad.o", "-o", "probe")
            run(*runner, "./probe")
            run(prefix + "objcopy", "--dump-section", "__patchable_function_entries=table",
                "--dump-section", ".text=code", "probe", "copy")
            table = {entry for entry, in struct.iter_unpack("<Q", (root / "table").read_bytes())}
            base = int(next(line.split()[3] for line in run(prefix + "objdump", "-h", "probe").splitlines()
                            if len(line.split()) > 3 and line.split()[1] == ".text"), 16)
            code = (root / "code").read_bytes()
            symbols = {row.split()[2]: int(row.split()[0], 16)
                       for row in run(prefix + "nm", "probe").splitlines() if len(row.split()) == 3}
            for name in ("outer", "leaf"):
                public = symbols[name]
                start = public - 4 * before
                pos = public - base
                if "bti" in mode:
                    if struct.unpack_from("<I", code, pos)[0] != 0xD503245F:
                        raise SystemExit(f"Missing patchable BTI for {name} in {mode}")
                    pos += 4
                record = start if before else base + pos
                nop = struct.pack("<I", 0xD503201F)
                if (record not in table or code[start - base:public - base] != nop * before
                        or code[pos:pos + 4 * after] != nop * after):
                    raise SystemExit(f"Incorrect patch record or padding for {name} in {mode}")
            print(f"AArch64 branch protection {mode}, {before} prefix and {after} entry NOPs passed")
        if control:
            return
        for triple, setting, extras, expected in (
            (target, "pac-ret,b-key", [], "supports bti"),
            (target, "pac-ret,pc", [], "supports bti"),
            (target, "gcs", [], "supports bti"),
            (target, "bti", ["-Zinstrument-xray=always"], "cannot be combined"),
            ("aarch64-apple-darwin", "bti", [], "requires AArch64 GNU/Linux"),
            ("aarch64-pc-windows-msvc", "pac-ret", [], "requires AArch64 GNU/Linux"),
        ):
            source = SOURCE if triple == target else "#![feature(no_core)]\n#![no_core]\n"
            bad = subprocess.run([*rustc, "--target=" + triple, "-Zbranch-protection=" + setting,
                                  *extras, "--emit=obj=bad.o", "-"], text=True, capture_output=True,
                                 input=source, **options)
            if (bad.returncode != 1 or expected not in bad.stderr or (root / "bad.o").exists()
                    or "internal compiler error" in bad.stderr):
                raise SystemExit(f"Expected branch-protection diagnostic for {triple} {setting} {extras}")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(strict=True), sys.argv[2])

#!/usr/bin/env python3
"""Link a single --emit=obj result from GCC, then unwind through it from Rust."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")

LIB = r"""
#![no_std]
use core::arch::{asm, global_asm};

#[unsafe(no_mangle)]
#[unsafe(link_section = ".bss")]
pub static mut CELLS: u64 = 0;

extern "C" fn startup() {
    unsafe { CELLS = 123; }
}
#[used]
#[unsafe(link_section = ".init_array")]
static INIT: extern "C" fn() = startup;


global_asm!(".text", ".globl global_inc", "global_inc:", "lea eax, [rdi+1]", "ret");
unsafe extern "C" { fn global_inc(x: i32) -> i32; }

#[unsafe(no_mangle)]
pub extern "C" fn combined(mut x: i32) -> i32 {
    unsafe {
        asm!("inc {0:e}", inout(reg) x, options(nostack));
        global_inc(x)
    }
}

global_asm!(
    ".section .rodata",
    ".globl quoted_bytes",
    "quoted_bytes:",
    r#".ascii "a//b\"c//d" // trailing comment"#,
    ".text",
    options(att_syntax),
);

global_asm!(
    ".text", ".globl read_stack", "read_stack:",
    "mov rax, rsp", "and eax, 15", "add rax, rdi", "ret",
    // Check that the enclosing Rust function preserves both callee-saved
    // registers even though the inline body overwrites them.
    ".globl check_stack", "check_stack:",
    "push r12", "push r13", "sub rsp, 8",
    "mov r12, 123", "mov r13, 456",
    "call stack_value",
    "cmp r12, 123", "jne 2f", "cmp r13, 456", "je 3f",
    "2: xor eax, eax",
    "3: add rsp, 8", "pop r13", "pop r12", "ret",
);
unsafe extern "C" { fn read_stack(x: usize) -> usize; }

#[unsafe(no_mangle)]
pub extern "C" fn stack_value(seed: usize) -> usize {
    let mut value: usize;
    unsafe {
        asm!(
            "push {seed}", "pop r12",
            "call {callee}",
            "add rax, r12",
            "2: add rax, {step}", "dec r13", "jnz 2b",
            seed = in(reg) seed, callee = sym read_stack, step = const 3,
            in("rdi") 10usize, inout("r13") 2usize => _,
            out("r12") _, lateout("rax") value,
            clobber_abi("C"),
        );
        asm!("addq ${n}, {x}", n = const 1, x = inout(reg) value,
             options(att_syntax, nostack));
    }
    value
}

// ld -r keeps the assembly-local function and the Rust function as
// separate symbols with the same name. Emit a jmp rel32 with an explicit
// relocation so GAS cannot resolve the local jump before the merge.
#[inline(never)]
extern "C" fn original() -> u64 { 41 }
#[unsafe(no_mangle)]
pub extern "C" fn via_rust() -> u64 { original() }
global_asm!(
    ".text", ".local {name}", ".type {name}, @function",
    "{name}:", "mov eax, 42", "ret",
    ".globl via_asm", "via_asm:",
    ".byte 0xe9", ".long 0", ".reloc .-4, R_X86_64_PLT32, {name}-4",
    name = sym original,
);

// Keep a real frame around the callback. There is no cleanup in this frame,
// so the caller can only catch the panic if the object retains its CFI.
#[unsafe(no_mangle)]
pub extern "C-unwind" fn bridge(callback: extern "C-unwind" fn(i32) -> i32) -> i32 {
    let mut x = callback(7);
    unsafe { asm!("inc {0:e}", inout(reg) x, options(nostack)); }
    x
}
"""

CALLER = r"""
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
static DROPS: AtomicUsize = AtomicUsize::new(0);
struct Guard;
impl Drop for Guard {
    fn drop(&mut self) { DROPS.fetch_add(1, SeqCst); }
}
unsafe extern "C-unwind" { fn bridge(cb: extern "C-unwind" fn(i32) -> i32) -> i32; }
extern "C-unwind" fn callback(x: i32) -> i32 {
    let _guard = Guard;
    std::panic::panic_any(x);
}
fn main() {
    let hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(|_| {}));
    let result = std::panic::catch_unwind(|| {
        let _guard = Guard;
        unsafe { bridge(callback) }
    });
    std::panic::set_hook(hook);
    assert_eq!(result.unwrap_err().downcast_ref::<i32>(), Some(&7));
    assert_eq!(DROPS.load(SeqCst), 2);
}
"""

with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    (root / "probe.rs").write_text(LIB)
    (root / "caller.rs").write_text(CALLER)
    (root / "main.c").write_text(r"""
#include <string.h>
extern int combined(int);
extern unsigned long via_rust(void), via_asm(void);
extern unsigned long CELLS;
extern unsigned long check_stack(unsigned long);
extern const unsigned char quoted_bytes[];
int main(void) {
    if (via_rust() != 41 || via_asm() != 42) return 5;
    if (CELLS != 123) return 4;
    if (combined(40) != 42) return 1;
    // 8-byte return address + 10 + seed + two loop steps + AT&T add.
    if (check_stack(17) != 42) return 2;
    if (memcmp(quoted_bytes, "a//b\"c//d", 9)) return 3;
    return 0;
}
""")

    def run(*args):
        subprocess.run(args, cwd=root, env=env, check=True, timeout=120)

    rustc = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
             "-Ccodegen-units=1", "-Clinker=gcc", "-Clinker-features=-lld",
             "-Clink-arg=-fuse-ld=bfd"]
    for level in ("0", "3"):
        opt = f"-Copt-level={level}"
        run(*rustc, opt, "--crate-type=lib", "--emit=obj", "probe.rs", "-o", "probe.o")
        if list(root.glob("*.asm.o")) or list(root.glob("*.merged.o")):
            raise SystemExit("Unexpected temporary object after --emit=obj")
        run("gcc", "main.c", "probe.o", "-o", "from-c")
        run(root / "from-c")
        run(*rustc, opt, "caller.rs", "-Clink-arg=probe.o", "-o", "from-rust")
        run(root / "from-rust")
        # Reassemble from the standalone file after deleting the object.
        # Retain assembly-only exports, ordinary calls and Rust unwind tables.
        (root / "probe.o").unlink()
        run(*rustc, opt, "-Cdebuginfo=2", "--crate-type=lib", "--emit=asm", "probe.rs", "-o", "probe.s")
        listing = (root / "probe.s").read_text()
        if "combined" not in listing or ".reloc " not in listing or ".incbin" in listing:
            raise SystemExit("incomplete standalone assembly")
        run("as", "--64", "--fatal-warnings", "probe.s", "-o", "roundtrip.o")
        run("gcc", "main.c", "roundtrip.o", "-o", "from-asm")
        run(root / "from-asm")
        run(*rustc, opt, "caller.rs", "-Clink-arg=roundtrip.o", "-o", "unwind-asm")
        run(root / "unwind-asm")

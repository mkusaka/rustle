#!/usr/bin/env python3
"""Link a single --emit=obj result from GCC, then unwind through it from Rust."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")

LIB = r"""
#![no_std]
#![feature(asm_const_ptr)]
use core::arch::{asm, global_asm, naked_asm};

#[unsafe(export_name = "data-test=bytes")]
#[unsafe(link_section = "lookup")]
static DATA: [u8; 4] = *b"data";

#[unsafe(no_mangle)]
pub extern "C" fn inline_ptr() -> *const u8 {
    let ptr: *const u8;
    unsafe {
        asm!("lea {}, [rip + {}]", out(reg) ptr, const DATA.as_ptr().wrapping_add(2));
    }
    ptr
}

global_asm!(".text", ".globl global_ptr", "global_ptr:",
            "lea rax, [rip + {}]", "ret", const b"abcd".as_ptr().wrapping_add(1));

#[unsafe(naked)]
#[unsafe(no_mangle)]
#[unsafe(link_section = "naked_code")]
pub extern "C" fn naked_ptr() -> *const u8 {
    naked_asm!("lea rax, [rip + {}]", "ret", const b"abcd".as_ptr().wrapping_add(2))
}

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
    ".comm common_buffer,37,32",
    ".tls_common thread_buffer,17,16",
    ".section .rodata",
    ".balign 8", ".globl size64", "size64:", ".quad {cells}@SIZE",
    ".globl size32", "size32:", ".long {cells}@SIZE+1",
    ".balign 8", "thread_offset:", ".quad thread_buffer@TPOFF", ".quad thread_buffer@DTPOFF",
    ".globl quoted_bytes",
    "quoted_bytes:",
    r#".ascii "a//b\"c//d" // trailing comment"#,
    ".text",
    ".globl offset_ptr", "offset_ptr:",
    "movq %fs:0, %rax", "addq thread_offset(%rip), %rax", "ret",
    ".globl thread_ptr", "thread_ptr:",
    "subq $8, %rsp",
    "leaq thread_buffer@TLSDESC(%rip), %rax",
    "call *thread_buffer@TLSCALL(%rax)",
    "addq %fs:0, %rax",
    "addq $8, %rsp", "ret",
    cells = sym CELLS,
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
#![feature(asm_const_ptr, ptr_metadata)]
use std::arch::{asm, global_asm};
use std::ptr::{DynMetadata, from_raw_parts, metadata};
trait Project { fn answer(&self) -> u64; }
impl Project for u64 { fn answer(&self) -> u64 { *self ^ 1 } }
type Meta = DynMetadata<dyn Project>;
const TABLE: *const () = unsafe {
    std::mem::transmute::<Meta, *const ()>(metadata(&0_u64 as &dyn Project))
};
global_asm!(".text", ".globl project_table", "project_table:",
            "lea rax, [rip + {}]", "ret", const TABLE);
unsafe extern "C" { fn project_table() -> *const (); }
fn check_table() {
    let local: *const ();
    let data = 43_u64;
    unsafe {
        asm!("lea {}, [rip + {}]", out(reg) local, const TABLE);
        for table in [local, project_table()] {
            let meta = std::mem::transmute::<*const (), Meta>(table);
            let object: *const dyn Project = from_raw_parts(&data, meta);
            assert_eq!((*object).answer(), 42);
        }
    }
}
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
    check_table();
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
#include <stdint.h>
extern unsigned char common_buffer[37];
extern _Thread_local unsigned char thread_buffer[17];
extern unsigned char *thread_ptr(void), *offset_ptr(void);
extern int combined(int);
extern const unsigned char *inline_ptr(void), *global_ptr(void), *naked_ptr(void);
extern unsigned long via_rust(void), via_asm(void);
extern unsigned long CELLS;
extern const unsigned long size64;
extern const unsigned int size32;
extern unsigned long check_stack(unsigned long);
extern const unsigned char quoted_bytes[];
int main(void) {
    if (*inline_ptr() != 't' || *global_ptr() != 'b' || *naked_ptr() != 'c') return 6;
    if (via_rust() != 41 || via_asm() != 42) return 5;
    if (CELLS != 123) return 4;
    if ((uintptr_t)common_buffer % 32 || (uintptr_t)thread_buffer % 16) return 8;
    if (common_buffer[36] || thread_buffer[16]) return 9;
    if (thread_ptr() != thread_buffer || offset_ptr() != thread_buffer) return 10;
    if (size64 != sizeof CELLS || size32 != sizeof CELLS + 1) return 7;
    if (combined(40) != 42) return 1;
    // 8-byte return address + 10 + seed + two loop steps + AT&T add.
    if (check_stack(17) != 42) return 2;
    if (memcmp(quoted_bytes, "a//b\"c//d", 9)) return 3;
    return 0;
}
""")

    def run(*args):
        subprocess.run(args, cwd=root, env=env, check=True, timeout=120)

    def check_stack(obj, binary, executable=False):
        def headers(flag, file):
            return subprocess.check_output(["readelf", "-W", flag, file], cwd=root,
                                           env=env, text=True, timeout=30).splitlines()

        notes = [line.partition("]")[2].split() for line in headers("-S", obj)
                 if line.partition("]")[2].strip().startswith(".note.GNU-stack ")]
        if len(notes) != 1 or ("X" in "".join(notes[0][6:-3])) != executable:
            raise SystemExit("Incorrect GNU stack section flags")
        stacks = [line.split() for line in headers("-l", binary) if line.strip().startswith("GNU_STACK ")]
        if len(stacks) != 1 or "".join(stacks[0][6:-1]) != ("RWE" if executable else "RW"):
            raise SystemExit("Incorrect PT_GNU_STACK permissions")

    rustc = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
             "-Ccodegen-units=1", "-Clinker=gcc", "-Clinker-features=-lld",
             "-Clink-arg=-fuse-ld=bfd"]
    for level in ("0", "3"):
        opt = f"-Copt-level={level}"
        run(*rustc, opt, "--crate-type=lib", "--emit=obj", "probe.rs", "-o", "probe.o")
        if list(root.glob("*.asm.o")) or list(root.glob("*.merged.o")):
            raise SystemExit("Unexpected temporary object after --emit=obj")
        run("gcc", "main.c", "probe.o", "-o", "from-c")
        check_stack("probe.o", "from-c")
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
        check_stack("roundtrip.o", "from-asm")
        run(root / "from-asm")
        run(*rustc, opt, "caller.rs", "-Clink-arg=roundtrip.o", "-o", "unwind-asm")
        run(root / "unwind-asm")

    # GAS must honor a real stack declaration, but ignore an inactive
    # directive. Never execute the deliberately executable-stack controls.
    for mode in ("inactive", "global", "inline"):
        declaration = r'.pushsection .note.GNU-stack,"x",@progbits' + "\n.popsection"
        if mode == "inactive":
            declaration = ".if 0\n" + declaration + "\n.endif"
        body = f'core::arch::global_asm!(r#"{declaration}"#);'
        if mode == "inline":
            body = f'pub fn note() {{ unsafe {{ core::arch::asm!(r#"{declaration}"#); }} }}'
        (root / "stack.rs").write_text("#![no_std]\npub fn emitted() -> u32 { 42 }\n" + body + "\n")
        run(*rustc, "--crate-type=lib", "--emit=obj,asm", "-Cpanic=abort", "stack.rs")
        run("as", "--64", "--fatal-warnings", "stack.s", "-o", "stack-asm.o")
        for obj in ("stack.o", "stack-asm.o"):
            run("ld.bfd", "-shared", obj, "-o", "stack.so")
            check_stack(obj, "stack.so", executable=mode != "inactive")

    # Mirror the symbol ordering in two independent objects. The distinct
    # .L signatures must survive, while the shared strong definition must
    # coalesce. Include a hidden weak group whose member has a relocation.
    for name, value in (("alpha", 11), ("beta", 22)):
        (root / f"{name}.rs").write_text(f"""
#![no_std]
core::arch::global_asm!(r#"
.section .rodata.{name},"aG",@progbits,.Lgroup_{name},comdat
.globl {name}
.type {name},@object
{name}: .byte {value}
.size {name},1
.section .rodata.shared,"aG",@progbits,.Lgroup_shared,comdat
.globl shared
.type shared,@object
shared: .byte 42
.size shared,1
.section .data.rel.ro.shared,"awG",@progbits,shared_addr,comdat
.weak shared_addr
.hidden shared_addr
.type shared_addr,@object
shared_addr: .quad shared
.size shared_addr,8
"#);
""")
        run(*rustc, "--crate-type=lib", "--emit=obj,asm", "-Cpanic=abort", f"{name}.rs")
        run("as", "--64", "--fatal-warnings", f"{name}.s", "-o", f"{name}-asm.o")
    (root / "groups.c").write_text("""
extern const unsigned char alpha, beta, shared, *const shared_addr;
int main(void) {
    return alpha != 11 || beta != 22 || shared != 42 || shared_addr != &shared;
}
""")
    for suffix in (".o", "-asm.o"):
        run("ld.bfd", "-r", "alpha" + suffix, "beta" + suffix, "-o", "groups.o")
        groups = subprocess.check_output(["readelf", "-Wg", "groups.o"], cwd=root, text=True)
        for key in (".Lgroup_alpha", ".Lgroup_beta", ".Lgroup_shared", "shared_addr"):
            if groups.count(f"[{key}]") != 1:
                raise SystemExit(f"Lost or duplicated COMDAT key {key}")
        symbols = subprocess.check_output(["readelf", "-Ws", "groups.o"], cwd=root, text=True)
        if not any(row.split()[3:6] == ["OBJECT", "WEAK", "HIDDEN"]
                   and row.split()[-1] == "shared_addr" for row in symbols.splitlines()):
            raise SystemExit("Lost weak hidden COMDAT symbol")
        run("gcc", "-fuse-ld=bfd", "groups.c", "groups.o", "-o", "from-groups")
        run(root / "from-groups")

    # Observe the real call return PC. Wide SysV arguments pass through a
    # public assembly adapter and a private body. Only the adapter should
    # call __fentry__, before it changes the incoming register state.
    (root / "entry.rs").write_text("""
#![no_std]
#![allow(improper_ctypes_definitions)]
use core::arch::x86_64::__m256i;

#[unsafe(no_mangle)]
#[unsafe(link_section = "custom_scalar")]
pub extern "C" fn scalar(x: u64, y: u64) -> u64 { x ^ y }

#[unsafe(no_mangle)]
#[unsafe(link_section = "custom_vector")]
#[target_feature(enable = "avx2")]
pub unsafe extern "C" fn wide(x: __m256i) -> __m256i { x }
""")
    (root / "entry.c").write_text(r"""
#include <stdint.h>
static volatile uintptr_t count, last;
__asm__(".text\n.globl __fentry__\n.type __fentry__,@function\n__fentry__:\n"
        "incq count(%rip)\npushq %rax\nmovq 8(%rsp),%rax\nmovq %rax,last(%rip)\n"
        "popq %rax\nret\n.size __fentry__,.-__fentry__");
typedef uint64_t Vec __attribute__((vector_size(32)));
extern uint64_t scalar(uint64_t, uint64_t);
extern Vec wide(Vec);
__attribute__((target("avx2"))) static int check_vector(void) {
    Vec v = wide((Vec){11, 22, 33, 44});
    return v[0] != 11 || v[1] != 22 || v[2] != 33 || v[3] != 44 ||
           count != 2 || last != (uintptr_t)wide + OFFSET;
}
int main(void) {
    if (scalar(40, 2) != 42 || count != 1 || last != (uintptr_t)scalar + OFFSET) return 2;
    return __builtin_cpu_supports("avx2") && check_vector();
}
""")
    for offset, extra in ((5, []), (10, ["-Zpatchable-function-entry=8,3"])):
        run(*rustc, "-Zinstrument-mcount=fentry", *extra, "-Cpanic=abort", "--crate-type=lib",
            "--emit=obj,asm", "entry.rs")
        run("as", "--64", "--fatal-warnings", "entry.s", "-o", "entry-asm.o")
        for obj in ("entry.o", "entry-asm.o"):
            run("gcc", "-fuse-ld=bfd", "-Wl,--gc-sections", f"-DOFFSET={offset}",
                "entry.c", obj, "-o", "hook")
            run(root / "hook")

    # The intermediate ld -r that merges global assembly must not
    # coalesce CLIF's repeated .text and .data subsection names.
    (root / "gc.rs").write_text("""
#![no_std]
#[unsafe(no_mangle)] pub static mut LIVE: u64 = 3;
#[unsafe(no_mangle)] pub static mut DEAD: u64 = 99;
#[unsafe(no_mangle)] pub extern "C" fn cold(x: u64) -> u64 { x }
#[unsafe(no_mangle)] pub extern "C" fn bump(x: u64) -> u64 { x.wrapping_add(4) }
core::arch::global_asm!(
    ".text", ".globl _start", "_start:", "mov rdi, qword ptr [rip+LIVE]",
    "call bump", "sub eax, 7", "mov edi, eax", "mov eax, 60", "syscall");
""")
    run(*rustc, "-Cpanic=abort", "-Zfunction-sections=yes", "--crate-type=lib", "--emit=obj,asm", "gc.rs")
    run("as", "--64", "--fatal-warnings", "gc.s", "-o", "gc-asm.o")
    for obj in ("gc.o", "gc-asm.o"):
        run("ld.bfd", "--gc-sections", obj, "-o", "from-gc")
        run(root / "from-gc")
        symbols = subprocess.check_output(["nm", "--defined-only", "from-gc"], cwd=root).split()
        if b"cold" in symbols or b"DEAD" in symbols or not {b"bump", b"LIVE"}.issubset(symbols):
            raise SystemExit(f"Incorrect function or data section GC in {obj}")

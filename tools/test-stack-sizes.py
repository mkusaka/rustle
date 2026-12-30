"""Verify ELF stack records, GNU as round trips and linker garbage collection."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
source = """
#![no_std]
#[unsafe(no_mangle)]
pub fn leaf(x: u64) -> u64 { x }
unsafe extern "C" { fn consume(x: *mut u8); }
#[unsafe(no_mangle)]
pub fn bigger() {
    let mut x = core::mem::MaybeUninit::<[u8; 320]>::uninit();
    unsafe { consume(x.as_mut_ptr().cast()); }
}
"""


def decode(data):
    records = {}
    while data:
        if len(data) < 9:
            raise SystemExit("Truncated stack size record")
        address = int.from_bytes(data[:8], "little")
        data = data[8:]
        value = 0
        shift = 0
        while True:
            byte, data = data[0], data[1:]
            value |= (byte & 127) << shift
            if byte < 128:
                break
            shift += 7
        if address in records:
            raise SystemExit("Duplicate stack size record")
        records[address] = value
    return records


with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.run(args, cwd=tmp, env=env, text=True, check=True,
                              stdout=subprocess.PIPE, timeout=120).stdout

    Path(tmp, "frame.rs").write_text(source)
    for level in ("0", "3"):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
            "-Ccodegen-units=1", "-Copt-level=" + level, "-Zfunction-sections=yes",
            "-Zemit-stack-sizes", "--emit=obj,asm", "frame.rs")
        run("as", "frame.s", "-o", "assembled.o")
        for obj in ("frame.o", "assembled.o"):
            for root in ("leaf", "bigger"):
                run("ld.bfd", "--gc-sections", "--defsym=consume=0x400000", "--defsym=memcpy=0x400010",
                    "-e", root, obj, "-o", "linked")
                Path(tmp, "sizes").unlink(missing_ok=True)
                run("objcopy", "--dump-section", ".stack_sizes=sizes", "linked")
                records = decode(Path(tmp, "sizes").read_bytes())
                asm = run("objdump", "-d", "--disassemble=" + root, "linked")
                address = int(re.search(r"([0-9a-f]+) <" + root + ">:", asm)[1], 16)
                sub = re.search(r"sub\s+\$0x([0-9a-f]+),%rsp", asm)
                expected = 8 + (int(sub[1], 16) if sub else 0)
                if records.get(address) != expected or (root == "leaf" and len(records) != 1):
                    raise SystemExit(f"Incorrect stack size metadata for {root} in {obj}")

    # The frontend accepts huge arrays. Check the physical stack probe and
    # the public main shim without attempting a multi-terabyte allocation.
    Path(tmp, "huge.rs").write_text("""
#[inline(never)]
fn large() -> [u8; 1usize << 42] { unimplemented!() }
fn main() { large(); }
""")
    for level in ("0", "3"):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Copt-level=" + level,
            "-Ccodegen-units=1", "--emit=obj", "huge.rs")
        symbols = run("nm", "--defined-only", "huge.o")
        if not re.search(r" T main$", symbols, re.M) or "__rustle_stack_" not in symbols:
            raise SystemExit("Missing large frame or public main shim")
        asm = run("objdump", "-d", "huge.o")
        if not re.search(r"movabs\s+\$0x40000000000,%rax", asm) or "-0x1000(%rsp)" not in asm:
            raise SystemExit("Missing large stack size or page probe")

    # Test both directions with an argument small enough for a normal stack.
    Path(tmp, "byval.rs").write_text("""
#![no_std]
#[repr(C, align(4096))]
pub struct Page(pub u64, pub [u64; 510], pub u64);
#[repr(C)]
pub struct Reply(u64, u64, u64);
unsafe extern "C" {
    fn from_rust(value: Page);
    fn reply_c(a:u64, p:Page, b:u64) -> Reply;
    fn to_c(a:u64, x:f64, p:Page, b:u64, c:u64, d:u64) -> f64;
    fn check(first: u64, last: u64, address: usize);
}
#[unsafe(no_mangle)]
pub extern "C" fn from_c(value: Page) {
    unsafe { check(value.0, value.2, &value as *const _ as usize) };
}
#[unsafe(no_mangle)]
pub extern "C" fn with_page(a:u64, x:f64, p:Page, b:u64, c:u64, d:u64) -> f64 {
    unsafe { check(p.0, p.2, &p as *const _ as usize) };
    a as f64 + x + b as f64 + c as f64 + d as f64
}
#[unsafe(no_mangle)]
pub extern "C" fn reply(a:u64, p:Page, b:u64) -> Reply {
    Reply(a, p.2, b)
}
#[unsafe(no_mangle)]
pub extern "C" fn ask() -> Reply {
    unsafe { reply_c(11, Page(41, [0;510], 43), 12) }
}
#[unsafe(no_mangle)]
pub extern "C" fn send_page() -> f64 {
    unsafe { to_c(1, 2.5, Page(41, [0;510], 43), 3, 4, 5) }
}
#[unsafe(no_mangle)]
pub extern "C" fn send() {
    let page = Page(41, [0; 510], 43);
    unsafe { from_rust(page) };
}
""")
    Path(tmp, "caller.c").write_text("""
#include <stdint.h>
#include <stdlib.h>
typedef struct __attribute__((aligned(4096))) { uint64_t x[512]; } Page;
extern void from_c(Page value);
extern void send(void);
typedef struct { uint64_t a, x, b; } Reply;
extern Reply ask(void);
extern Reply reply(uint64_t,Page,uint64_t);
Reply reply_c(uint64_t a,Page p,uint64_t b) { return (Reply){a,p.x[0],b}; }
extern double send_page(void);
extern double with_page(uint64_t, double, Page, uint64_t, uint64_t, uint64_t);
static int calls;
void check(uint64_t first, uint64_t last, uintptr_t address) {
    if (first != 41 || last != 43 || address % 4096) abort();
    ++calls;
}
double to_c(uint64_t a,double x,Page p,uint64_t b,uint64_t c,uint64_t d) {
    check(p.x[0], p.x[511], (uintptr_t)&p);
    if (a != 1 || x != 2.5 || b != 3 || c != 4 || d != 5) abort();
    return 15.5;
}
void from_rust(Page p) { check(p.x[0], p.x[511], (uintptr_t)&p); }
int main(void) {
    Page p = { .x = { [0] = 41, [511] = 43 } };
    from_c(p);
    send();
    if (with_page(1,2.5,p,3,4,5) != 15.5 || send_page() != 15.5) return 2;
    Reply r = reply(7,p,9), s = ask();
    if (r.a != 7 || r.x != 43 || r.b != 9 || s.a != 11 || s.x != 41 || s.b != 12) return 3;
    return calls != 4;
}
""")
    for level in ("0", "3"):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
            "-Cpanic=abort", "-Copt-level=" + level, "--emit=obj", "byval.rs")
        run("gcc", "-fuse-ld=bfd", "-Wno-psabi", "caller.c", "byval.o", "-o", "caller")
        run("./caller")

    # A page-aligned local uses the same path as an oversized slot, so
    # exercise mixed register classes and actual stack spills at runtime.
    Path(tmp, "mixed.rs").write_text("""
#![no_std]
#[repr(align(4096))]
pub struct Buffer([u8; 4096]);
unsafe extern "C" { fn inspect(p: *const u8); }
#[unsafe(no_mangle)]
pub extern "C" fn mixed(a:u64,b:u64,c:u64,d:u64,e:u64,f:u64,g:u64,
    x:f64,y:f64,z:f64,u:f64,v:f64,w:f64,r:f64,s:f64,t:f64,h:u64) -> f64 {
    let mut local = Buffer([0;4096]);
    unsafe { local.0.as_mut_ptr().add(4095).write(h as u8); }
    unsafe { inspect(local.0.as_ptr()); }
    a as f64+b as f64+c as f64+d as f64+e as f64+f as f64+g as f64+h as f64 + x+y+z+u+v+w+r+s+t
}
#[unsafe(no_mangle)]
pub extern "C" fn indirect(a:u64,_b:u64,_c:u64,_d:u64,e:u64,_f:u64,g:u64) -> Triple {
    let local = Buffer([8;4096]);
    unsafe { inspect(local.0.as_ptr()); }
    Triple(a,e,g)
}
#[repr(C)]
pub struct Triple(u64,u64,u64);
#[unsafe(no_mangle)]
pub extern "C" fn split(a:u64,b:u64,c:u64,d:u64,e:u64,wide:u128,f:u64,g:Triple) -> u64 {
    let local = Buffer([8;4096]);
    unsafe { inspect(local.0.as_ptr()); }
    let [lo, hi] = unsafe { core::mem::transmute::<u128, [u64; 2]>(wide) };
    a ^ b ^ c ^ d ^ e ^ lo ^ hi ^ f ^ g.0 ^ g.1 ^ g.2
}
#[unsafe(no_mangle)]
pub extern "C" fn floated(x:f64,y:f64,z:f64,u:f64,v:f64,w:f64,r:f64,s:f64,t:f64) -> f64 {
    let local = Buffer([8;4096]);
    unsafe { inspect(local.0.as_ptr()); }
    x+y+z+u+v+w+r+s+t
}
""")
    Path(tmp, "mixed.c").write_text("""
#include <stdint.h>
#include <stdlib.h>
#define NINE double,double,double,double,double,double,double,double,double
extern double mixed(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,NINE,uint64_t);
extern double floated(NINE);
typedef struct { uint64_t a, e, g; } Triple;
extern uint64_t split(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,__uint128_t,uint64_t,Triple);
extern Triple indirect(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);
void inspect(const unsigned char *p) {
    if ((uintptr_t)p % 4096 || p[4095] != 8) abort();
}
int main(void) {
    Triple t = indirect(1,2,3,4,5,6,7);
    if (t.a != 1 || t.e != 5 || t.g != 7) return 2;
    __uint128_t wide = ((__uint128_t)64 << 64) | 32;
    if (split(1,2,4,8,16,wide,128,(Triple){256,512,1024}) != 2047) return 3;
    if (mixed(1,2,3,4,5,6,7,1,2,3,4,5,6,7,8,9.5,8) != 81.5) return 1;
    return floated(1,2,3,4,5,6,7,8,9.5) != 45.5;
}
""")
    for level in ("0", "3"):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
            "-Cpanic=abort", "-Copt-level=" + level, "--emit=obj", "mixed.rs")
        if run("nm", "--defined-only", "mixed.o").count("__rustle_stack_") < 4:
            raise SystemExit("Missing mixed frame wrappers")
        run("gcc", "-fuse-ld=bfd", "mixed.c", "mixed.o", "-o", "mixed")
        run("./mixed")

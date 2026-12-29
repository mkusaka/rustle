"""Link and execute the memory calls a CLIF-built core may leave in no_std."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
       "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-Cpanic=abort"]

with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.run(args, cwd=tmp, env=env, text=True, capture_output=True,
                              check=True, timeout=90).stdout

    Path(tmp, "probe.rs").write_text("""
#![no_std]
#![no_main]
#![feature(lang_items)]
#![allow(internal_features)]

#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }
#[lang = "eh_personality"]
extern "C" fn personality(_: i32, _: i32, _: u64, _: *mut (), _: *mut ()) -> i32 { 0 }

unsafe extern "C" {
    fn memcpy(dst: *mut u8, src: *const u8, n: usize) -> *mut u8;
    fn memmove(dst: *mut u8, src: *const u8, n: usize) -> *mut u8;
    fn memset(dst: *mut u8, value: i32, n: usize) -> *mut u8;
    fn memcmp(a: *const u8, b: *const u8, n: usize) -> i32;
    fn bcmp(a: *const u8, b: *const u8, n: usize) -> i32;
}

#[unsafe(no_mangle)]
unsafe extern "C" fn main() -> i32 {
    let mut bytes = [11u8, 2, 3, 4, 5, 6, 7, 19];
    let p = core::hint::black_box(bytes.as_mut_ptr());
    unsafe {
        if memmove(p.add(2), p.add(1), 5) != p.add(2)
            || bytes != [11, 2, 2, 3, 4, 5, 6, 19] { return 1; }
        if memmove(p.add(1), p.add(2), 5) != p.add(1)
            || bytes != [11, 2, 3, 4, 5, 6, 6, 19] { return 2; }
        if memcpy(p.add(4), p.add(1), 3) != p.add(4)
            || bytes != [11, 2, 3, 4, 2, 3, 4, 19] { return 3; }
        if memcmp(p.add(1), p.add(4), 3) != 0 { return 4; }
        if memset(p.add(4), 0x1fe, 3) != p.add(4)
            || bytes != [11, 2, 3, 4, 254, 254, 254, 19] { return 5; }
        if memcmp(p.add(1), p.add(4), 3) >= 0 || memcmp(p.add(4), p.add(1), 3) <= 0 {
            return 6;
        }
        if memmove(p, p, 0) != p || memcmp(p, p.add(1), 0) != 0 { return 7; }
        let different = bcmp(p, p.add(1), 1);
        if cfg!(strong) { if different != 77 { return 8; } }
        else if different == 0 { return 9; }
    }
    0
}
""")
    Path(tmp, "strong.c").write_text("""
int bcmp(const void *a, const void *b, __SIZE_TYPE__ n) {
    if (n == 1) return 77;
    const unsigned char *x = a, *y = b;
    for (__SIZE_TYPE__ i = 0; i < n; i++) if (x[i] != y[i]) return 1;
    return 0;
}
""")
    run("gcc", "-c", "-fno-builtin", "strong.c", "-o", "strong.o")
    run("gcc-ar", "rcs", "libprovider.a", "strong.o")
    for extra in ([], ["--cfg=strong", "-Clink-arg=strong.o"],
                  ["--cfg=strong", "-Lnative=.", "-lstatic=provider"]):
        run(*cmd, "probe.rs", "-Clink-arg=-lc", "-o", "probe", *extra)
        run("./probe")
        symbols = run("gcc-nm", "--defined-only", "probe")
        for name in ("memcpy", "memmove", "memset", "memcmp", "bcmp"):
            binding = "T" if extra and name == "bcmp" else "W"
            if not re.search(rf"(?m)^[0-9a-f]+ {binding} {name}$", symbols):
                raise SystemExit(f"Unexpected no_std binding for {name}")

    Path(tmp, "regular.rs").write_text("""
unsafe extern "C" { fn memcmp(a: *const u8, b: *const u8, n: usize) -> i32; }
fn main() { std::hint::black_box(memcmp as *const ()); }
""")
    run(*cmd, "regular.rs", "-o", "regular")
    if re.search(r"(?m)^[0-9a-f]+ W memcmp$", run("gcc-nm", "--defined-only", "regular")):
        raise SystemExit("Unexpected freestanding fallback in std binary")

    # Exercise the selective libc import used when targeting a specific glibc
    # ABI. Keep a real reference even if the sysroot was built with panic=abort.
    Path(tmp, "raw.rs").write_text("""
#![no_std]
#![no_main]
#![feature(lang_items, raw_dylib_elf)]
#![allow(internal_features, incomplete_features)]
#[link(name = "c_nonshared", kind = "static")]
unsafe extern "C" {}
#[link(name = "libc.so.6", kind = "raw-dylib", modifiers = "+verbatim")]
unsafe extern "C" {
    unsafe fn __libc_start_main() -> i32;
    #[link_name = "exit@GLIBC_2.2.5"]
    safe fn exit(code: i32) -> !;
}
unsafe extern "C" { fn _Unwind_Resume(exception: *mut ()) -> !; }
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { exit(1) }
#[lang = "eh_personality"]
extern "C" fn personality(_: i32, _: i32, _: u64, _: *mut (), _: *mut ()) -> i32 { exit(2) }

#[unsafe(no_mangle)]
extern "C" fn main() -> ! {
    core::hint::black_box(_Unwind_Resume as *const ());
    exit(0)
}
""")
    run(*cmd, "raw.rs", "-o", "raw")
    run("./raw")
    if ("[libgcc_s.so.1]" not in run("readelf", "-d", "raw")
            or " UND _Unwind_Resume" not in run("readelf", "-Ws", "raw")):
        raise SystemExit("Expected a dynamic GNU unwinder import for raw libc")

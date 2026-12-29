"""Optional GCC LeakSanitizer integration test. Requires a dynamic GNU runtime."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("compiler", type=Path)
parser.add_argument("backend", type=Path)
parser.add_argument("--link-only", action="store_true", help="skip runtime leak scans")
args = parser.parse_args()
compiler = args.compiler.resolve(strict=True)
backend = args.backend.resolve(strict=True)
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C", LSAN_OPTIONS="exitcode=86")
flags = ["-Zsanitizer=leak", "-Zexternal-clangrt",
         "-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:liblsan.so,--pop-state"]
source = """#![feature(cfg_sanitize)]
#[cfg(not(sanitize = "leak"))]
compile_error!("missing leak sanitizer cfg");
fn main() {
    let leak = std::env::args().len() > 1;
    // Exit this thread so no live stack roots can mask the leaked allocation.
    std::thread::spawn(move || {
        let allocation = Box::new([std::hint::black_box(1u8); 1193]);
        if leak {
            std::mem::forget(std::hint::black_box(allocation));
        }
    }).join().unwrap();
}
"""

# Keep the observer outside the instrumented crate: the hooks themselves
# must not receive recursive retags. Count shared u64 entry events only.
observer = """
#include <stdint.h>
static unsigned seen;
void *__rust_retag_reg(void *p, uintptr_t n, uint8_t flags, void *im, void *pin) {
    if (n == 8 && flags == 9) ++seen;
    return p;
}
void __rust_retag_mem(void *slot, uintptr_t n, uint8_t flags, void *im, void *pin) {
    if (n == 8 && flags == 9) ++seen;
}
unsigned observed(void) { return seen; }
"""
combined = """#![feature(cfg_sanitize)]
#[cfg(not(sanitize = "leak"))]
compile_error!("missing leak sanitizer cfg");
unsafe extern "C" { fn observed() -> u32; }
#[inline(never)]
fn read_word(word: &u64) -> u64 { *word }
fn main() {
    let word = std::hint::black_box(41u64);
    let result = read_word(&word);
    let count = unsafe { observed() };
    if result != 41 || count == 0 {
        std::process::exit(3);
    }
}
"""

with tempfile.TemporaryDirectory() as tmp:
    def run(*cmd, check=True):
        return subprocess.run(cmd, cwd=tmp, env=env, check=check, timeout=90,
                              text=True, capture_output=True)

    Path(tmp, "probe.rs").write_text(source)
    cmd = [compiler, f"-Zcodegen-backend={backend}", "probe.rs", "--edition=2024",
           "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]
    for invalid in (flags[:1], flags[:2], flags[::2], [*flags, "-Ctarget-feature=+crt-static"],
                    [*flags, "--crate-type=cdylib"], [*flags, "-Zsanitizer=address"]):
        if run(*cmd, *invalid, "--emit=obj", "-o", "bad.o", check=False).returncode == 0:
            raise SystemExit("Unsupported LeakSanitizer configuration accepted")
    # A valid shared runtime must not mask an ignored compiler-side request.
    Path(tmp, "ignore.txt").write_text("fun:main\n")
    for option in ("-Zsanitizer-ignorelist=ignore.txt", "-Zsanitizer-recover=leak"):
        rejected = run(*cmd, *flags, option, "--emit=obj", "-o", "ignored.o", check=False)
        diagnostic = option.split("=")[0] + " is not supported by Rustle Cranelift"
        if not rejected.returncode or diagnostic not in rejected.stderr or Path(tmp, "ignored.o").exists():
            raise SystemExit("Missing diagnostic for unsupported LeakSanitizer option")
    Path(tmp, "observer.c").write_text(observer)
    run("gcc", "-c", "observer.c", "-o", "observer.o")
    for binary, code, extra in (
        ("probe", source, []),
        ("combined", combined, ["-Zcodegen-emit-retag", "-Clink-arg=observer.o"]),
    ):
        Path(tmp, "probe.rs").write_text(code)
        result = run(*cmd, *flags, *extra, "--print=link-args", "-o", binary, check=False)
        if result.returncode:
            raise SystemExit(f"Could not link LeakSanitizer fixture {binary}")
        if "_rt.lsan" in result.stdout or "clang_rt" in result.stdout:
            raise SystemExit("Unexpected compiler sanitizer runtime")
        needed = re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", run("readelf", "-d", binary).stdout)
        if not needed or not needed[0].startswith("liblsan.so") or any("LLVM" in n for n in needed):
            raise SystemExit("Expected system liblsan before libc and no LLVM dependency")
    if args.link_only:
        print("Verified dynamic LeakSanitizer linkage only. Runtime checks were skipped.")
    else:
        clean = run("./probe", check=False)
        if clean.returncode:
            raise SystemExit("LeakSanitizer could not run the clean probe. Check ptrace support.")
        if run("./combined", check=False).returncode:
            raise SystemExit("LeakSanitizer and retag hooks failed to run together")
        leaked = run("./probe", "leak", check=False)
        if leaked.returncode != 86 or "Direct leak of 1193 byte(s)" not in leaked.stderr:
            raise SystemExit("LeakSanitizer failed to report the deliberate leak")

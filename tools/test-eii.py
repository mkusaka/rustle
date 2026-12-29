"""Exercise EII linkage through local definitions and an external rlib."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

rustc, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
cmd = [rustc, f"-Zcodegen-backend={backend}", "--edition=2024",
       "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]
env = dict(os.environ, RUSTC_BOOTSTRAP="1")

with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        subprocess.run(args, cwd=tmp, env=env, check=True, timeout=90)

    Path(tmp, "decl.rs").write_text("""
#![feature(extern_item_impls)]
#[eii(initial)]
pub static COUNT: u64 = 10;

#[track_caller]
#[eii(report)]
pub fn caller() -> u32 { std::panic::Location::caller().line() }

#[eii(compute)]
pub fn calculate(x: u64) -> [u64; 4];

#[inline(never)]
pub fn invoke(x: u64) -> [u64; 4] { calculate(x) }
""")
    Path(tmp, "user.rs").write_text("""
#![feature(extern_item_impls)]
#[decl::compute]
fn fill(x: u64) -> [u64; 4] { [x; 4] }

#[cfg(replace)]
#[decl::initial]
static REPLACEMENT: u64 = 42;

#[cfg(replace)]
#[decl::report]
fn report_line() -> u32 { std::panic::Location::caller().line() + 1 }

fn main() {
    let line = line!() + 1;
    assert_eq!(decl::caller(), line + u32::from(cfg!(replace)));
    assert_eq!(decl::invoke(12), [12; 4]);
    assert_eq!(decl::COUNT, if cfg!(replace) { 42 } else { 10 });
    #[cfg(replace)]
    assert!(std::ptr::eq(&decl::COUNT, &REPLACEMENT));
}
""")
    for level in (0, 3):
        flags = [f"-Copt-level={level}", "-Ccodegen-units=2"]
        run(*cmd, *flags, "--crate-type=rlib", "decl.rs")
        for extra in ([], ["--cfg=replace"]):
            run(*cmd, *flags, "--extern=decl=libdecl.rlib", "user.rs", *extra)
            run("./user")

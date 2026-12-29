"""Check optional CFI, exception propagation and cleanup in the same backend."""
import os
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

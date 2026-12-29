"""Check cross-crate CLIF inlining, native fallbacks and both LTO drivers."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--emit=link",
       "-Copt-level=3", "-Ccodegen-units=4", "-Clinker=gcc", "-Clinker-features=-lld",
       "-Clink-arg=-fuse-ld=bfd"]
with tempfile.TemporaryDirectory() as tmp:
    dep = Path(tmp, "dep.rs")
    dep.write_text("""
#[unsafe(no_mangle)]
pub extern "C" fn rustle_transform(x: u64) -> u64 { x * 7 + 3 }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn rustle_unchanged(x: u64) -> u64 { x * 2 }
""")
    main = Path(tmp, "main.rs")
    main.write_text("""
fn main() {
    let n = std::hint::black_box(5);
    println!("{} {}", dep::rustle_transform(n), dep::rustle_unchanged(n));
}
""")
    subprocess.run([*cmd, "--crate-type=rlib", "-Clinker-plugin-lto", dep],
                   cwd=tmp, env=env, check=True, timeout=120)
    for mode in ("off", "thin", "fat"):
        subprocess.run([*cmd, "--crate-type=bin", "--extern", "dep=libdep.rlib",
                        f"-Clto={mode}", main], cwd=tmp, env=env, check=True, timeout=120)
        binary = Path(tmp, "main")
        if subprocess.check_output([binary], timeout=10) != b"38 10\n":
            raise SystemExit(f"Incorrect CLIF LTO result for {mode}")
        symbols = subprocess.check_output(["nm", "--defined-only", binary], text=True).split()
        if ("rustle_transform" in symbols) != (mode == "off") or "rustle_unchanged" not in symbols:
            raise SystemExit(f"Incorrect CLIF LTO inlining for {mode}")

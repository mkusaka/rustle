"""Verify that reversing training data changes branch layout."""
import re
from pgo import merge
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    source = root / "probe.rs"
    source.write_text("""
#[inline(never)]
#[unsafe(no_mangle)]
pub fn choose(x: i32) -> i32 {
    if x > 0 { std::hint::black_box(x*3) } else { std::hint::black_box(x+7) }
}
fn main() {
    let x = if std::env::args().len() > 1 { -1 } else { 1 };
    for _ in 0..500 { assert_eq!(choose(std::hint::black_box(x)), if x>0 {3} else {6}); }
}
""")
    exe = root / "probe"
    cmd = [compiler, f"-Zcodegen-backend={backend}", "-Zno-profiler-runtime", "-O",
           "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", source, "-o", exe]
    collector = root / "collector.o"
    subprocess.run(["gcc", "-DRUSTLE_PGO", "-fPIC", "-c",
                    Path(__file__).with_name("native-coverage.c"), "-o", collector], check=True)
    subprocess.run([*cmd, "-Cprofile-generate", f"-Clink-arg={collector}"], env=env, check=True)
    training = root / "train"
    exe.rename(training)
    for direction, args in (("jle", []), ("jg", ["negative"])):
        folder = root / direction
        folder.mkdir()
        for _ in range(2):
            subprocess.run([training, *args], env=dict(env, RUSTLE_PGO_DIR=str(folder)), check=True)
        profile = folder / "profile"
        merge(folder, profile)
        subprocess.run([*cmd, f"-Cprofile-use={profile}"], env=env, check=True)
        for test in ([], ["negative"]):
            subprocess.run([exe, *test], check=True)
        asm = subprocess.check_output(["objdump", "--disassemble=choose", exe], text=True)
        if "lock add" in asm or not re.search(rf"\b{direction}\b", asm):
            raise SystemExit(f"Unexpected branch layout: {asm}")
    profile.write_bytes(b"RUSTPGO1bad")
    bad = subprocess.run([*cmd, f"-Cprofile-use={profile}"], env=env, capture_output=True)
    if bad.returncode == 0 or b"Malformed Rustle profile" not in bad.stderr:
        raise SystemExit("Malformed native profile was not diagnosed")

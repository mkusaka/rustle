"""Check weak Rust definitions, ODR grouping and GNU ld override resolution."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
variants = ("linkonce", "linkonce_odr", "weak_odr")
names = [f"{prefix}_{kind}" for kind in variants for prefix in ("call", "data")]


def run(*args):
    result = subprocess.run(args, env=env, cwd=root, capture_output=True, timeout=120)
    if result.returncode:
        raise SystemExit(f"ODR test failed during {Path(args[0]).name} ({result.returncode})")
    return result.stdout.decode()


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for unit, marker in (("left", 17), ("right", 29)):
        source = "#![feature(linkage)]\n#![no_std]\n"
        for kind in variants:
            source += f"""
#[unsafe(no_mangle)]
#[linkage = "{kind}"]
#[inline(never)]
pub extern "C" fn call_{kind}() -> u32 {{ 5 }}
#[unsafe(no_mangle)]
#[linkage = "{kind}"]
pub static mut data_{kind}: u32 = 7;
"""
        # Both unrelated strong functions must survive COMDAT selection.
        # Exercise references inside the same CGU as the weak definitions.
        source += f"""
#[unsafe(no_mangle)]
pub extern "C" fn {unit}() -> u32 {{
    {marker} + call_linkonce() + call_linkonce_odr() + call_weak_odr()
        + unsafe {{ data_linkonce + data_linkonce_odr + data_weak_odr }}
}}
"""
        (root / f"{unit}.rs").write_text(source)
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--crate-type=lib",
            "--emit=obj", "-Cpanic=abort", "-Coverflow-checks=no", "-Ccodegen-units=1",
            "-Zfunction-sections=no", f"{unit}.rs")
        obj = f"{unit}.o"
        table = run("readelf", "-Ws", obj)
        for name in names:
            kind = "FUNC" if name.startswith("call_") else "OBJECT"
            if not re.search(rf"\b{kind}\s+WEAK\s+DEFAULT\s+\d+\s+{name}$", table, re.M):
                raise SystemExit(f"Missing weak definition for {name}")
        groups = run("readelf", "-W", "--section-groups", obj)
        for kind in variants:
            if (f"[call_{kind}]" in groups) != kind.endswith("_odr"):
                raise SystemExit(f"Incorrect COMDAT selection for {kind}")

    (root / "main.c").write_text("""
extern unsigned left(void), right(void);
int main(void) {
    return left() != 17 + EXPECTED || right() != 29 + EXPECTED;
}
""")
    (root / "strong.c").write_text("".join(
        f"unsigned call_{kind}(void) {{ return 11; }} unsigned data_{kind} = 13;\n"
        for kind in variants))
    for extra, expected in (([], 36), (["strong.c"], 72)):
        run("gcc", "-fuse-ld=bfd", f"-DEXPECTED={expected}", "main.c", "left.o", "right.o",
            *extra, "-o", "probe")
        run("./probe")

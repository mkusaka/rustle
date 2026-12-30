"""Check static musl executables, guard calls and relocation models on ARM64 and RV64GC."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


LIB = """
#![no_std]
unsafe extern "C" { static DATA: u64; }

#[unsafe(no_mangle)]
pub extern "C" fn guarded(x: u64) -> u64 {
    let mut frame = [x; 16];
    core::hint::black_box(&mut frame)[7].wrapping_add(unsafe { DATA })
}
"""

MAIN = """
#[unsafe(no_mangle)]
pub static DATA: u64 = 37;
unsafe extern "C" { fn guarded(x: u64) -> u64; }
fn main() {
    assert_eq!(unsafe { guarded(5) }, 42);
}
"""


def check(compiler, plugin, target):
    rv = target.startswith("riscv64")
    arch = "riscv64" if rv else "aarch64"
    models = ["small", "medium" if rv else "large"]
    native = f"host: {target.split('-')[0]}-unknown-linux-" in subprocess.check_output([compiler, "-vV"], text=True)
    prefix = "" if native else arch + "-linux-gnu-"
    runner = [] if native else ["qemu-" + arch]
    with tempfile.TemporaryDirectory() as directory:
        opts = dict(cwd=directory, text=True, timeout=120, env=dict(os.environ, LC_ALL="C", RUSTC_BOOTSTRAP="1"))

        def run(*args):
            return subprocess.check_output(args, **opts)

        Path(directory, "lib.rs").write_text(LIB)
        Path(directory, "main.rs").write_text(MAIN)
        flags = [compiler, "--target=" + target, "--edition=2024", "-Cpanic=abort",
                 "-Clinker=" + prefix + "gcc", "-Clink-arg=-fuse-ld=bfd", "-Clink-self-contained=yes",
                 "-Ctarget-feature=+crt-static", "-Ccodegen-units=1"]
        for backend in ("llvm", plugin):
            cmd = [*flags, f"-Zcodegen-backend={backend}"]
            for reloc, model, guard, opt in (("pic", "small", "none", 0), ("pie", "small", "strong", 3),
                                             ("static", "small", "all", 0), ("static", models[1], "strong", 3)):
                run(*cmd, "-Crelocation-model=" + reloc, "-Ccode-model=" + model, f"-Copt-level={opt}",
                    "-Zstack-protector=" + guard, "-Apartial_stack_protector",
                    "-Zallow-partial-mitigations=stack-protector", "--crate-type=lib", "--emit=obj", "lib.rs")
                records = run(prefix + "readelf", "-rW", "lib.o")
                for symbol in ("__stack_chk_guard", "__stack_chk_fail"):
                    if (symbol in records) != (guard != "none"):
                        raise SystemExit(f"{target} {backend} {guard} unexpected {symbol} relocation")
                kinds = {row[2] for row in map(str.split, records.splitlines()) if len(row) >= 5 and row[4] == "DATA"}
                if rv:
                    expected = "R_RISCV_GOT_HI20"
                    if reloc == "static":
                        expected = "R_RISCV_HI20" if model == "small" else "R_RISCV_PCREL_HI20"
                elif reloc != "static":
                    expected = "R_AARCH64_ADR_GOT_PAGE"
                elif backend != "llvm":
                    expected = "R_AARCH64_ABS64"
                elif model == "large":
                    expected = "R_AARCH64_MOVW_UABS_G3"
                else:
                    expected = "R_AARCH64_ADR_PREL_PG_HI21"
                if expected not in kinds:
                    raise SystemExit(f"{target} {backend} {model} {reloc} expected {expected}, got {kinds}")
                run(prefix + "ar", "crs", "libguarded.a", "lib.o")
                run(*cmd, "-Crelocation-model=" + reloc, "-Lnative=.", "-lstatic=guarded", "main.rs")
                elf = run(prefix + "readelf", "-lWd", "main")
                if "INTERP" in elf or "NEEDED" in elf:
                    raise SystemExit(f"{target} {backend} {reloc} produced a dynamic executable")
                run(*runner, "./main")
            print(f"{target} {backend} static musl guard and relocation tests passed", flush=True)

        for name, expected in (("code-models", models), ("relocation-models", ["pic", "default", "pie", "static"]),
                               ("stack-protector-strategies", ["all", "strong", "none"])):
            report = run(*cmd, "-Zunstable-options", "--print=" + name)
            if re.findall(r"^    (\S+)$", report, re.MULTILINE) != expected:
                raise SystemExit(f"{target} unexpected --print={name}: {report}")


if __name__ == "__main__":
    for target in ("aarch64-unknown-linux-musl", "riscv64gc-unknown-linux-musl"):
        check(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]), target)

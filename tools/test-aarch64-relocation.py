"""Check AArch64 GNU model queries, executable relocations and far static data."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SOURCE = """
#![no_std]
#[unsafe(link_section = ".rustle.far")]
#[unsafe(no_mangle)]
pub static mut FAR: u64 = 35;
unsafe extern "C" {
    static EXTRA: u64;
    fn sum(a: u64, b: u64) -> u64;
}
#[unsafe(no_mangle)]
pub extern "C" fn location() -> *mut u64 { &raw mut FAR }
#[unsafe(no_mangle)]
pub extern "C" fn answer() -> u64 { unsafe { sum(FAR, EXTRA) } }
"""

CALLER = """
#include <stdint.h>
typedef unsigned long U;
extern U *location(void), answer(void);
const U EXTRA = 7;
U sum(U a, U b) { return a + b; }
int main(void) {
    U *value = location();
#ifdef FAR_DATA
    if ((uintptr_t)value < 0x140000000UL) return 2;
#endif
    if (*value != 35 || answer() != 42) return 3;
    *value = 9;
    return answer() != 16;
}
"""


def main(compiler, plugin):
    target = "aarch64-unknown-linux-gnu"
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = "aarch64-linux-gnu-"
        guest_lib = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
        runner = ["qemu-aarch64", "-L", guest_lib]
    gcc, readelf = prefix + "gcc", prefix + "readelf"
    rustc.extend(["--target=" + target, "--edition=2024", "-Clinker=" + gcc])
    env = dict(os.environ, LC_ALL="C")
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)

        def run(*args):
            return subprocess.check_output(args, cwd=work, env=env, text=True, timeout=180)

        for name, expected in (
            ("relocation-models", ["pic", "default", "pie", "static"]),
            ("code-models", ["small", "large"]),
            ("stack-protector-strategies", ["all", "strong", "none"]),
        ):
            report = run(*rustc, "-Zunstable-options", "--print=" + name)
            if re.findall(r"^    (\S+)$", report, re.M) != expected:
                raise SystemExit(f"Unexpected AArch64 --print={name} output")
        (work / "far.rs").write_text(SOURCE)
        (work / "caller.c").write_text(CALLER)
        flags = [*rustc, "--crate-type=lib", "-Cpanic=abort", "-Ccodegen-units=1", "-O",
                 "-Cforce-unwind-tables=yes", "far.rs"]
        for model in ("kernel", "medium", "large"):
            bad = subprocess.run([*flags, "--emit=metadata=bad.rmeta", "-Ccode-model=" + model,
                                  "-Crelocation-model=pic"], cwd=work, env=env, text=True,
                                 capture_output=True, timeout=120)
            if not bad.returncode or "-Ccode-model=small" not in bad.stderr or (work / "bad.rmeta").exists():
                raise SystemExit(f"Missing AArch64 code-model diagnostic for {model}")
        for reloc, model in (("pic", "small"), ("pie", "small"), ("static", "small"), ("static", "large")):
            run(*flags, "-Crelocation-model=" + reloc, "-Ccode-model=" + model, "--emit=obj,asm")
            run(prefix + "as", "far.s", "-o", "rebuilt.o")
            for obj in ("far.o", "rebuilt.o"):
                entries = run(readelf, "-Wr", obj)
                if reloc == "static":
                    if "R_AARCH64_ADR_GOT_PAGE" in entries or "R_AARCH64_ABS64" not in entries:
                        raise SystemExit(f"Expected static AArch64 addresses for {model}")
                    link = ["-no-pie"]
                    if model == "large":
                        link.extend(["-DFAR_DATA", "-Wl,--section-start=.rustle.far=0x140000000"])
                else:
                    if "R_AARCH64_ADR_GOT_PAGE" not in entries:
                        raise SystemExit(f"Expected AArch64 GOT addresses for {reloc}")
                    link = ["-fPIE", "-pie"]
                run(gcc, "-fuse-ld=bfd", "-Wl,-z,text", *link, "caller.c", obj, "-o", "probe")
                run(*runner, "./probe")
            print(f"AArch64 {reloc} {model} GNU object and assembly passed")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

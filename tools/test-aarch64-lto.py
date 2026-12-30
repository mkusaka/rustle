"""Run ARM64 CLIF LTO across Rust rlibs, global assembly and native objects."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

DEP = """
#[unsafe(no_mangle)]
pub extern "C" fn leaf(x: u64) -> u64 { x * 7 + 3 }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn keep(x: u64) -> u64 { x * 2 }
"""

APP = """
fn main() {
    let n = std::hint::black_box(5);
    assert_eq!((dep::leaf(n), dep::keep(n)), (38, 10));
}
"""

API = """
core::arch::global_asm!(".text", ".globl obj_asm", "obj_asm:", "mov w0, #17", "ret");
#[unsafe(no_mangle)]
pub extern "C" fn obj_rust(x: u32) -> u32 { x * 3 + 3 }
"""

CALLER = """
extern unsigned obj_rust(unsigned);
extern unsigned obj_asm(void);
int main(void) { return obj_rust(13) != 42 || obj_asm() != 17; }
"""


def main(compiler, plugin):
    target = "aarch64-unknown-linux-gnu"
    report = subprocess.check_output([compiler, f"-Zcodegen-backend={plugin}", "-vV"], text=True, timeout=120)
    if "(rustle-aarch64-lto-v1)" not in report.split():
        raise SystemExit("Missing AArch64 CLIF LTO marker")
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = "aarch64-linux-gnu-"
        runner = ["qemu-aarch64", "-L", os.environ.get("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu")]
    gcc = prefix + "gcc"
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
    cmd = [compiler, f"-Zcodegen-backend={plugin}", "--edition=2024", "--target=" + target,
           "-Clinker=" + gcc, "-Clink-arg=-fuse-ld=bfd", "-Copt-level=3"]
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        opts = dict(env=env, cwd=root, timeout=180)

        def run(*args):
            return subprocess.check_output(args, **opts)

        for name, source in (("dep.rs", DEP), ("main.rs", APP), ("api.rs", API), ("caller.c", CALLER)):
            (root / name).write_text(source)
        run(*cmd, "--crate-type=rlib", "-Clinker-plugin-lto", "-Ccodegen-units=1", "dep.rs")
        archive = (root / "libdep.rlib").read_bytes()
        if b".rustle.clif.v3" not in archive:
            raise SystemExit("Missing native AArch64 CLIF summary")
        # Preserve metadata and the archive index but mark the object as
        # EM_X86_64. The compiler must reject it before importing any leaf.
        members = run(prefix + "ar", "t", "libdep.rlib").decode().splitlines()
        member, = (name for name in members if name.endswith(".o"))
        obj = run(prefix + "ar", "p", "libdep.rlib", member)
        if obj[:4] != b"\x7fELF" or obj[18:20] != b"\xb7\x00" or archive.count(obj) != 1:
            raise SystemExit("Expected a single ARM64 object in the Rust archive")
        (root / "libwrong.rlib").write_bytes(archive.replace(obj, obj[:18] + b"\x3e\x00" + obj[20:]))
        for mode in ("off", "thin", "fat"):
            flags = [*cmd, "-Clto=" + mode, "-Ccodegen-units=4", "main.rs"]
            run(*flags, "--extern=dep=libdep.rlib", "-o", "app")
            run(*runner, "./app")
            names = run(prefix + "nm", "--defined-only", "app").decode().split()
            if ("leaf" in names) != (mode == "off") or "keep" not in names:
                raise SystemExit(f"Incorrect ARM64 LTO leaf selection for {mode}")
            if mode == "off":
                continue
            failed = subprocess.run([*flags, "--extern=dep=libwrong.rlib", "-o", "wrong"],
                                    capture_output=True, **opts)
            if (failed.returncode != 1 or (root / "wrong").exists()
                    or b"ELF64 objects for the selected target" not in failed.stderr
                    or b"internal compiler error" in failed.stderr):
                raise SystemExit(f"Expected {mode} LTO to reject a wrong-architecture archive")
            # Force the single-object merge even in the ThinLTO driver.
            run(*cmd, "-Clto=" + mode, "-Ccodegen-units=1", "--crate-type=cdylib",
                "--emit=obj=api.o", "api.rs")
            run(gcc, "-fuse-ld=bfd", "-Wl,--gc-sections", "caller.c", "api.o",
                "-lpthread", "-ldl", "-lm", "-o", "caller")
            run(*runner, "./caller")
            print(f"AArch64 {mode} CLIF import, architecture mismatch and object merge passed")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

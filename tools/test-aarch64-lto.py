"""Run AArch64 or RV64 CLIF LTO across Rust rlibs, global assembly and native objects."""
import argparse
import os
from pathlib import Path
import subprocess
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
core::arch::global_asm!(".text", ".globl obj_asm", "obj_asm:", "INSTRUCTION", "ret");
#[unsafe(no_mangle)]
pub extern "C" fn obj_rust(x: u32) -> u32 { x * 3 + 3 }
"""

CALLER = """
extern unsigned obj_rust(unsigned);
extern unsigned obj_asm(void);
int main(void) { return obj_rust(13) != 42 || obj_asm() != 17; }
"""


def main(rv64=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--musl", action="store_true")
    args = parser.parse_args()
    compiler = args.compiler.resolve(strict=True)
    plugin = args.plugin.resolve(strict=True)
    arch = "riscv64" if rv64 else "aarch64"
    gnu_target = "riscv64gc-unknown-linux-gnu" if rv64 else "aarch64-unknown-linux-gnu"
    target = gnu_target.removesuffix("gnu") + "musl" if args.musl else gnu_target
    marker = "(rustle-rv64-lto-v1)" if rv64 else "(rustle-aarch64-lto-v1)"
    machine = b"\xf3\x00" if rv64 else b"\xb7\x00"
    api = API.replace("INSTRUCTION", "li a0, 17" if rv64 else "mov w0, #17")
    report = subprocess.check_output([compiler, f"-Zcodegen-backend={plugin}", "-vV"], text=True, timeout=120)
    if marker not in report.split():
        raise SystemExit(f"Missing {arch} CLIF LTO marker")
    prefix, runner = "", []
    if f"host: {target}" not in report and f"host: {gnu_target}" not in report:
        prefix = f"{arch}-linux-gnu-"
        guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}"]
        if not args.musl:
            runner += ["-L", guest_lib]
    gcc = prefix + "gcc"
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
    cmd = [compiler, f"-Zcodegen-backend={plugin}", "--edition=2024", "--target=" + target,
           "-Clinker=" + gcc, "-Clink-arg=-fuse-ld=bfd", "-Copt-level=3"]
    if args.musl:
        cmd.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        opts = dict(env=env, cwd=root, timeout=180)

        def run(*args):
            return subprocess.check_output(args, **opts)

        def execute(name):
            if args.musl and b"INTERP" in run("readelf", "-lW", name):
                raise SystemExit(f"Expected a static executable for {target}")
            run(*runner, "./" + name)

        for name, source in (("dep.rs", DEP), ("main.rs", APP), ("api.rs", api), ("caller.c", CALLER)):
            (root / name).write_text(source)
        run(*cmd, "--crate-type=rlib", "-Clinker-plugin-lto", "-Ccodegen-units=1", "dep.rs")
        archive = (root / "libdep.rlib").read_bytes()
        if b".rustle.clif.v3" not in archive:
            raise SystemExit(f"Missing native {arch} CLIF summary")
        # Preserve metadata and the archive index but mark the object as
        # EM_X86_64. The compiler must reject it before importing any leaf.
        members = run(prefix + "ar", "t", "libdep.rlib").decode().splitlines()
        member, = (name for name in members if name.endswith(".o"))
        obj = run(prefix + "ar", "p", "libdep.rlib", member)
        if obj[:4] != b"\x7fELF" or obj[18:20] != machine or archive.count(obj) != 1:
            raise SystemExit(f"Expected a single {arch} object in the Rust archive")
        (root / "libwrong.rlib").write_bytes(archive.replace(obj, obj[:18] + b"\x3e\x00" + obj[20:]))
        invalid = ["libwrong.rlib"]
        if rv64:
            if obj[48] & 0x0e != 4:
                raise SystemExit("Expected LP64D calling convention")
            soft = obj[:48] + bytes([obj[48] & ~6]) + obj[49:]
            (root / "libsoft.rlib").write_bytes(archive.replace(obj, soft))
            invalid.append("libsoft.rlib")
        for mode in ("off", "thin", "fat"):
            flags = [*cmd, "-Clto=" + mode, "-Ccodegen-units=4", "main.rs"]
            run(*flags, "--extern=dep=libdep.rlib", "-o", "app")
            execute("app")
            names = run(prefix + "nm", "--defined-only", "app").decode().split()
            if ("leaf" in names) != (mode == "off") or "keep" not in names:
                raise SystemExit(f"Incorrect {arch} LTO leaf selection for {mode}")
            if mode == "off":
                continue
            for filename in invalid:
                failed = subprocess.run([*flags, f"--extern=dep={filename}", "-o", "wrong"],
                                        capture_output=True, **opts)
                if (failed.returncode != 1 or (root / "wrong").exists()
                        or b"ELF64 objects for the selected target" not in failed.stderr
                        or b"internal compiler error" in failed.stderr):
                    raise SystemExit(f"Expected {mode} LTO to reject {filename}")
            # Force the single-object merge even in the ThinLTO driver.
            kind = "staticlib" if args.musl else "cdylib"
            run(*cmd, "-Clto=" + mode, "-Ccodegen-units=1", "--crate-type=" + kind,
                "--emit=obj=api.o", "api.rs")
            if args.musl:
                # The staticlib object already contains Rust allocator shims.
                # Link just the freestanding C caller and musl startup files.
                sysroot = Path(run(compiler, "--print=sysroot").decode().strip())
                crt = sysroot / "lib" / "rustlib" / target / "lib" / "self-contained"
                run(gcc, "-ffreestanding", "-fuse-ld=bfd", "-nostdlib", "-static", "-no-pie",
                    "-Wl,--gc-sections", crt / "crt1.o", crt / "crti.o", "caller.c", "api.o",
                    crt / "libc.a", "-lgcc", crt / "crtn.o", "-o", "caller")
            else:
                run(gcc, "-fuse-ld=bfd", "-Wl,--gc-sections", "caller.c", "api.o",
                    "-lpthread", "-ldl", "-lm", "-o", "caller")
            execute("caller")
            print(f"{target} {mode} CLIF import, architecture mismatch and object merge passed")


if __name__ == "__main__":
    main()

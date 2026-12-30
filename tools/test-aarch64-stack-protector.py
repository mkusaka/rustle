"""Verify AArch64 and RV64 GNU/Linux stack guards with C callers and glibc."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = """
#![no_std]
#![feature(explicit_tail_calls, rust_tail_cc)]
#![allow(incomplete_features)]
use core::hint::black_box;
#[unsafe(no_mangle)]
pub extern "C" fn guarded(x: u64, y: f64) -> u64 {
    let frame = (x, [0u64; 32]);
    black_box(&frame).0.wrapping_add(y as u64)
}
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "tail" fn plain(x: u64) -> u64 { x.wrapping_add(1) }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "tail" fn indirect(x: u64) -> u64 {
    let f = black_box(plain as extern "tail" fn(u64) -> u64);
    become f(x)
}
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "tail" fn direct(x: u64) -> u64 { become plain(x) }
#[unsafe(no_mangle)]
pub extern "C" fn bridge(x: u64) -> u64 {
    indirect(direct(plain(x)))
}
"""

CALLER = """
extern unsigned long guarded(unsigned long, double);
extern unsigned long bridge(unsigned long);
int main(void) {
    return guarded(40, 2.5) != 42 || bridge(39) != 42;
}
"""


def main(compiler, plugin, rv64=False):
    arch = "riscv64" if rv64 else "aarch64"
    target = "riscv64gc-unknown-linux-gnu" if rv64 else "aarch64-unknown-linux-gnu"
    marker = "(rustle-rv64-ssp-v1)" if rv64 else "(rustle-aarch64-ssp-v1)"
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    if marker not in report.split():
        raise SystemExit(f"Expected the staged {arch} stack protection backend")
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = f"{arch}-linux-gnu-"
        guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}", "-L", guest_lib]
    gcc = prefix + "gcc"
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)

        def run(*args):
            return subprocess.check_output(args, cwd=work, env=dict(os.environ, LC_ALL="C"),
                                           text=True, timeout=180)

        (work / "caller.c").write_text(CALLER)
        flags = [*rustc, "--edition=2024", "-Ccodegen-units=1", "--emit=obj", "--crate-type=lib",
                 "-Cpanic=abort", "-Apartial_stack_protector", "-Zallow-partial-mitigations=stack-protector"]
        (work / "empty.rs").write_text("#![feature(no_core)] #![no_core]")
        unsupported = subprocess.run([*flags, "--target=" + target.removesuffix("linux-gnu") + "freebsd",
                                      "-Zstack-protector=all", "empty.rs"], cwd=work, timeout=120,
                                     capture_output=True, text=True)
        if not unsupported.returncode or "stack protection requires" not in unsupported.stderr:
            raise SystemExit(f"Missing diagnostic outside the supported ABI: {unsupported.stderr}")
        source = work / "guards.rs"
        # The pinned RV64 emitter supports C sibling calls. The dedicated
        # Tail convention here is specific to the AArch64 fixture.
        source.write_text(SOURCE.replace('extern "tail"', 'extern "C"')
                          .replace(", rust_tail_cc", "") if rv64 else SOURCE)
        for level in ("0", "3"):
            for mode in ("none", "strong", "all"):
                run(*flags, "--target=" + target, "-Clinker=" + gcc, "-Copt-level=" + level,
                    "-Zstack-protector=" + mode, source, "-o", "probe.o")
                asm = run(prefix + "objdump", "-dr", "probe.o")
                for marker in ("__stack_chk_fail", "__stack_chk_guard", "__rustle_ssp_"):
                    if (marker in asm) != (mode != "none"):
                        raise SystemExit(f"Unexpected {marker} at {mode}, O{level}")
                for name in ("guarded", "plain", "direct", "indirect"):
                    # RV64 GOT references have local labels. Objdump inserts
                    # blank lines at those labels inside a single function.
                    body = asm.split(f"<{name}>:\n", 1)[1].split("Disassembly of section ", 1)[0]
                    if mode == "all" or (mode == "strong" and name == "guarded"):
                        if not 0 <= body.find("_save") < body.find("_check"):
                            raise SystemExit(f"Missing guards for {name} at {mode}, O{level}")
                    if mode == "strong" and level == "3" and name == "plain" and "__rustle_ssp_" in body:
                        raise SystemExit("Strong mode unnecessarily guarded a register-only function")
                link = [gcc, "-fuse-ld=bfd", "-fstack-protector-all", "caller.c", "probe.o", "-o", "probe"]
                run(*link, "-fPIE", "-pie", "-Wl,-z,text")
                run(*runner, "./probe")
                if mode == "all":
                    run(*link, "-static")
                    run(*runner, "./probe")
                    # Check guard relocations also survive GNU assembly.
                    run(*flags, "--target=" + target, "-Clinker=" + gcc, "-Copt-level=" + level,
                        "-Zstack-protector=all", "--emit=asm=guards.s", source)
                    run(prefix + "as", "guards.s", "-o", "probe.o")
                    run(*link, "-fPIE", "-pie", "-Wl,-z,text")
                    run(*runner, "./probe")
    print(f"{arch} stack protection passed none, strong, all, glibc PIE and static links")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

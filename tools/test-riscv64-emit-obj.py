"""Verify GNU RV64 object output retains assembly, relocations and compressed DWARF."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = """
core::arch::global_asm!(
    ".text", ".globl helper", ".type helper,@function",
    "helper:", "addi a0,a0,1", "ret", ".size helper,.-helper"
);
unsafe extern "C" { fn helper(x: u64) -> u64; }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn answer(mut x: u64) -> u64 {
    unsafe {
        core::arch::asm!("addi {x}, {x}, 1", x = inout(reg) x);
        helper(x)
    }
}
"""
CALLER = """
extern unsigned long answer(unsigned long);
int main(void) { return answer(40) != 42; }
"""


def main(compiler, plugin):
    target = "riscv64gc-unknown-linux-gnu"
    native = f"host: {target}" in subprocess.check_output([compiler, "-vV"], text=True)
    prefix = "" if native else "riscv64-linux-gnu-"
    root = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
    runner = [] if native else ["qemu-riscv64", "-L", root]
    gcc = prefix + "gcc"
    flags = [compiler, "--target", target, "--edition=2024", "-Ccodegen-units=1",
             "-Cpanic=abort", "-g", f"-Clinker={gcc}", "-Clink-arg=-fuse-ld=bfd"]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "caller.c").write_text(CALLER)
        (work / "funcs.rs").write_text("#![no_std]\n" + SOURCE + "".join(
            f'#[unsafe(no_mangle)] pub extern "C" fn compressed_{n}(x: u32) -> u32 '
            f'{{ x.wrapping_add({n}) }}\n' for n in range(32)))
        (work / "both.rs").write_text(SOURCE + "fn main() { assert_eq!(answer(40), 42); }")

        def run(*args):
            return subprocess.check_output(args, cwd=work, text=True, timeout=180,
                                           env=dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C",
                                                    DEBUGINFOD_URLS=""))

        def check_helper(path):
            symbols = run(prefix + "nm", path)
            if sum(line.endswith(" T helper") for line in symbols.splitlines()) != 1:
                raise AssertionError(f"{path} must define the global assembly symbol once")

        for label, backend in (("LLVM", "llvm"), ("Rustle", plugin)):
            rustc = [*flags, f"-Zcodegen-backend={backend}"]
            for mode in ("none", "zlib", "zstd"):
                run(*rustc, "--crate-type=lib", "--emit=obj", f"-Zdebuginfo-compression={mode}", "funcs.rs")
                check_helper("funcs.o")
                sections = run(prefix + "readelf", "-tW", "funcs.o")
                info = sections.split("] .debug_info\n", 1)[1].splitlines()
                if ("COMPRESSED" in info[1]) != (mode != "none"):
                    raise AssertionError(f"{label} wrong debug flags for {mode}")
                if mode != "none" and not info[2].strip().startswith(mode.upper() + ","):
                    raise AssertionError(f"{label} wrong compression method for {mode}")
                if "compressed_21" not in run(prefix + "readelf", "--debug-dump=info", "funcs.o"):
                    raise AssertionError(f"{label} missing DWARF function for {mode}")
                run(gcc, "-fuse-ld=bfd", "-Wl,--gc-sections", "caller.c", "funcs.o", "-o", "probe")
                run(*runner, "./probe")
            run(*rustc, "--emit=obj,link", "both.rs")
            check_helper("both.o")
            run(*runner, "./both")
            print(f"RV64 {label} object, link and DWARF modes passed", flush=True)

        # Reassemble the Rustle listing using GNU as. Exercise relocations
        # originating in CLIF, a separate GNU object, DWARF and link-order data.
        for emit in ("asm", "asm,obj"):
            run(*flags, f"-Zcodegen-backend={plugin}", "--crate-type=lib", f"--emit={emit}",
                "-Zemit-stack-sizes", "-Zpatchable-function-entry=7,3", "funcs.rs")
            listing = (work / "funcs.s").read_text()
            for token in (".option norelax", "R_RISCV_", ".stack_sizes", ".debug_info", "<helper>:"):
                if token not in listing:
                    raise AssertionError(f"Missing {token} in GNU assembly")
            run(prefix + "as", "funcs.s", "-o", "replay.o")
            check_helper("replay.o")
            if "compressed_21" not in run(prefix + "readelf", "--debug-dump=info", "replay.o"):
                raise AssertionError("Missing DWARF in reassembled RV64 output")
            run(gcc, "-fuse-ld=bfd", "-Wl,--gc-sections", "caller.c", "replay.o", "-o", "replayed")
            run(*runner, "./replayed")
            print(f"RV64 Rustle --emit={emit} GNU assembly round trip passed", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

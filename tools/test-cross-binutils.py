"""Check standalone Linux object and assembly emission without a linker override."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SOURCE = """
#![no_std]
core::arch::global_asm!(".text", ".globl step", "step:", "STEP", "ret");
unsafe extern "C" { fn step(x: usize) -> usize; }
#[unsafe(no_mangle)]
pub extern "C" fn twice(mut x: usize) -> usize {
    unsafe {
        core::arch::asm!("INCREMENT", x = inout(reg) x);
        step(x)
    }
}
"""


def main(compiler, plugin):
    host = subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    for arch, triple, machine, step, increment in (
        ("aarch64", "aarch64", 183, "add x0, x0, #1", "add {x}, {x}, #1"),
        ("riscv64", "riscv64gc", 243, "addi a0, a0, 1", "addi {x}, {x}, 1"),
    ):
        prefix = "" if f"host: {triple}-" in host else f"{arch}-linux-gnu-"
        for libc in ("gnu", "musl"):
            target = f"{triple}-unknown-linux-{libc}"
            with tempfile.TemporaryDirectory() as tmp:
                opts = dict(cwd=tmp, timeout=120, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
                Path(tmp, "test.rs").write_text(SOURCE.replace("STEP", step).replace("INCREMENT", increment))
                subprocess.run([compiler, f"-Zcodegen-backend={plugin}", "--target", target, "--crate-type=lib",
                                "--edition=2024", "--emit=obj,asm", "-Ccodegen-units=1", "-g",
                                "-Zdebuginfo-compression=zlib", "test.rs"], check=True, **opts)
                subprocess.run([prefix + "as", "test.s", "-o", "replay.o"], check=True, **opts)
                for name in ("test.o", "replay.o"):
                    elf = Path(tmp, name).read_bytes()
                    if elf[:6] != b"\x7fELF\x02\x01" or int.from_bytes(elf[18:20], "little") != machine:
                        raise AssertionError(f"{target} {name} has the wrong ELF machine")
                    symbols = subprocess.check_output([prefix + "nm", "--defined-only", name], text=True, **opts)
                    for symbol in ("step", "twice"):
                        if sum(line.endswith(" T " + symbol) for line in symbols.splitlines()) != 1:
                            raise AssertionError(f"{target} {name} expected one definition of {symbol}")
                print(f"{target} implicit binutils selection and assembly replay passed", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

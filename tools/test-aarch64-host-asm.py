"""Check separate GNU assembly objects and private symbol operands on ARM64."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile


def main(compiler, plugin):
    source = Path(__file__).with_name("test-host-asm.rs").resolve()
    loader = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    with tempfile.TemporaryDirectory() as work:
        tools = source.parent
        stage0 = runpy.run_path(str(tools / "test-stage0-driver.py"))
        os.environ.update(RUSTC_WRAPPER=str(tools / "clif-rustc"), RUSTLE_BUILD_CLIF="cranelift")
        root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
        stage0["check"](root, Path(work))
        stage0["traced"]([Path(work) / "stage0-driver", "-Zcodegen-backend=cranelift",
                          "--target=aarch64-unknown-linux-gnu", "--edition=2024",
                          "-Clinker=aarch64-linux-gnu-gcc", "-Clink-arg=-fuse-ld=bfd",
                          "-Ccodegen-units=1", "assembly.rs", "-o", "preview"],
                         work, {"rustc": 0, "stage0-driver": 2, "aarch64-linux-gnu-as": 1})
        subprocess.run(["qemu-aarch64", "-L", loader, "./preview"],
                       check=True, cwd=work, timeout=30)
        for level in ("0", "3"):
            for emit in ("link", "obj,link"):
                subprocess.run([compiler, "-Zcodegen-backend=" + plugin,
                                "--target=aarch64-unknown-linux-gnu", "--edition=2024",
                                "-Clinker=aarch64-linux-gnu-gcc", "-Clink-arg=-fuse-ld=bfd",
                                "-Ccodegen-units=1", "-Copt-level=" + level,
                                "--crate-name=probe", "--emit=" + emit, source],
                               check=True, cwd=work, timeout=90)
                subprocess.run(["qemu-aarch64", "-L", loader, "./probe"],
                               check=True, cwd=work, timeout=30)
                if emit == "obj,link":
                    symbols = subprocess.check_output(["aarch64-linux-gnu-nm", "probe.o"],
                                                      text=True, cwd=work)
                    if " T rustle_probe" not in symbols or " U __rustle_asm_" in symbols:
                        raise AssertionError("missing assembly definition or unresolved alias")
                    (Path(work) / "probe.o").unlink()
    print("AArch64 GNU assembly host probe passed link and obj,link at levels 0 and 3")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

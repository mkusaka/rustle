"""Link direct s390x calls as PIC and guard soft-float function signatures."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
CALLS = b"""
unsafe extern "C" { fn helper(n:u64)->u64; fn consume(a:i32,b:f64,c:u64)->u64; }
#[unsafe(no_mangle)] pub extern "C" fn direct(n:u64)->u64 { unsafe {helper(n)} }
#[unsafe(no_mangle)] pub extern "C" fn direct_float(a:i32,b:f64,c:u64)->u64 {
    unsafe {consume(a,b,c)}
}
"""
FLOAT = b"""
#[unsafe(no_mangle)] pub extern "C" fn third(a:i32,b:f64,c:u64)->u64 { c }
"""


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    linker, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    with tempfile.TemporaryDirectory() as cwd:
        def build(target, source, reject=False):
            cmd = [compiler, "-Zcodegen-backend="+plugin, "--target", target,
                   "--crate-type=lib", "-Cpanic=abort", "-O", "-Awarnings",
                   "--emit=obj", "-o", "test.o", "-"]
            result = subprocess.run(cmd, cwd=cwd, input=SOURCE+source,
                                    capture_output=True, timeout=60)
            if reject:
                if not result.returncode or b"soft-float signatures" not in result.stderr:
                    raise AssertionError("missing s390x soft-float ABI diagnostic")
            elif result.returncode:
                raise AssertionError(f"s390x compilation failed on {target}")

        for target in ("s390x-unknown-linux-gnu", "s390x-unknown-linux-musl"):
            build(target, CALLS)
            relocs = subprocess.check_output(["readelf", "-Wr", "test.o"], cwd=cwd, text=True)
            for symbol in ("helper", "consume"):
                if not any("R_390_PLT32DBL" in line and symbol in line for line in relocs.splitlines()):
                    raise AssertionError(f"expected PLT call to {symbol} on {target}")
            subprocess.run([linker, "-flavor", "gnu", "-m", "elf64_s390", "-shared",
                            "-z", "text", "test.o", "-o", "test.so"], cwd=cwd, check=True, timeout=30)
            print(f"{target} linked direct calls as PIC")
        cfg = [compiler, "-Zcodegen-backend="+plugin, "--target", "s390x-unknown-none-softfloat",
               "-Dwarnings", "--print", "cfg"]
        subprocess.run(cfg, cwd=cwd, check=True, stdout=subprocess.DEVNULL, timeout=30)
        build("s390x-unknown-none-softfloat", b"")
        build("s390x-unknown-none-softfloat", FLOAT, reject=True)
        print("s390x soft-float accepted integer code and rejected unsupported FP signatures")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

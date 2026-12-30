"""Build and check the temporary compiler used to bootstrap GNU-as Cranelift."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def traced(command, work, expected):
    # The pinned driver loads libLLVM even with Cranelift selected. Count
    # executable starts to catch the preview re-entering the stock compiler.
    with tempfile.TemporaryDirectory(dir=work) as folder:
        env = dict(os.environ, LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(Path(folder) / "trace"))
        subprocess.run(command, cwd=work, env=env, check=True, timeout=120)
        seen = []
        for log in Path(folder).glob("trace.*"):
            for line in log.read_text(errors="replace").splitlines():
                if "initialize program:" in line:
                    seen.append(Path(line.split("initialize program:", 1)[1].strip()).name)
        if any(seen.count(name) != count for name, count in expected.items()):
            raise SystemExit("Unexpected stage0 compiler or assembler invocation")


def check(root, work):
    wrapper = os.environ["RUSTC_WRAPPER"]
    compiler = root / "bin/rustc"
    driver = work / "stage0-driver"
    source = Path(__file__).resolve().with_name("stage0-driver.rs")
    traced([wrapper, compiler, "--edition=2024", source, "-L", root / "lib", "-o", driver],
           work, {"rustc": 1, "as": 0})
    for query in ("--print=sysroot", "--print=cfg", "-vV", "--version"):
        def output(binary):
            return subprocess.check_output([wrapper, binary, query], cwd=work, timeout=60)
        direct = subprocess.check_output([driver, query], cwd=work, timeout=60)
        if output(driver) != direct or direct != output(compiler):
            raise SystemExit(f"Unexpected stage0 driver result for {query}")

    source = work / "assembly.rs"
    source.write_text(r'''
core::arch::global_asm!(
    ".pushsection .rodata", ".global stage0_bytes", "stage0_bytes:",
    r#".ascii "{{{{x}}}}""#, ".popsection"
);
unsafe extern "C" { static stage0_bytes: [u8; 5]; }
fn main() {
    let mut x = 41u32;
    unsafe {
        assert_eq!(stage0_bytes, *b"{{x}}");
        #[cfg(target_arch = "aarch64")]
        core::arch::asm!("add {0:w}, {0:w}, #1", inout(reg) x, options(nostack));
        #[cfg(target_arch = "x86_64")]
        core::arch::asm!("inc {0:e}", inout(reg) x, options(nostack));
    }
    assert_eq!(x, 42);
}
''')
    probe = work / "probe"
    traced([wrapper, driver, "--crate-name", "rustc_stage0_probe", "--edition=2024",
            "-Ccodegen-units=1", source, "-o", probe], work,
           {"rustc": 0, "stage0-driver": 2, "as": 1})
    subprocess.run([probe], cwd=work, check=True, timeout=30)

    host = next(line.split()[1] for line in subprocess.check_output([compiler, "-vV"], text=True).splitlines()
                if line.startswith("host: "))
    obj = work / "invalid.o"
    for args, error in (
        (["-Zcodegen-backend=llvm", "--emit=obj", "-o", obj, "-"], "Expected the stage0"),
        (["--target", host, "--crate-type", "staticlib", "--emit",
          "obj", "-o", obj, "-", "-Abad_asm_style", "-Zcodegen-backend=llvm",
          "-Zunstable-options"], "Unexpected Cranelift assembly wrapper"),
    ):
        result = subprocess.run([driver, *args], cwd=work, input="fn main() {}", text=True,
                                capture_output=True, timeout=30)
        if result.returncode == 0 or error not in result.stderr or obj.exists():
            raise SystemExit("Invalid stage0 assembly request was not rejected")


if __name__ == "__main__":
    check(*[Path(arg).resolve(strict=True) for arg in sys.argv[1:]])

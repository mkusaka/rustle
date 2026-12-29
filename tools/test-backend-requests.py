"""Verify early errors before LLVM-specific outputs or partial files are written."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    source = root / "request.rs"
    source.write_text("#![no_std]\npub fn identity(x: u32) -> u32 { x }\n")
    output = root / "out"
    output.mkdir()
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--crate-type=lib", "-Zunstable-options",
           source, "--out-dir", output]
    for flag in (
        "--emit=llvm-ir", "--emit=llvm-bc", "--emit=thin-link-bitcode",
        "-Cremark=unknown", "-Zlint-llvm-ir",
        "-Zllvm-target-feature=+avx2",
    ):
        result = subprocess.run([*cmd, flag], cwd=tmp, env=env, text=True,
                                capture_output=True, timeout=60)
        key = flag if flag.startswith("--emit=") else flag.split("=")[0]
        if (result.returncode == 0 or any(output.iterdir()) or
                f"{key} is not supported by Rustle Cranelift" not in result.stderr):
            raise SystemExit(f"Missing early diagnostic for {flag}: {result.stderr}")
    subprocess.run([*cmd, "--emit=obj", "-Zfunction-return=keep", "-Zlint-llvm-ir=no",
                    "-Zindirect-branch-cs-prefix=no", "-Zretpoline=no",
                    "-Zretpoline-external-thunk=no"], cwd=tmp, env=env, check=True, timeout=60)

    source.write_text("""#![no_std]
#[unsafe(no_mangle)]
pub fn branch(n: u32) -> u32 {
    if n == 0 { 7 } else { 5 }
}
""")
    for flags in ([], ["-Cremark=all"], ["-Cremark=clif-branch"]):
        result = subprocess.run([*cmd, "--emit=obj", "-Zmir-opt-level=0", *flags],
                                cwd=tmp, env=env, check=True, text=True,
                                capture_output=True, timeout=60)
        if ("clif-branch: folded comparison" in result.stderr) != bool(flags):
            raise SystemExit(f"Wrong branch remark selection {flags}: {result.stderr}")

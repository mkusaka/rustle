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
        "-Zcodegen-emit-retag", "-Zcodegen-emit-retag=no-precise-im,no-precise-pin",
        "-Cremark=all", "-Zlint-llvm-ir", "-Zfunction-return=thunk-extern",
        "-Zindirect-branch-cs-prefix", "-Zretpoline", "-Zretpoline-external-thunk",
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

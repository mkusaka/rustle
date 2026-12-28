"""Direct compiler invocations must not silently skip requested instrumentation."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as tmp:
    output = Path(tmp) / "probe.o"
    source = Path(tmp) / "probe.rs"
    source.write_text("#![no_std]\npub fn identity(x: u32) -> u32 { x }\n")
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--crate-type=lib", "--emit=obj",
           source, "-o", output]
    for flag in (
        "-Cprofile-generate", "-Cprofile-use=probe.rs", "-Cprofile-sample-use=probe.rs",
        "-Clinker-plugin-lto", "-Cpasses=unavailable", "-Zsanitizer=address",
        "-Zinstrument-xray=always", "-Zcf-protection=full", "-Zpatchable-function-entry=4,2",
        "-Zthinlto", "-Zdylib-lto",
        "-Zllvm-plugins=unavailable", "-Zllvm-time-trace", "-Zprint-llvm-passes",
        "-Ztime-llvm-passes", "-Zverify-llvm-ir",
    ):
        result = subprocess.run([*cmd, flag], cwd=tmp, env=env, text=True,
                                capture_output=True, timeout=60)
        expected = flag.split("=")[0] + " is not supported by Rustle Cranelift"
        if result.returncode == 0 or output.exists() or expected not in result.stderr:
            raise SystemExit(f"Missing backend diagnostic for {flag}: {result.stderr}")
    subprocess.run([*cmd, "-Clinker-plugin-lto=no", "-Zinstrument-xray=never",
                    "-Zcf-protection=none", "-Zstack-protector=none", "-Zemit-stack-sizes=no",
                    "-Zthinlto=no", "-Zdylib-lto=no", "-Zverify-llvm-ir=no"],
                   cwd=tmp, env=env, check=True, timeout=60)
    if not output.read_bytes().startswith(b"\x7fELF"):
        raise SystemExit("Expected an ELF object when instrumentation is disabled")

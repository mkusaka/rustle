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
    version = subprocess.check_output([compiler, f"-Zcodegen-backend={backend}", "-vV"],
                                      env=env, text=True)
    z_outputs = "(rustle-z-output-v1)" in version.split()
    for flag in (
        "-Cprofile-generate", "-Cprofile-use=probe.rs", "-Cprofile-sample-use=probe.rs",
        "-Clinker-plugin-lto", "-Cpasses=unavailable", "-Zsanitizer=address", "-Zsanitizer=leak",
        *(() if "(rustle-xray-skip-entry-v1)" in version.split() else ("-Zinstrument-xray=always,skip-entry",)),
        "-Zinstrument-xray=always,skip-entry,skip-exit",
        *(() if "(rustle-xray-select-v1)" in version.split() else (
            "-Zinstrument-xray=skip-exit", "-Zinstrument-xray=skip-exit,ignore-loops",
            "-Zinstrument-xray=skip-exit,instruction-threshold=7",
        )),
        *(() if "(rustle-xray-exit-v1)" in version.split() else (
            "-Zinstrument-xray=always", "-Zinstrument-xray=always,ignore-loops,instruction-threshold=7",
        )),
        *(() if z_outputs else ("-Zthinlto", "-Zdylib-lto")),
        "-Zllvm-plugins=unavailable", "-Zllvm-time-trace", "-Zprint-llvm-passes",
        "-Ztime-llvm-passes", "-Zverify-llvm-ir", "-Zllvm-writable", "-Zinline-llvm=no",
    ):
        result = subprocess.run([*cmd, flag], cwd=tmp, env=env, text=True,
                                capture_output=True, timeout=60)
        expected = flag.split("=")[0] + " is not supported by Rustle Cranelift"
        if flag.startswith("-Cprofile-sample-use=") and "(rustle-samples-v1)" in version.split():
            expected = "Invalid sample text profile"
        if result.returncode == 0 or output.exists() or expected not in result.stderr:
            raise SystemExit(f"Missing backend diagnostic for {flag}: {result.stderr}")
    if z_outputs:
        result = subprocess.run([*cmd, "-Zthinlto"], cwd=tmp, env=env, text=True, check=True,
                                capture_output=True, timeout=60)
        if "rustc disabled local ThinLTO" not in result.stderr or not output.is_file():
            raise SystemExit("Expected a diagnostic for forced single-unit recompilation")
        output.unlink()
    subprocess.run([*cmd, "-Clinker-plugin-lto=no", "-Zinstrument-xray=never",
                    "-Zcf-protection=none", "-Zstack-protector=none", "-Zemit-stack-sizes=no",
                    "-Zthinlto=no", "-Zdylib-lto=no", "-Zverify-llvm-ir=no",
                    "-Zllvm-writable=no", "-Zinline-llvm=yes"],
                   cwd=tmp, env=env, check=True, timeout=60)
    if not output.read_bytes().startswith(b"\x7fELF"):
        raise SystemExit("Expected an ELF object when instrumentation is disabled")

    # The GNU linker accepts an empty DWP when Cranelift supplies no
    # DWARF units. Reject the request before producing an object or link.
    source.write_text("fn main() {}\n")
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--crate-type=bin",
           "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
           source, "-o", output]
    for mode in ("packed", "unpacked"):
        split = f"-Csplit-debuginfo={mode}"
        output.unlink(missing_ok=True)
        Path(tmp, "debug.args").write_text(f"-g\n{split}\n-Cdwarf-version=6\n")
        for args in (["@debug.args"], ["-Cdebuginfo=limited", split, "--emit=obj", "-Cdwarf-version=6"],
                     ["-Cdebuginfo=line-tables-only", split, "-Zsplit-dwarf-kind=single", "-Cdwarf-version=6"]):
            result = subprocess.run([*cmd, *args], cwd=tmp, env=env, text=True,
                                    capture_output=True, timeout=60)
            if (result.returncode == 0 or output.exists() or list(Path(tmp).glob("*.dw[op]"))
                    or "-Csplit-debuginfo=off" not in result.stderr):
                raise SystemExit(f"Expected early diagnostic for {mode}: {result.stderr}")
        for args in (["-g", split, "--emit=metadata"], ["-g", split, "-Cdebuginfo=0"],
                     ["-g", split, "-Csplit-debuginfo=off"]):
            subprocess.run([*cmd, *args], cwd=tmp, env=env, check=True, timeout=60)
            if "--emit=metadata" not in args:
                subprocess.run([output], cwd=tmp, env=env, check=True, timeout=60)
            output.unlink()
    mixed = Path(tmp, "mixed")
    mixed.mkdir()
    result = subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--crate-type=lib",
                             "--emit=metadata,link", "-g", "-Csplit-debuginfo=packed", "-Cdwarf-version=6",
                             source, "--out-dir", mixed], cwd=tmp, env=env, text=True,
                            capture_output=True, timeout=60)
    if result.returncode == 0 or any(mixed.iterdir()) or "-Csplit-debuginfo=off" not in result.stderr:
        raise SystemExit("Expected split DWARF rejection before publishing metadata")

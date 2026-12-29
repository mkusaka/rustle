"""Check ELF DWARF compression before the final linker can mask missing support."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.run(args, cwd=tmp, env=env, check=True, timeout=120,
                              text=True, stdout=subprocess.PIPE).stdout

    # Repetitive DIEs ensure compression wins even after the ELF header.
    Path(tmp, "probe.rs").write_text("#![no_std]\n" + "".join(
        f'#[unsafe(no_mangle)] pub extern "C" fn compressed_{n}(x: u32) -> u32 '
        f'{{ x.wrapping_add({n}) }}\n' for n in range(32)))
    Path(tmp, "caller.c").write_text("""
extern unsigned compressed_21(unsigned);
int main(void) { return compressed_21(21) != 42; }
""")
    for mode in ("none", "zlib", "zstd"):
        run(compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=1",
            "--emit=obj", "--crate-type=lib", "-Cpanic=abort", "-Cdebuginfo=2",
            f"-Zdebuginfo-compression={mode}", "probe.rs", "-o", "probe.o")
        sections = run("readelf", "-tW", "probe.o")
        info = sections.split("] .debug_info\n", 1)[1].splitlines()
        if ("COMPRESSED" in info[1]) != (mode != "none"):
            raise SystemExit(f"Incorrect DWARF compression for {mode}")
        if mode != "none" and not info[2].strip().startswith(mode.upper() + ","):
            raise SystemExit(f"Unexpected ELF compression algorithm for {mode}")
        if "compressed_21" not in run("readelf", "--debug-dump=info", "probe.o"):
            raise SystemExit(f"Unable to read DWARF for {mode}")
        run("gcc", "-fuse-ld=bfd", "caller.c", "probe.o", "-o", "probe")
        run("./probe")

    # A missing compressor must fail before rustc publishes the object.
    tool = Path(tmp, "objcopy")
    tool.write_text("#!/bin/sh\nexit 91\n")
    tool.chmod(0o755)
    failed = subprocess.run(
        [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=1",
         "--emit=obj", "--crate-type=lib", "-Cpanic=abort", "-Cdebuginfo=2",
         "-Zdebuginfo-compression=zlib", "probe.rs", "-o", "failed.o"],
        cwd=tmp, env=dict(env, PATH=tmp + os.pathsep + env["PATH"]), text=True,
        capture_output=True, timeout=120)
    if (failed.returncode != 1 or Path(tmp, "failed.o").exists()
            or "objcopy --compress-debug-sections=zlib failed" not in failed.stderr):
        raise SystemExit("Expected a compression error without a published object")

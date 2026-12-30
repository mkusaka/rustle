"""Exercise AArch64 and RV64 Linux instrumentation natively or under user-mode QEMU."""
import argparse
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

TOOLS = Path(__file__).resolve().parent
PROBE = runpy.run_path(str(TOOLS / "test-ohm-instrumentation.py"))


def check(compiler, plugin, directory, arch="aarch64", musl=False):
    rv = arch == "riscv64"
    target = "riscv64gc-unknown-linux-gnu" if rv else "aarch64-unknown-linux-gnu"
    report = subprocess.check_output([compiler, f"-Zcodegen-backend={plugin}", "-vV"],
                                     text=True, timeout=120)
    if rv and not {"(rustle-rv64-cov-v1)", "(rustle-rv64-pgo-v1)",
                   "(rustle-rv64-samples-v1)"} <= set(report.split()):
        raise SystemExit("Expected RV64 coverage and PGO backend support")
    native = f"host: {target}" in report
    link_flags = []
    if musl:
        target = target.removesuffix("gnu") + "musl"
        native |= f"host: {target}" in report
        link_flags = ["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"]
    guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
    runner = [] if native else [f"qemu-{arch}"]
    if not musl and not native:
        runner += ["-L", guest_lib]
    prefix = "" if native else f"{arch}-linux-gnu-"
    gcc = prefix + "gcc"
    (directory / "src").mkdir()
    (directory / "src/main.rs").write_text(PROBE["SOURCE"])

    def run(*args, env=None):
        result = subprocess.run(args, cwd=directory, capture_output=True, env=env, timeout=180)
        if result.returncode:
            sys.stderr.buffer.write(result.stderr)
            result.check_returncode()
        return result

    def build(*flags):
        result = run(compiler, *link_flags, "--target", target, "--edition=2024",
                     "-Zcodegen-backend=" + str(plugin),
                     "-Clinker=" + gcc, "-Clink-arg=-fuse-ld=bfd", "-Copt-level=2", "--crate-name=ohm_probe",
                     "src/main.rs", "-o", "program", *flags, env=dict(os.environ, RUSTLE_PGO_REPORT="1"))
        if musl and b"INTERP" in run("readelf", "-lW", "program").stdout:
            raise RuntimeError(f"Expected a static executable for {target}")
        return result

    def execute(*args, **env):
        if run(*runner, "./program", *args, env=dict(os.environ, **env)).stdout != b"verified\n":
            raise RuntimeError("unexpected instrumented program output")

    def collector(source, *args):
        run(gcc, "-fPIC", "-O2", "-c", TOOLS / source, *args, "-o", "collector.o")
        return ["-Zpre-link-arg=collector.o"]

    build("-Cinstrument-coverage", "-Zno-profiler-runtime", "-Zcoverage-options=branch",
          *collector("native-coverage.c"))
    execute(RUSTLE_COVERAGE_DIR=str(directory))
    report = directory / "coverage.info"
    lcov = runpy.run_path(str(TOOLS / "coverage.py"))["lcov"]
    report.write_text("\n".join(lcov(directory, directory)))
    PROBE["check_coverage"](report)
    print(f"{target} source, function and branch coverage passed", flush=True)

    trace = directory / "events"
    trace.touch(mode=0o600)
    build("--cfg=rustle_native_trace", *collector("xray.c"))
    execute(RUSTLE_TRACE_FILE=str(trace))
    with trace.open("rb") as stream:
        events = runpy.run_path(str(TOOLS / "xray.py"))["events"](stream)
        calls = [row["cat"] for row in events if row["name"] == "choose"]
    if calls != ["entry", "return"] * 500:
        raise RuntimeError("incorrect native function events")
    print(f"{target} native tracing passed 500 call pairs", flush=True)

    def verify_layout(result, name):
        PROBE["check_use"](result.stderr)
        execute()
        execute("negative")
        asm = run(prefix + "objdump", "--disassemble=choose", "program").stdout
        if rv:
            # GCC binutils aliases blez/bgtz describe the cold edge.
            branch = rb"\bblez\b" if name == "positive" else rb"\bbgtz\b"
            if re.search(rb"\b(?:amoadd|lr|sc)\.[wd]\b", asm) or not re.search(branch, asm):
                raise RuntimeError(f"unexpected RV64 {name} native profile layout")
        else:
            PROBE["check_layout"](asm, name, True)

    build("-Cprofile-generate", "-Zno-profiler-runtime", *collector("native-coverage.c", "-DRUSTLE_PGO"))
    (directory / "program").rename(directory / "train")
    for name, args in (("positive", []), ("negative", ["negative"])):
        folder = directory / name
        folder.mkdir()
        profile = folder / "profile"
        out = run(*runner, "./train", *args, env=dict(os.environ, RUSTLE_PGO_DIR=str(folder)))
        if out.stdout != b"verified\n":
            raise RuntimeError("unexpected PGO training result")
        runpy.run_path(str(TOOLS / "pgo.py"))["merge"](folder, profile)
        PROBE["check_training"](profile)
        verify_layout(build("-Cprofile-use=" + str(profile), "-Zno-profiler-runtime"), name)
        # Flat sample offsets are relative to the function identifier.
        samples = folder / "samples input.prof"
        yes, no = (2000, 1) if name == "positive" else (1, 2000)
        samples.write_text(f"choose:2001:10\n 2: {yes}\n 4.0: {no}\n")
        verify_layout(build("-Cprofile-sample-use=" + str(samples)), name)
    print(f"{target} instrumented and sampled PGO passed both training directions and branch layouts")


def cli(arch):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--musl", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        check(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True),
              Path(tmp).resolve(), arch=arch, musl=args.musl)


if __name__ == "__main__":
    cli("aarch64")

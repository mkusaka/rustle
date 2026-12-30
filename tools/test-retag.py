"""Link instrumented MIR to a separately compiled, uninstrumented observer."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler = Path(sys.argv[1]).resolve(strict=True)
backend = "llvm" if sys.argv[2] == "--llvm-control" else Path(sys.argv[2]).resolve(strict=True)
source = Path(__file__).resolve().with_suffix(".rs")
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
flags = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cpanic=abort",
         "-Ccodegen-units=1"]
runner, linker, nm = [], "gcc", "gcc-nm"
if len(sys.argv) == 4 and sys.argv[3] in (
        "aarch64-unknown-linux-gnu", "riscv64gc-unknown-linux-gnu",
        "aarch64-unknown-linux-musl", "riscv64gc-unknown-linux-musl"):
    musl = sys.argv[3].endswith("-musl")
    gnu_target = sys.argv[3].removesuffix("musl") + "gnu" if musl else sys.argv[3]
    arch = "riscv64" if sys.argv[3].startswith("riscv64") else "aarch64"
    report = subprocess.check_output([compiler, "-vV"], env=env, text=True, timeout=120)
    if f"host: {sys.argv[3]}" not in report and f"host: {gnu_target}" not in report:
        guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}"]
        if not musl:
            runner += ["-L", guest_lib]
        linker, nm = f"{arch}-linux-gnu-gcc", f"{arch}-linux-gnu-nm"
    flags.extend(["--target=" + sys.argv[3], "-Zunstable-options", "-Clinker=" + linker])
    if musl:
        flags.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
elif len(sys.argv) != 3:
    raise SystemExit("Expected compiler and backend, optionally followed by an AArch64 or RV64 GNU or musl target")


def expected(level, precise):
    # Pinned stock rustc traces. Register vs memory placement depends on
    # backend storage choices. Both hooks must run and agree on the payload.
    return [
        "8:11", "8:10",
        "16:1:im4-4" if precise else "16:1",
        "8:11", "8:8", "8:9", "8:8", "8:8",
        "24:9", *(["8:8"] * 6),
        *(["8:9"] * (3 if level == 0 else 0)),  # black_box argument before MIR inlining
        "8:9", "8:8",
        "16:1:im8-4:pin8-4" if precise else "16:1:pin0-16",
        "0:9", "8:15", "8:14", "8:11", "8:9", "8:8",
        "8:9", "8:8", "8:8",  # argument, launder, strip
    ]


def check_invariant_signatures(tmp):
    cases = (
        ("", "", "*const u8"),
        ("x: *const u8, y: *const u8", "x, y", "*const u8"),
        ("x: usize", "x", "*const u8"),
        ("x: *const [u8]", "x", "*const u8"),
        ("x: *const u8", "x", "usize"),
        ("x: *const u8", "x", "*const [u8]"),
        ("x: *const u8", "x", "()"),
        ("x: *const u8", "x", "!"),
    )
    for op in ("launder", "strip"):
        name = f"llvm.{op}.invariant.group.p0"
        for index, (params, args, ret) in enumerate(cases):
            fixture = f"""
#![feature(link_llvm_intrinsics)]
#![allow(internal_features, improper_ctypes)]
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"]
    fn transform({params}) -> {ret};
}}
#[unsafe(no_mangle)]
pub fn invoke({params}) -> {ret} {{ unsafe {{ transform({args}) }} }}
"""
            obj = Path(tmp) / f"{op}_{index}.o"
            mode = ["-Zcodegen-emit-retag"] if op == "strip" else []
            result = subprocess.run(
                [*flags, *mode, "--crate-name=invalid_invariant", "--crate-type=lib",
                 "-Zmir-opt-level=0", "--emit=obj", "-o", obj, "-"],
                cwd=tmp, env=env, input=fixture, text=True, capture_output=True, timeout=60)
            if (result.returncode != 1 or obj.exists()
                    or f"{name} requires one thin pointer" not in result.stderr
                    or "internal compiler error" in result.stderr or "panicked at" in result.stderr):
                raise SystemExit(f"Expected clean rejection of {op} signature {index}")


with tempfile.TemporaryDirectory() as tmp:
    if backend != "llvm":
        check_invariant_signatures(tmp)
    build = [*flags, source, "--crate-name=retag_fixture", "--crate-type=lib", "--emit=obj",
             "-o", "probe.o"]
    subprocess.run(build, cwd=tmp, env=env, check=True)
    symbols = subprocess.check_output([nm, "-u", "probe.o"], cwd=tmp, text=True)
    if "__rust_retag_" in symbols:
        raise SystemExit("Unexpected retag call without instrumentation")
    for level in (0, 3):
        for precise in (True, False):
            mode = "-Zcodegen-emit-retag" + ("" if precise else "=no-precise-im,no-precise-pin")
            subprocess.run([*build, mode, f"-Copt-level={level}"], cwd=tmp, env=env, check=True)
            subprocess.run([*flags, source, "--cfg", "observer", "--crate-name=retag_observer",
                            "-Clinker=" + linker, "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                            "-Clink-arg=probe.o", "-o", "probe"], cwd=tmp, env=env, check=True)
            trace = subprocess.check_output([*runner, "./probe"], cwd=tmp, text=True).splitlines()
            if trace != expected(level, precise):
                raise SystemExit(f"Unexpected retag trace at opt-level={level}, {mode}: {trace}")

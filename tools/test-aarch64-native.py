"""Run Linux ARM64 plugin checks natively, or as a cross test under QEMU."""
from collections import Counter
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile


def main(compiler, plugin):
    tools = Path(__file__).resolve().parent
    audit = runpy.run_path(str(tools / "audit-native.py"))
    arm = audit["ARM64"]
    report = subprocess.check_output([compiler, "-Zcodegen-backend=" + str(plugin), "-vV"],
                                     text=True, timeout=60)
    host, = [line.split()[1] for line in report.splitlines() if line.startswith("host: ")]
    if host not in audit["HOST_TARGETS"] or "(rustle-gnu-as-v1)" not in report:
        raise SystemExit("Expected a Linux GNU host and the staged Cranelift backend")
    if audit["llvm_alias"]("readelf"):
        raise SystemExit("Plugin inspection requires GNU readelf")

    def inspect(path, target):
        issues = Counter()
        audit["_inspect"](path, issues, target=target)
        if issues:
            raise SystemExit(f"Unexpected {target} artifacts: {sorted(issues)}")

    inspect(plugin, host)
    runner, linker = [], "gcc"
    if host != arm:
        guest_lib = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
        runner = ["qemu-aarch64", "-L", guest_lib]
        linker = "aarch64-linux-gnu-gcc"

    cmd = [compiler, "--target=" + arm, "-Zcodegen-backend=" + str(plugin)]
    tls = runpy.run_path(str(tools / "test-cpu-cfg.py"))
    models = subprocess.check_output([*cmd, "-Zunstable-options", "--print=tls-models"],
                                     text=True, timeout=60)
    if [line.strip() for line in models.splitlines() if line.startswith("    ")] != [*tls["ARM_TLS_MODELS"], "emulated"]:
        raise SystemExit("Unexpected AArch64 --print=tls-models output")
    tls["check_tls_exec"](cmd, os.environ, arm=True, runner=runner, linker=linker)
    for script in ("test-emutls.py", "test-available.py"):
        subprocess.run([sys.executable, tools / script, compiler, plugin, arm], check=True)
    with tempfile.TemporaryDirectory() as cwd:
        bad = subprocess.run([*cmd, "-Ztls-model=local-exec", "--crate-type=cdylib",
                              "--emit=metadata=bad.rmeta", "-"], cwd=cwd, input="pub fn f() {}",
                             text=True, capture_output=True, timeout=60)
        if bad.returncode != 1 or "local-exec TLS cannot" not in bad.stderr or (Path(cwd) / "bad.rmeta").exists():
            raise SystemExit("Expected local-exec TLS to reject shared libraries before metadata")

    def compile(source, level, *flags):
        subprocess.run([compiler, "--edition=2024", "--target=" + arm,
                        "-Zcodegen-backend=" + str(plugin), "-Copt-level=" + level,
                        "-Clinker=" + linker, "-Clink-arg=-fuse-ld=bfd",
                        *flags, tools / source], cwd=directory, check=True, timeout=180)

    with tempfile.TemporaryDirectory() as directory:
        binary = Path(directory) / "probe"
        patches = runpy.run_path(str(tools / "stage-build-std.py"))
        root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
        outline = Path(directory) / "outline.rs"
        shutil.copyfile(root / "lib/rustlib/src/rust/library" / patches["OUTLINE"], outline)
        patches["patch_outline"](outline)
        stress = Path(directory) / "contention.rs"
        shutil.copyfile(tools / "test-atomic-contention.rs", stress)
        for level in ("0", "3"):
            compile(stress, level, "--cfg", "outline_probe", "-o", binary)
            inspect(binary, arm)
            subprocess.run([*runner, binary], check=True, timeout=60, cwd=directory)
            if runner:
                compile(stress, level, "-Ctarget-feature=+lse", "-o", binary)
                inspect(binary, arm)
                subprocess.run([*runner, "-cpu", "max", binary], check=True, timeout=60, cwd=directory)
            for panic in ("abort", "unwind"):
                compile("test-cross-personality.rs", level, "--crate-type=lib", "--emit=obj",
                        "-Cpanic=" + panic, "-o", "check.o")
                inspect(Path(directory) / "check.o", arm)
                compile("test-unreachable-input.rs", level, "--crate-type=lib", "--emit=obj",
                        "-Cpanic=" + panic, "-o", "divergent.o")
                inspect(Path(directory) / "divergent.o", arm)
            for source in ("test-aarch64-dit.rs", "test-host-asm.rs", "test-asm-unwind.rs", "test-va-list.rs", "test-const-pool.rs",
                           "test-const-index.rs", "test-pair-transmute.rs", "waker-clones.rs",
                           "test-atomic-contention.rs", "test-forward-fill.rs"):
                if source == "test-forward-fill.rs" and level != "3":
                    continue
                compile(source, level, "-Cpanic=unwind", "-o", binary)
                inspect(binary, arm)
                subprocess.run([*runner, binary], check=True, timeout=60, cwd=directory)
        print(f"Linux ARM64 verified 8 objects, {23 if runner else 21} Rust runs and native and emulated TLS interop " +
              ("under QEMU" if runner else "on the native host"))


if __name__ == "__main__":
    main(*(Path(p).resolve(strict=True) for p in sys.argv[1:]))

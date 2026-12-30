"""Run a Rust caller and an rlib with the two RV64 LP64D compilers."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile


def compare(description, name, library, caller, label, *, rustle_caller_only=False, unreliable_f16b=False):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=("riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl"),
                        default="riscv64gc-unknown-linux-gnu")
    args = parser.parse_args()
    compiler = args.compiler.resolve(strict=True)
    target = args.target
    musl = target.endswith("-musl")
    report = subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    native = f"host: {target}" in report or (musl and "host: riscv64gc-unknown-linux-gnu" in report)
    runner = [] if native else ["qemu-riscv64"]
    if not native and not musl:
        prefix = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
        runner += ["-L", prefix]
    gcc = "gcc" if native else "riscv64-linux-gnu-gcc"
    flags = [compiler, "--target", target, "--edition=2024", f"-Clinker={gcc}",
             "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1"]
    if musl:
        flags.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
    backends = {"stock": "llvm", "rustle": args.plugin.resolve(strict=True)}
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=240, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, f"{name}.rs").write_text(library)
        Path(tmp, "main.rs").write_text(caller)
        if unreliable_f16b:
            for backend in backends.values():
                cfg = subprocess.check_output([*flags, f"-Zcodegen-backend={backend}", "--print=cfg"],
                                              text=True, **opts)
                if "target_has_reliable_f16b" in cfg.splitlines():
                    raise AssertionError("unexpected RV64 reliable f16b cfg")
        for level in (0, 3):
            for provider, producer in backends.items():
                rlib = f"lib{name}_{provider}.rlib"
                subprocess.run([*flags, f"-Zcodegen-backend={producer}", f"-Copt-level={level}",
                                "--crate-type=rlib", f"{name}.rs", "-o", rlib], check=True, **opts)
                for client, backend in backends.items():
                    if rustle_caller_only and client == "stock":
                        continue
                    subprocess.run([*flags, f"-Zcodegen-backend={backend}", f"-Copt-level={level}",
                                    "--extern", f"{name}={rlib}", "main.rs", "-o", "probe"], check=True, **opts)
                    if musl and b"INTERP" in subprocess.check_output(["readelf", "-lW", "probe"], **opts):
                        raise SystemExit("expected a statically linked musl executable")
                    subprocess.run([*runner, "./probe"], check=True, **opts)
                    print(f"{target} {label} O{level}: {client} caller, {provider} library passed", flush=True)

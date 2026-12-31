"""Probe Cargo's platform discovery through a Rustle compiler wrapper."""
import os
from pathlib import Path
import subprocess
import sys


def main(compiler, plugin, wrapper):
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", RUSTLE_WRAPPING="1",
               RUSTLE_ENGINE="cranelift", RUSTLE_CLIF_ONLY="1",
               RUSTLE_CLIF_BACKEND=str(plugin))
    targets = subprocess.check_output(
        [compiler, f"-Zcodegen-backend={plugin}", "--print=target-list"],
        env=env, text=True, timeout=60).splitlines()
    if not targets or len(targets) != len(set(targets)):
        raise RuntimeError("empty target list or duplicate platform")
    for target in targets:
        cmd = [wrapper, compiler, "-", "--crate-name", "___", "--print=file-names",
               "--target", target, "--crate-type", "bin", "--crate-type", "rlib",
               "--crate-type", "dylib", "--crate-type", "cdylib", "--crate-type", "staticlib",
               "--crate-type", "proc-macro", "--print=sysroot", "--print=split-debuginfo",
               "--print=crate-name", "--print=cfg", "-Wwarnings"]
        result = subprocess.run(cmd, input="", capture_output=True, text=True, env=env, timeout=60)
        keys = {line.partition("=")[0] for line in result.stdout.splitlines()}
        if result.returncode or not {"___", "target_arch", "target_pointer_width", "target_os"} <= keys:
            raise RuntimeError(f"{target} platform discovery failed: {result.stderr}")
    print(f"Cargo platform discovery passed through {wrapper.name} for {len(targets)} targets")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

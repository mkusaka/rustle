"""Probe Cargo's platform discovery through a Rustle compiler wrapper."""
import argparse
from difflib import unified_diff
import os
from pathlib import Path
import subprocess


def compare(reference, target, args, result, sysroot):
    # Compare both target defaults and the flags the wrapper passes to
    # actual compilations. Do not discard duplicate file names or reorder cfg.
    def query(*extra):
        return subprocess.check_output([reference, *args, "--sysroot", sysroot, *extra],
                                       input="", stderr=subprocess.PIPE, timeout=60)

    defaults = query()
    effective = defaults
    if target == "riscv64gc-unknown-linux-musl":
        effective = query("-Ctarget-feature=+crt-static", "-Clink-self-contained=yes")
    if defaults != effective:
        print(f"{target} reference defaults differ from the static CRT configuration")
    if effective != result:
        print(f"{target} platform mismatch")
        print("".join(unified_diff(effective.decode().splitlines(True),
                                   result.decode().splitlines(True), "reference", "Rustle")))
    return defaults == result, effective == result


def main(compiler, plugin, wrapper, reference=None):
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", RUSTLE_WRAPPING="1",
               RUSTLE_ENGINE="cranelift", RUSTLE_CLIF_ONLY="1",
               RUSTLE_CLIF_BACKEND=str(plugin))
    targets = subprocess.check_output(
        [compiler, f"-Zcodegen-backend={plugin}", "--print=target-list"],
        env=env, text=True, timeout=60).splitlines()
    if not targets or len(targets) != len(set(targets)):
        raise RuntimeError("empty target list or duplicate platform")
    if reference:
        sysroot = env.get("RUSTLE_SYSROOT") or subprocess.check_output(
            [compiler, f"-Zcodegen-backend={plugin}", "--print=sysroot"], env=env,
            text=True, timeout=60).strip()
    raw_matches = matches = 0
    for target in targets:
        cmd = [wrapper, compiler, "-", "--crate-name", "___", "--print=file-names",
               "--target", target, "--crate-type", "bin", "--crate-type", "rlib",
               "--crate-type", "dylib", "--crate-type", "cdylib", "--crate-type", "staticlib",
               "--crate-type", "proc-macro", "--print=sysroot", "--print=split-debuginfo",
               "--print=crate-name", "--print=cfg", "-Wwarnings"]
        result = subprocess.run(cmd, input=b"", capture_output=True, env=env, timeout=60)
        keys = {line.partition("=")[0] for line in result.stdout.decode().splitlines()}
        if result.returncode or not {"___", "target_arch", "target_pointer_width", "target_os"} <= keys:
            raise RuntimeError(f"{target} platform discovery failed: {result.stderr}")
        if reference:
            raw, effective = compare(reference, target, cmd[2:], result.stdout, sysroot)
            raw_matches += raw
            matches += effective
    if reference:
        print(f"Matching stdout for {raw_matches}/{len(targets)} default and "
              f"{matches}/{len(targets)} effective configurations")
        if matches != len(targets):
            raise SystemExit(1)
    print(f"Cargo platform discovery passed through {wrapper.name} for {len(targets)} targets")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("compiler", "plugin", "wrapper", "--reference"):
        parser.add_argument(arg, type=lambda path: Path(path).resolve(strict=True))
    main(**vars(parser.parse_args()))

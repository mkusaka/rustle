"""Probe Cargo's platform discovery through one or more Rustle compiler wrappers."""
import argparse
from difflib import unified_diff
import os
from pathlib import Path
import subprocess


def baseline(reference, target, args, sysroot):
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
    return defaults, effective


def compare(wrapper, target, result, defaults, effective):
    if effective != result:
        print(f"{wrapper.name}: {target} platform mismatch")
        print("".join(unified_diff(effective.decode().splitlines(True),
                                   result.decode().splitlines(True), "reference", "Rustle")))
    return defaults == result, effective == result


def main(compiler, plugin, wrapper, reference=None, also_wrapper=()):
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
    dynamic = {"aarch64-unknown-linux-musl": "aarch64", "riscv64gc-unknown-linux-musl": "riscv64"}
    wrappers = [wrapper, *also_wrapper]
    raw_matches = [0] * len(wrappers)
    matches = [0] * len(wrappers)
    for target in targets:
        args = ["-", "--crate-name", "___", "--print=file-names",
               "--target", target, "--crate-type", "bin", "--crate-type", "rlib",
               "--crate-type", "dylib", "--crate-type", "cdylib", "--crate-type", "staticlib",
               "--crate-type", "proc-macro", "--print=sysroot", "--print=split-debuginfo",
               "--print=crate-name", "--print=cfg", "-Wwarnings"]
        if reference:
            expected = baseline(reference, target, args, sysroot)
            if target in dynamic:
                flags = [f"-Clinker={dynamic[target]}-linux-musl-gcc",
                         "-Clink-self-contained=no", "-Ctarget-feature=-crt-static"]
                # RV64 defaults to dynamic, ARM64 defaults to static.
                dynamic_expected = subprocess.check_output(
                    [reference, *args, "--sysroot", sysroot, *flags],
                    input=b"", stderr=subprocess.PIPE, timeout=60)
                if dynamic[target] == "riscv64" and dynamic_expected != expected[0]:
                    raise RuntimeError("RV64 musl reference default CRT changed")
        for index, driver in enumerate(wrappers):
            result = subprocess.run([driver, compiler, *args], input=b"", capture_output=True,
                                    env=env, timeout=60)
            keys = {line.partition("=")[0] for line in result.stdout.decode().splitlines()}
            if result.returncode or not {"___", "target_arch", "target_pointer_width", "target_os"} <= keys:
                raise RuntimeError(f"{driver.name}: {target} platform discovery failed: {result.stderr}")
            if reference:
                raw, effective = compare(driver, target, result.stdout, *expected)
                raw_matches[index] += raw
                matches[index] += effective
                if target in dynamic:
                    output = subprocess.check_output(
                        [driver, compiler, *args, *flags],
                        input=b"", stderr=subprocess.PIPE, env=env, timeout=60)
                    if output != dynamic_expected:
                        raise RuntimeError(f"{driver.name}: {target} dynamic CRT discovery mismatch")
    for index, driver in enumerate(wrappers):
        if reference:
            prefix = f"{driver.name}: " if len(wrappers) > 1 else ""
            print(f"{prefix}Matching stdout for {raw_matches[index]}/{len(targets)} default "
                  f"and {matches[index]}/{len(targets)} effective configurations")
            if matches[index] != len(targets):
                continue
        print(f"Cargo platform discovery passed through {driver.name} for {len(targets)} targets")
    if reference and any(total != len(targets) for total in matches):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("compiler", "plugin", "wrapper", "--reference"):
        parser.add_argument(arg, type=lambda path: Path(path).resolve(strict=True))
    parser.add_argument("--also-wrapper", action="append", default=[],
                        type=lambda path: Path(path).resolve(strict=True),
                        help="Check another driver against the same reference output per target")
    main(**vars(parser.parse_args()))

"""Compare advertised Rust cfg features with pinned rustc and actual toggles."""
import os
from pathlib import Path
import re
import subprocess
import sys

ARM_SETTINGS = {"dotprod", "fp16", "i8mm", "lse"}
ARM_INTRINSICS = {"aes", "bf16", "crc", "faminmax", "fcma", "fhm", "fp8",
                  "frintts", "jsconv", "lut", "mte", "neon", "rand", "rdm", "sha2", "sha3"}
RV_SETTINGS = {"c", "zba", "zbb", "zbc", "zbkb", "zbs", "zca", "zcb",
               "zfa", "zfh", "zfhmin", "zicond"}


def main(compiler, backend, rv64=False):
    target = "riscv64gc-unknown-linux-gnu" if rv64 else "aarch64-unknown-linux-gnu"
    flags = [compiler, "--target=" + target, "-Zunstable-options", "-Awarnings"]
    settings = RV_SETTINGS if rv64 else ARM_SETTINGS
    enabled = settings if rv64 else settings | ARM_INTRINSICS | {"outline-atomics"}

    def query(plugin, what, *options):
        return subprocess.check_output(
            [*flags, f"-Zcodegen-backend={plugin}", "--print=" + what, *options],
            env=dict(os.environ, LC_ALL="C", RUSTC_BOOTSTRAP="1"), text=True, timeout=60)

    def names(plugin):
        rust = query(plugin, "target-features").split("\n\n", 1)[0]
        rows = re.findall(r"^    (\S+)\s+- (.+)$", rust, re.M)
        if not rows or len(rows) != len(dict(rows)):
            raise AssertionError(f"Missing or duplicate names on {target}")
        return dict(rows)

    stock = names("llvm")
    actual = names(backend)
    expected = set(stock) if rv64 else enabled | {"crt-static"}
    if not expected <= stock.keys() or actual.keys() != expected:
        raise AssertionError(f"{target} feature differences: {sorted(expected ^ actual.keys())}")
    mapped = {name for name, detail in actual.items() if detail == "Rust cfg and Cranelift ISA setting."}
    if settings != mapped or "statically" not in actual["crt-static"]:
        raise AssertionError(f"{target} unexpected ISA settings: {sorted(mapped)}")
    switches = "-Ctarget-feature=" + ",".join("+" + name for name in sorted(enabled))
    for plugin in ("llvm", backend):
        cfg = set(re.findall(r'^target_feature="([^"]+)"$', query(plugin, "cfg", switches), re.M))
        if not enabled <= cfg:
            raise AssertionError(f"{target} missing enabled cfg: {sorted(enabled - cfg)}")
    if not rv64:
        fp8 = {"fp8", "bf16", "faminmax", "lut"}
        for plugin in ("llvm", backend):
            cfg = set(re.findall(r'^target_feature="([^"]+)"$', query(plugin, "cfg", "-Ctarget-feature=+fp8"), re.M))
            if not fp8 <= cfg:
                raise AssertionError(f"{target} missing FP8 implication: {sorted(fp8 - cfg)}")
        floating = {"fcma", "fhm", "frintts", "jsconv"} | fp8
        disable = "-Ctarget-feature=" + ",".join("-" + name for name in sorted(floating))
        for plugin in ("llvm", backend):
            cfg = set(re.findall(r'^target_feature="([^"]+)"$', query(plugin, "cfg", switches, disable), re.M))
            if cfg & floating:
                raise AssertionError(f"{target} disabled cfg still present: {sorted(cfg & floating)}")
    print(f"{target}: {len(actual)} Rust features, {len(settings)} ISA settings, cfg checked")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

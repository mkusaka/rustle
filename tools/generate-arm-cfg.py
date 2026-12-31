"""Record default platform feature sets from the pinned reference compiler."""
from pathlib import Path
import subprocess

compiler = ["rustc", "+nightly-2026-11-13"]


def query(*flags):
    return subprocess.check_output(compiler + list(flags), text=True).splitlines()


def generate(arch, prefixes):
    groups = {}
    for target in query("--print=target-list"):
        if not target.startswith(prefixes):
            continue
        cfg = query("--print=cfg", "--target", target)
        if arch != "platform" and f'target_arch="{arch}"' not in cfg:
            continue
        features = tuple(sorted(line.split('"')[1] for line in cfg if line.startswith("target_feature=")))
        groups.setdefault(features, []).append(target)
    Path(__file__).with_name(f"{arch}-cfg.txt").write_text("".join(
        (" ".join(targets) + ": " + " ".join(features)).rstrip() + "\n"
        for features, targets in sorted(groups.items())))


# Built-in platforms queried by Cargo without a matching Cranelift ISA.
PLATFORMS = ("amdgcn-", "arm64ec-", "avr-", "bpf", "csky-", "hexagon-", "loongarch",
             "m68k-", "mips", "msp430-", "nvptx64-", "powerpc", "riscv32", "sparc",
             "wasm", "xtensa-")


if __name__ == "__main__":
    generate("arm", ("arm", "thumb"))
    generate("x86", ("i386-", "i586-", "i686-"))
    generate("platform", PLATFORMS)

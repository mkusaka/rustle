"""Compare cross-target information without compiling guest code."""
from pathlib import Path
import subprocess
import sys


def query(compiler, engine, target, flags):
    result = subprocess.run([compiler, "-Zcodegen-backend=" + engine, "--target", target,
                             "--print=cfg", *flags], text=True, capture_output=True, timeout=60)
    if result.returncode:
        required = "x87" if target.startswith("i") else "fpregs"
        if flags != ["-Ctarget-feature=-" + required] or required not in result.stderr:
            raise RuntimeError(f"{target} {flags}: {result.stderr}")
        return None
    cfg = {line for line in result.stdout.splitlines()
           if line.startswith(("target_arch=", "target_abi=", "target_feature=", "target_has_reliable_"))}
    return cfg, "must be enabled to ensure that the ABI" in result.stderr


def compare(compiler, plugin, arch, expected_count):
    rows = Path(__file__).with_name(f"{arch}-cfg.txt").read_text().splitlines()
    targets = [target for row in rows for target in row.split(":")[0].split()]
    if len(set(targets)) != expected_count or len(targets) != len(set(targets)):
        raise AssertionError(f"unexpected {arch} platform list for the pinned compiler")
    count = 0
    for target in targets:
        cases = [[]]
        if target.startswith("thumbv7em-"):
            cases.extend([["-Ctarget-feature=-fpregs"], ["-Ctarget-feature=+fp64"]])
        if target == "i686-unknown-linux-gnu":
            cases.extend([["-Ctarget-feature=-x87"], ["-Ctarget-feature=+sse3"]])
        for flags in cases:
            expected = query(compiler, "llvm", target, flags)
            actual = query(compiler, plugin, target, flags)
            if actual != expected:
                raise AssertionError((target, flags, expected, actual))
            count += 1
    print(f"{count} {arch} feature and ABI queries matched across {len(targets)} targets")


def compare_aarch64_defaults(compiler, plugin):
    platforms = subprocess.check_output([compiler, "--print=target-list"], text=True).splitlines()
    targets = [t for t in platforms if t.startswith(("aarch64-apple-", "arm64e-apple-",
                                                      "arm64_32-apple-", "aarch64v8r-"))]
    targets.extend(["aarch64-unknown-hyperlight", "aarch64-unknown-linux-pauthtest"])
    for target in targets:
        def features(engine):
            cfg, warning = query(compiler, engine, target, [])
            return {x for x in cfg if x.startswith("target_feature=")}, warning
        expected, actual = features("llvm"), features(plugin)
        if expected != actual:
            raise AssertionError((target, expected, actual))
    print(f"AArch64 default CPU features matched across {len(targets)} platforms")


if __name__ == "__main__":
    compiler, plugin = (str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:])
    compare(compiler, plugin, "arm", 75)
    compare(compiler, plugin, "x86", 26)
    compare(compiler, plugin, "platform", 107)
    compare_aarch64_defaults(compiler, plugin)

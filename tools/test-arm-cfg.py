"""Compare 32-bit ARM target information without compiling guest code."""
from pathlib import Path
import subprocess
import sys


def query(compiler, engine, target, flags):
    result = subprocess.run([compiler, "-Zcodegen-backend=" + engine, "--target", target,
                             "--print=cfg", *flags], text=True, capture_output=True, timeout=60)
    if result.returncode:
        if flags != ["-Ctarget-feature=-fpregs"] or "fpregs" not in result.stderr:
            raise RuntimeError(f"{target} {flags}: {result.stderr}")
        return None
    return {line for line in result.stdout.splitlines()
            if line.startswith(("target_arch=", "target_abi=", "target_feature="))}


def main(compiler, plugin):
    rows = Path(__file__).with_name("arm-cfg.txt").read_text().splitlines()
    targets = [target for row in rows for target in row.split(": ")[0].split()]
    if len(set(targets)) != 75 or len(targets) != len(set(targets)):
        raise AssertionError("unexpected ARM platform list for the pinned compiler")
    count = 0
    for target in targets:
        cases = [[]]
        if target.startswith("thumbv7em-"):
            cases.extend([["-Ctarget-feature=-fpregs"], ["-Ctarget-feature=+fp64"]])
        for flags in cases:
            expected = query(compiler, "llvm", target, flags)
            actual = query(compiler, plugin, target, flags)
            if actual != expected:
                raise AssertionError((target, flags, expected, actual))
            count += 1
    print(f"{count} ARM feature and ABI queries matched across {len(targets)} targets")


if __name__ == "__main__":
    main(*(str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:]))

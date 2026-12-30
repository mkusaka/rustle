"""Check target artifacts without accepting cross objects in the host audit."""
from collections import Counter
import os
from pathlib import Path
import runpy
import sys


def check(roots, target):
    inspect = runpy.run_path(str(Path(__file__).with_name("audit-native.py")))["_inspect"]
    problems = Counter()
    # Target debug directories also contain incremental objects, link inputs
    # and arbitrary build-script outputs. Inspect by magic even when a file
    # does not have a conventional object or bitcode suffix.
    artifacts = [p for root in roots for p in root.rglob("*") if p.is_file()]
    archives = [p for p in artifacts if p.suffix == ".rlib"]
    programs = [p for p in artifacts if p.name.startswith("cross_src")
                and not p.suffix and os.access(p, os.X_OK)]
    names = {p.stem.split("-", 1)[0] for p in archives}
    missing = {"libcore", "liballoc", "libstd", "libtest", "libcompiler_builtins"} - names
    if missing:
        raise SystemExit("Missing cross libraries: " + ", ".join(sorted(missing)))
    if not any(p.name == "cross_src" for p in programs) or not any(
            p.name.startswith("cross_src-") for p in programs):
        raise SystemExit("Expected a target executable and a test harness")
    for path in artifacts:
        inspect(path, problems, target=target)
    if problems:
        raise SystemExit("Cross artifact audit failed: " + ", ".join(sorted(problems)))
    print(f"{target}: checked {len(archives)} archives and {len(programs)} executables")


if __name__ == "__main__":
    check(list(map(Path, sys.argv[1:-1])), sys.argv[-1])

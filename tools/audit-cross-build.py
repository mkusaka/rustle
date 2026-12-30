"""Check target artifacts without accepting cross objects in the host audit."""
from collections import Counter
import os
from pathlib import Path
import runpy
import sys


def check(roots, target):
    inspect = runpy.run_path(str(Path(__file__).with_name("audit-native.py")))["_inspect"]
    problems = Counter()
    archives = [p for root in roots for p in root.rglob("*.rlib")]
    programs = [p for root in roots for p in root.rglob("cross_src*") if p.is_file() and os.access(p, os.X_OK)]
    names = {p.stem.split("-", 1)[0] for p in archives}
    missing = {"libcore", "liballoc", "libstd", "libtest", "libcompiler_builtins"} - names
    if missing:
        raise SystemExit("Missing cross libraries: " + ", ".join(sorted(missing)))
    if not any(p.name == "cross_src" for p in programs) or not any(
            p.name.startswith("cross_src-") for p in programs):
        raise SystemExit("Expected a target executable and a test harness")
    for path in archives + programs:
        inspect(path, problems, target=target)
    if problems:
        raise SystemExit("Cross artifact audit failed: " + ", ".join(sorted(problems)))
    print(f"{target}: checked {len(archives)} archives and {len(programs)} executables")


if __name__ == "__main__":
    check(list(map(Path, sys.argv[1:-1])), sys.argv[-1])

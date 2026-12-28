"""Refresh x86-64 cfg data from the pinned reference, outside the staged build."""
import argparse
import collections
import re
import subprocess
from pathlib import Path


def generate():
    rustc = ["rustc", "+nightly-2026-11-13", "--target", "x86_64-unknown-linux-gnu"]
    cpus = subprocess.check_output([*rustc, "--print", "target-cpus"], text=True)
    groups = collections.defaultdict(list)
    for line in cpus.splitlines()[1:]:
        if not line.strip():
            continue
        cpu = line.split()[0]
        if cpu == "native":
            continue
        cfg = subprocess.check_output([*rustc, "--print", "cfg", "-Ctarget-cpu=" + cpu],
                                      text=True, stderr=subprocess.PIPE)
        flags = sorted(re.findall(r'^target_feature="([^"]+)"$', cfg, re.M))
        # Pre-x86-64 CPUs are not valid targets for the staged host.
        if {"sse", "sse2", "x87", "fxsr"} <= set(flags):
            groups[" ".join(flags)].append(cpu)
    if not any("x86-64-v4" in group for group in groups.values()):
        raise SystemExit("Missing x86-64 CPU information")
    return "".join(f'{" ".join(group)}: {features}\n' for features, group in sorted(groups.items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    path = Path(__file__).with_name("cpu-presets.txt")
    text = generate()
    if parser.parse_args().check:
        if path.read_text() != text:
            raise SystemExit("CPU presets differ from the pinned reference")
    else:
        path.write_text(text)

"""Refresh x86-64 and AArch64 cfg data from the pinned reference, outside the staged build."""
import argparse
import collections
import re
import subprocess
from pathlib import Path


def generate(arm=False):
    rustc = ["rustc", "+nightly-2026-11-13", "--target",
             "aarch64-unknown-linux-gnu" if arm else "x86_64-unknown-linux-gnu"]
    cpus = subprocess.check_output([*rustc, "--print", "target-cpus"], text=True)
    groups = collections.defaultdict(list)
    names = cpus.splitlines()[1:]
    if arm:
        # The reference accepts these common aliases but omits them from the list.
        names.extend(["apple-m1", "apple-m2", "apple-m3"])
    for line in names:
        if not line.strip():
            continue
        cpu = line.split()[0]
        if cpu == "native":
            continue
        cfg = subprocess.check_output([*rustc, "--print", "cfg", "-Ctarget-cpu=" + cpu],
                                      text=True, stderr=subprocess.PIPE)
        flags = sorted(re.findall(r'^target_feature="([^"]+)"$', cfg, re.M))
        # Pre-x86-64 CPUs are not valid targets for the staged host.
        if arm:
            mapped = {"neon", "aes", "sha2", "sha3", "crc", "lse", "fp16", "dotprod", "i8mm"}
            if "neon" in flags:
                groups[" ".join(sorted(mapped.intersection(flags)))].append(cpu)
        elif {"sse", "sse2", "x87", "fxsr"} <= set(flags):
            groups[" ".join(flags)].append(cpu)
    if not any(("apple-m1" if arm else "x86-64-v4") in group for group in groups.values()):
        raise SystemExit("Missing CPU information")
    return "".join(f'{" ".join(group)}: {features}\n' for features, group in sorted(groups.items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    for arm, filename in ((False, "cpu-presets.txt"), (True, "aarch64-presets.txt")):
        path = Path(__file__).with_name(filename)
        text = generate(arm)
        if check:
            if path.read_text() != text:
                raise SystemExit(f"{filename} differs from the pinned reference")
        else:
            path.write_text(text)

"""Refresh x86-64, AArch64 and RV64 cfg data from the pinned reference, outside the staged build."""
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
            mapped = {"neon", "aes", "sha2", "sha3", "crc", "lse", "fp16", "dotprod", "i8mm", "rdm",
                      "fcma", "fhm", "frintts", "jsconv", "faminmax", "bf16", "lut", "fp8", "rand", "mte"}
            if "neon" in flags:
                groups[" ".join(sorted(mapped.intersection(flags)))].append(cpu)
        elif {"sse", "sse2", "x87", "fxsr"} <= set(flags):
            groups[" ".join(flags)].append(cpu)
    if not any(("apple-m1" if arm else "x86-64-v4") in group for group in groups.values()):
        raise SystemExit("Missing CPU information")
    return "".join(f'{" ".join(group)}: {features}\n' for features, group in sorted(groups.items()))


def generate_rv64():
    # The reference lists RV32 CPUs too, even for RV64. Keep only CPUs
    # previously checked by emitting RV64 objects. Keep baseline features
    # from the target specification so that RV64IM does not inherit A/F/D.
    # CPU defaults exclude vector extensions; explicit assembly can opt in.
    names = """
        an-erbium andes-ax25 andes-ax45 andes-ax45mpv andes-nx45 et-soc1 generic generic-rv64
        mips-p8700 rocket-rv64 sifive-p450 sifive-p470 sifive-p550 sifive-p670 sifive-p870-d
        sifive-s21 sifive-s51 sifive-s54 sifive-s76 sifive-u54 sifive-u74 sifive-x180
        sifive-x280 sifive-x390 spacemit-a100 spacemit-x100 spacemit-x60
        syntacore-scr3-rv64 syntacore-scr4-rv64 syntacore-scr5-rv64 syntacore-scr7
        tt-ascalon-x veyron-v1 xiangshan-kunminghu xiangshan-nanhu xt-c910v2 xt-c920v2
    """.split()
    mapped = set("""
        b za128rs za64rs zabha zacas zama16b zawrs zba zbb zbc zbkb zbkc zbkx zbs zcb zcmop zfa zfh
        zfhmin zic64b zicbom zicbop zicboz ziccamoa ziccif zicclsm ziccrse zicntr zicond zihintntl
        zihintpause zihpm zimop zk zkn zknd zkne zknh zkr zks zksed zksh zkt ztso
    """.split())
    rustc = ["rustc", "+nightly-2026-11-13", "--target", "riscv64gc-unknown-linux-gnu"]
    available = subprocess.check_output([*rustc, "--print", "target-cpus"], text=True)
    if set(names) - {line.split()[0] for line in available.splitlines()[1:] if line.strip()}:
        raise SystemExit("Missing RV64 CPU information")
    groups = collections.defaultdict(list)
    for cpu in names:
        cfg = subprocess.check_output([*rustc, "--print", "cfg", "-Ctarget-cpu=" + cpu],
                                      text=True, stderr=subprocess.PIPE)
        flags = set(re.findall(r'^target_feature="([^"]+)"$', cfg, re.M))
        groups[" ".join(sorted(mapped & flags)) or "-"].append(cpu)
    return "".join(f'{" ".join(group)}: {features}\n' for features, group in sorted(groups.items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    for filename, text in (("cpu-presets.txt", generate()),
                           ("aarch64-presets.txt", generate(True)),
                           ("riscv64-presets.txt", generate_rv64())):
        path = Path(__file__).with_name(filename)
        if check:
            if path.read_text() != text:
                raise SystemExit(f"{filename} differs from the pinned reference")
        else:
            path.write_text(text)

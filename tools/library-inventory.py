"""Inventory installed library feature labels and isolated Cargo builtins."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

ATTRIBUTE = re.compile(
    r'^\s*#!?\[\s*((?:rustc_const_)?(?:un)?stable)\s*\(\s*feature\s*=\s*"([a-zA-Z0-9_]+)"',
    re.M)
SOURCE = b"""
#[unsafe(no_mangle)]
pub fn rustle_library_probe(bytes: Vec<u8>) -> String {
    String::from_utf8_lossy(&bytes).into_owned()
}
"""


def labels(library):
    rows = defaultdict(set)
    for name in ("core", "alloc", "std"):
        src = library / name / "src"
        if not (src / "lib.rs").is_file():
            raise ValueError(f"missing rust-src for {name}")
        for path in src.rglob("*.rs"):
            for attr, feature in ATTRIBUTE.findall(path.read_text()):
                rows[feature].add(name + "/" + attr)
    if not rows:
        raise ValueError("empty feature inventory")
    return {name: sorted(kinds) for name, kinds in sorted(rows.items())}


def cargo_commands(cargo):
    with tempfile.TemporaryDirectory() as cwd:
        # Keep user aliases, plugins on PATH and the current workspace out.
        env = dict(PATH=cwd, CARGO_HOME=cwd, HOME=cwd, CARGO_NET_OFFLINE="true",
                   LC_ALL="C", LD_LIBRARY_PATH=os.environ.get("LD_LIBRARY_PATH", str(cargo.parent.parent / "lib")))
        listing = subprocess.check_output([cargo, "--list"], cwd=cwd, env=env,
                                          text=True, timeout=30)
        out = {}
        for name, desc in re.findall(r"^    ([a-z0-9-]+) +(.+)$", listing, re.M):
            if desc.startswith(("alias:", "REMOVED:")):
                continue
            p = subprocess.run([cargo, name, "--help"], cwd=cwd, env=env,
                               capture_output=True, timeout=30)
            out[name] = "help" if not p.returncode and p.stdout.strip() else "no-help"
        if "build" not in out:
            raise ValueError("invalid Cargo listing")
        return out


def gate_probe(compiler, engine, names):
    # Split rejected batches until an individual diagnostic is available.
    # Never count failures as successful gate checks.
    results = {}
    def check(group):
        if not group:
            return
        enabled = list(group)
        if {"gca_adts", "unsized_const_params"}.intersection(group) and "adt_const_params" not in group:
            enabled.append("adt_const_params")
        header = f'#![feature({",".join(enabled)})]\n'.encode()
        with tempfile.TemporaryDirectory() as cwd:
            cmd = [compiler, "-Zcodegen-backend=" + engine, "--edition=2024",
                   "--crate-type=lib", "--emit=obj", "--error-format=json",
                   "-Awarnings", "-o", "probe.o", "-"]
            p = subprocess.run(cmd, input=header+SOURCE, capture_output=True, timeout=60,
                               cwd=cwd, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
            if p.returncode in (0, 101) or p.returncode < 0:
                obj = Path(cwd) / "probe.o"
                if p.returncode or not obj.is_file() or b"rustle_library_probe" not in obj.read_bytes():
                    raise RuntimeError("compiler crash or invalid library probe object")
                results.update(dict.fromkeys(group, "emitted"))
            elif len(group) == 1:
                codes = {d["code"]["code"] for d in map(json.loads, p.stderr.splitlines())
                         if d.get("level") == "error" and d.get("code")}
                if not codes:
                    raise RuntimeError("unclassified gate failure for " + group[0])
                results[group[0]] = ",".join(sorted(codes))
            else:
                mid = len(group) // 2
                check(group[:mid])
                check(group[mid:])
    for start in range(0, len(names), 128):
        check(names[start:start+128])
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="installed toolchain sysroot")
    parser.add_argument("--backend", type=Path)
    parser.add_argument("--control", action="store_true", help="explicitly run the LLVM reference")
    parser.add_argument("--expect", help="digest of the separate control gate results")
    args = parser.parse_args()
    if args.expect is not None and (not args.backend or args.control):
        parser.error("--expect requires only the candidate backend")
    root = args.root.resolve(strict=True)
    entries = labels(root / "lib/rustlib/src/rust/library")
    commands = cargo_commands(root / "bin/cargo")
    output = dict(labels=entries, cargo=commands, counts=dict(labels=len(entries), cargo=len(commands)))
    if args.control:
        output["control"] = gate_probe(root / "bin/rustc", "llvm", list(entries))
    if args.backend:
        plugin = args.backend.resolve(strict=True)
        output["candidate"] = gate_probe(root / "bin/rustc", str(plugin), list(entries))
    output["digests"] = {}
    for mode in ("control", "candidate"):
        if mode in output:
            output["counts"][mode] = Counter(output[mode].values())
            payload = json.dumps(output[mode], sort_keys=True).encode()
            output["digests"][mode] = hashlib.sha256(payload).hexdigest()
    print(json.dumps(output, sort_keys=True))
    if args.expect is not None and args.expect != output["digests"]["candidate"]:
        raise SystemExit("library gate control digest mismatch")
    if args.control and args.backend and output["control"] != output["candidate"]:
        raise SystemExit("gate results differ")


if __name__ == "__main__":
    main()

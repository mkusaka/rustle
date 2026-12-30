"""Inventory two compiler source trees and optionally compare feature gate acceptance.

Gate acceptance is not a test of the gated language semantics. Only run
each probe with its matching compiler. The candidate-only mode does not
invoke the LLVM control.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile


def inventory(root):
    compiler = root / "compiler"
    gates = {}
    for file in ("accepted", "unstable"):
        source = (compiler / "rustc_feature/src" / (file + ".rs")).read_text()
        entries = re.findall(r"^\s*\((accepted|unstable|incomplete|internal),\s*([a-zA-Z0-9_]+),", source, re.M)
        if not entries:
            raise ValueError("missing " + file + " gates")
        for status, name in entries:
            if name in gates:
                raise ValueError("duplicate language gate")
            gates[name] = status
    spec = (compiler / "rustc_target/src/spec/mod.rs").read_text()
    targets = re.findall(r'^\s*\("([a-zA-Z0-9_.-]+)",', spec.split("supported_targets! {", 1)[1].split("\n}", 1)[0], re.M)
    options = (compiler / "rustc_session/src/options.rs").read_text()
    result = {"language_gates": gates, "targets": dict.fromkeys(targets, "declared")}
    for marker, key in (("CG_OPTIONS,", "codegen"), ("Z_OPTIONS,", "unstable_options")):
        block = options.split(marker, 1)[1].split("\n}", 1)[0]
        names = re.findall(r"^    ([a-zA-Z0-9_]+) *: [^\n]+? =", block, re.M)
        result[key] = {name.replace("_", "-"): "declared" for name in names}
    if not all(result.values()):
        raise ValueError("empty compiler inventory section")
    return result


def combine(left, right):
    return {section: {name: {"rustc": entries.get(name), "ohm": right[section].get(name)}
                      for name in sorted(entries.keys() | right[section].keys())}
            for section, entries in left.items()}


def attributes(name):
    if name in ("lang_items", "no_core"):
        return b""  # Already enabled in the shared object fixture.
    gates = [name]
    if name in ("function_arg_const_generics", "gca_const_items", "gca_macroless_args", "gca_macroless_items"):
        gates.append("gca_min_const_items")
    if name in ("gca_adts", "unsized_const_params"):
        gates.append("adt_const_params")
    header = f"#![feature({','.join(gates)})]\n"
    if name == "staged_api":
        header += '#![unstable(feature="rustle_probe",issue="none")]\n'
    return header.encode()


def probe(compiler, plugin, entries, jobs, mode, family):
    fixture = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")

    def run(name):
        attr = attributes(name)

        def build(engine):
            with tempfile.TemporaryDirectory() as cwd:
                cmd = [compiler, "-Zcodegen-backend=" + engine, "--edition=2024",
                       "--crate-type=lib", "--emit=obj", "-Cpanic=abort", "-Awarnings",
                       "-o", "probe.o", "-"]
                if family == "ohm" and name == "gca_const_items":
                    cmd.insert(1, "-Znext-solver=globally")
                try:
                    p = subprocess.run(cmd, cwd=cwd, env=env, input=attr + fixture,
                                       capture_output=True, timeout=30)
                except subprocess.TimeoutExpired:
                    return "timeout"
                if p.returncode < 0 or p.returncode == 101 or b"internal compiler error" in p.stderr:
                    return "crash"
                if p.returncode:
                    return "rejected"
                path = Path(cwd, "probe.o")
                return "emitted" if path.is_file() and b"rustle_identity" in path.read_bytes() else "missing"

        engines = {"control": "llvm", "candidate": str(plugin)}
        return {label: build(engine) for label, engine in engines.items() if mode in (label, "both")}

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return dict(zip(entries, pool.map(run, entries)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rustc-source", type=Path)
    parser.add_argument("--ohm-source", type=Path)
    parser.add_argument("--mode", choices=("control", "candidate", "both"), default="both")
    parser.add_argument("--probe", choices=("rustc", "ohm"))
    parser.add_argument("--compiler", type=Path)
    parser.add_argument("--backend", type=Path)
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=3)
    args = parser.parse_args()
    roots = {"rustc": args.rustc_source, "ohm": args.ohm_source}
    if not any(roots.values()) or (args.probe and not roots[args.probe]):
        parser.error("supply the corresponding --rustc-source or --ohm-source")
    if bool(args.probe) != bool(args.compiler) or bool(args.probe and args.mode != "control") != bool(args.backend):
        parser.error("probes require --compiler and candidates also require --backend")
    sources = {name: inventory(path) for name, path in roots.items() if path}
    output = {"counts": {k: {section: len(entries) for section, entries in data.items()}
                         for k, data in sources.items()},
              "declarations": combine(sources["rustc"], sources["ohm"]) if len(sources) == 2 else sources}
    failed = False
    if args.probe:
        source = sources[args.probe]
        compiler = args.compiler.resolve(strict=True)
        plugin = args.backend.resolve(strict=True) if args.backend else None
        query = [compiler]
        if args.mode == "candidate":
            query.append("-Zcodegen-backend=" + str(plugin))
        env = dict(os.environ, RUSTC_BOOTSTRAP="1")
        actual = subprocess.check_output([*query, "--print=target-list"], text=True, env=env, timeout=30)
        if set(actual.splitlines()) != set(source["targets"]):
            raise SystemExit("Compiler and selected source target lists differ")
        for option, key in (("C", "codegen"), ("Z", "unstable_options")):
            help_text = subprocess.check_output([*query, "-" + option, "help"], text=True,
                                                env=env, timeout=30)
            names = re.findall(r"^ +-" + option + r" +([^ =]+)", help_text, re.M)
            if set(names) != set(source[key]):
                raise SystemExit("Compiler and selected source option lists differ")
        rows = probe(compiler, plugin, sorted(source["language_gates"]), args.jobs, args.mode, args.probe)
        totals = Counter("/".join(row.values()) for row in rows.values())
        output["gate_probe"] = {"compiler": args.probe, "mode": args.mode, "counts": totals, "rows": rows}
        failed = any(result != "emitted" for row in rows.values() for result in row.values())
    print(json.dumps(output, sort_keys=True))
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

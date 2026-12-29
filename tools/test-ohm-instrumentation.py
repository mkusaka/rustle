#!/usr/bin/env python3
"""Exercise native coverage and PGO through the installed Ohm cargo rustle run."""
import argparse
import json
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys
import tempfile

TOOLS = Path(__file__).resolve().parent
HOST = runpy.run_path(str(TOOLS / "bench-ohm-host.py"))
audit_loader = runpy.run_path(str(TOOLS / "verify-cranelift.py"))["audit_loader"]
invoke = HOST["invoke"]
require = HOST["require"]

SOURCE = """#[inline(never)]
#[unsafe(no_mangle)]
pub fn choose(x: i32) -> i32 {
    if x > 0 {
        std::hint::black_box(x * 3)
    } else {
        std::hint::black_box(x + 7)
    }
}
fn main() {
    let x = if std::env::args().len() > 1 { -1 } else { 1 };
    for _ in 0..500 {
        assert_eq!(choose(std::hint::black_box(x)), if x > 0 { 3 } else { 6 });
    }
    println!("verified");
}
"""


def check_coverage(path):
    lines = path.read_text().splitlines()
    require([s for s in lines if s.startswith("SF:")] == ["SF:src/main.rs"],
            "unexpected Ohm coverage source")
    require(any(re.fullmatch(r"FNDA:500,ohm_probe::choose(?:#\d+)?", s) for s in lines)
            and {"DA:5,500", "DA:7,0", "BRDA:4,0,0,500", "BRDA:4,0,1,0"} <= set(lines),
            "incorrect Ohm function, line or branch counts")


def check_training(path):
    data = path.read_bytes()
    require(data.startswith(b"RUSTPGO1") and (len(data) - 8) % 24 == 0, "invalid native profile")
    counts = {}
    for key, block, hits in struct.iter_unpack("<QQQ", data[8:]):
        rows = counts.setdefault(key, {})
        require(block not in rows, "duplicate native profile record")
        rows[block] = hits
    require(any(rows.get(0) == 500 and 0 in rows.values() for rows in counts.values()),
            "missing hot and unused blocks in native training data")


def check_use(stderr):
    rows = re.findall(rb"^rustle-pgo: local=(\d+) matched=(\d+) cold_blocks=(\d+)$", stderr, re.M)
    require(any(0 < int(matched) <= int(local) and int(cold) > 0 for local, matched, cold in rows),
            "Ohm did not apply the native profile")


def run(work, env, cargo, phase, options, args=()):
    logs = work / phase
    logs.mkdir()
    target = logs / "target"
    child = dict(env, LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(logs / "loader"),
                 CARGO_TARGET_DIR=str(target))
    command = [sys.executable, *options, "--", cargo, "rustle", "run", "--offline",
               "--message-format=json-render-diagnostics", "--target", HOST["TARGET"],
               "--release", "--", *args]
    result, _ = invoke(work, command, child, f"Ohm {phase}")
    audit_loader(logs, strict=True)
    traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
              if line.startswith(b"rustle: {")]
    require(traces and all(t["hosted"] and t["backend"] == "cranelift" and
                           t["llvm"] is False and t["llvm_items"] == t["rattle_functions"] == 0
                           for t in traces) and sum(t["cranelift_items"] for t in traces) > 0,
            f"missing hosted Cranelift evidence for {phase}")
    outputs = [item for line in result.stdout.splitlines() if line.startswith(b'{"reason":')
               and (item := json.loads(line)).get("executable")]
    require(len(outputs) == 1 and not outputs[0]["fresh"] and b"verified" in result.stdout.splitlines(),
            f"missing fresh workload execution for {phase}")
    exe = Path(outputs[0]["executable"]).resolve(strict=True)
    require(exe.is_relative_to(target), "unexpected Ohm executable location")
    return exe, result.stderr


def verify(root, work):
    plugin = root / "lib/rustle/librustc_codegen_rustle.so"
    cargo, env = HOST["host"](root, plugin, work)
    for key in ("RUSTC", "RUSTLE_HOSTED", "CARGO_ENCODED_RUSTFLAGS"):
        del env[key]
    guard = work / "guard"
    invoke(work, [sys.executable, TOOLS / "audit-native.py", "--guard-path", guard],
           env, "create Ohm instrumentation guards")
    env.update(PATH=f"{root}/bin:{guard}:/usr/bin:/bin",
               RUSTLE_CLIF_ONLY="1", RUSTLE_MODE="oneshot", RUSTLE_SYSROOT=str(root),
               RUSTLE_BACKEND=str(plugin), RUSTLE_PGO_REPORT="1", CARGO_INCREMENTAL="0")
    installed = root / "tools"
    (work / "Cargo.toml").write_text(
        '[package]\nname = "ohm_probe"\nversion = "0.1.0"\nedition = "2024"\n')
    (work / "src").mkdir()
    (work / "src/main.rs").write_text(SOURCE)
    report = work / "coverage.info"
    run(work, env, cargo, "coverage",
        [installed / "coverage.py", "--level", "branch", "--source-root", ".", "-o", report])
    check_coverage(report)

    # Reverse the workload without changing source. Verify the backend consumed
    # each profile and put the opposite arm on the fall-through path.
    for name, args, jump in (("positive", [], b"jle"), ("negative", ["negative"], b"jg")):
        profile = work / f"{name}.pgo"
        run(work, env, cargo, f"train-{name}", [installed / "pgo.py", "generate", profile], args)
        check_training(profile)
        exe, stderr = run(work, env, cargo, f"use-{name}", [installed / "pgo.py", "use", profile], args)
        check_use(stderr)
        disasm, _ = invoke(work, ["objdump", "--disassemble=choose", exe], env, "inspect Ohm layout")
        require(b"lock add" not in disasm.stdout and re.search(rb"\b" + jump + rb"\b", disasm.stdout),
                f"unexpected {name} native profile layout")
    require(not any((guard / flag).exists() for flag in ("called", "llvm-called")),
            "unexpected tool fallback during instrumentation")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        verify(args.driver.resolve(strict=True), Path(tmp).resolve())
    print("Ohm native coverage and both PGO branch layouts passed with no observed LLVM loads")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        raise SystemExit("Invalid Ohm instrumentation input or output") from None

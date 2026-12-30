#!/usr/bin/env python3
"""Exercise native coverage, PGO and XRay through the installed Ohm cargo rustle run."""
import argparse
from contextlib import contextmanager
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
    logs.mkdir(exist_ok=True)
    target = logs / "target"
    child = dict(env, LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(logs / "loader"),
                 CARGO_TARGET_DIR=str(target))
    wrapper = [sys.executable, *options, "--"] if options else []
    command = [*wrapper, cargo, "rustle", "run", "--offline", "--message-format=json-render-diagnostics",
               "--target", HOST["TARGET"], "--release", "--", *args]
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


def check_layout(disassembly, name, arm):
    if arm:
        branch = b"b.le" if name == "positive" else b"b.gt"
        counter = rb"\b(?:ldadd\w*|ldax?r|ldxr|stlx?r|stxr)\b"
    else:
        branch = b"jle" if name == "positive" else b"jg"
        counter = rb"lock add"
    require(not re.search(counter, disassembly)
            and re.search(rb"\b" + re.escape(branch) + rb"\b", disassembly),
            f"unexpected {name} native profile layout")


def check_xray(work, env, cargo, installed):
    logs = work / "xray"
    logs.mkdir()
    tools = dict(env, LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(logs / "loader.tools"))
    runtime = logs / "runtime.o"
    raw = logs / "events.bin"
    report = logs / "events.json"
    invoke(work, ["gcc", "-fPIE", "-O2", "-fcf-protection=branch", "-c", installed / "xray-entry.c",
                  "-o", runtime], tools, "compile installed Ohm XRay runtime")
    # Entry PCs must resolve back to choose even after ENDBR64 and odd pads.
    flags = ["-Zinstrument-xray=always", "-Zpatchable-function-entry=8,3", "-Zcf-protection=branch",
             f"-Clink-arg={runtime}", "-Clink-arg=-lc", "-Clink-arg=-Wl,-z,start-stop-gc,--build-id=sha1"]
    child = dict(env, CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags), CARGO_PROFILE_RELEASE_STRIP="none",
                 RUSTLE_XRAY_FILE=str(raw), RUSTLE_XRAY_BUILD_ID="1", RUSTLE_XRAY_TIMED="1")
    exe, _ = run(work, child, cargo, "xray", [])
    with raw.open("rb") as stream:
        require(stream.read(8) == b"RXELF001", "missing Ohm XRay build ID")
    invoke(work, [sys.executable, installed / "xray.py", "--elf", exe, "--entries", raw, "-o", report],
           tools, "decode installed Ohm XRay trace")
    audit_loader(logs, strict=True)
    events = [event["cat"] for event in json.loads(report.read_text())["traceEvents"]
              if event["name"] == "choose"]
    require(events == ["entry", "return"] * 500, "wrong Ohm XRay function or event order")


@contextmanager
def stage(name):
    # Keep compiler output and workspace details in the private build log.
    try:
        yield
    except Exception:
        print(f"Ohm check: instrumentation {name}", file=sys.stderr)
        raise


def verify(root, work):
    with stage("setup"):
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
    with stage("coverage"):
        report = work / "coverage.info"
        run(work, env, cargo, "coverage",
            [installed / "coverage.py", "--level", "branch", "--source-root", ".", "-o", report])
        check_coverage(report)

    # Reverse the workload without changing source. Verify the backend consumed
    # each profile and put the opposite arm on the fall-through path.
    arm = HOST["TARGET"] == "aarch64-unknown-linux-gnu"
    for name, args in (("positive", []), ("negative", ["negative"])):
        with stage(f"train-{name}"):
            profile = work / f"{name}.pgo"
            run(work, env, cargo, f"train-{name}", [installed / "pgo.py", "generate", profile], args)
            check_training(profile)
        with stage(f"use-{name}"):
            exe, stderr = run(work, env, cargo, f"use-{name}", [installed / "pgo.py", "use", profile], args)
            check_use(stderr)
        with stage(f"layout-{name}"):
            disasm, _ = invoke(work, ["objdump", "--disassemble=choose", exe], env, "inspect Ohm layout")
            check_layout(disasm.stdout, name, arm)
    with stage("trace"):
        if arm:
            # ARM64 emits native callbacks. The patchable sled ABI is x86-specific.
            report = work / "events.json"
            run(work, env, cargo, "native-trace", [installed / "xray.py", "-o", report])
            events = [row["cat"] for row in json.loads(report.read_text())["traceEvents"]
                      if row["name"] == "choose"]
            require(events == ["entry", "return"] * 500, "wrong Ohm native event order")
        else:
            check_xray(work, env, cargo, installed)
    with stage("guard"):
        require(not any((guard / flag).exists() for flag in ("called", "llvm-called")),
                "unexpected tool fallback during instrumentation")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        verify(args.driver.resolve(strict=True), Path(tmp).resolve())
    trace = "native callbacks" if HOST["TARGET"].startswith("aarch64-") else "XRay sleds"
    print(f"Ohm native coverage, both PGO branch layouts and {trace} passed with no observed LLVM loads")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        raise SystemExit("Invalid Ohm instrumentation input or output") from None

"""Compare standalone object headers across the selected rustc target list."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile

SOURCE = b"""
#![feature(no_core, lang_items)]
#![allow(internal_features)]
#![no_core]
#[lang = "pointee_sized"] pub trait PointeeSized {}
#[lang = "meta_sized"] pub trait MetaSized: PointeeSized {}
#[lang = "sized"] pub trait Sized: MetaSized {}
#[lang = "copy"] pub trait Copy {}
#[unsafe(no_mangle)] pub extern "C" fn rustle_identity(x: u32) -> u32 { x }
"""


def macho_signature(data):
    # Older deployment targets use one LC_VERSION_MIN_* command. For
    # pre-Apple-Silicon SDKs the x86-64 CPU implies a simulator.
    cpu = data[4:12].hex()
    count, size = struct.unpack_from("<II", data, 16)
    end = 32 + size
    if end > len(data):
        return None
    offset = 32
    version = None
    legacy = {0x24: 1, 0x25: 2, 0x2f: 3, 0x30: 4}
    for _ in range(count):
        if offset + 8 > end:
            return None
        tag, length = struct.unpack_from("<II", data, offset)
        if length < 8 or offset + length > end:
            return None
        if tag == 0x32 or tag in legacy:
            if version is not None or length < (24 if tag == 0x32 else 16):
                return None
            if tag == 0x32:
                version = struct.unpack_from("<II", data, offset + 8)
            else:
                platform = legacy[tag]
                if cpu.startswith("07000001") and platform != 1:
                    platform += 5
                version = (platform, struct.unpack_from("<I", data, offset + 8)[0])
        offset += length
    if offset != end or version is None:
        return None
    return ("mach64", cpu, *version)


def signature(data):
    if len(data) < 64 or b"rustle_identity" not in data:
        return None
    if data.startswith(b"\x7fELF") and data[4] in (1, 2) and data[5] in (1, 2):
        endian = "little" if data[5] == 1 else "big"
        if int.from_bytes(data[16:18], endian) != 1:
            return None
        flags = 36 if data[4] == 1 else 48
        return ("elf", data[4], data[5], data[7], data[8],
                int.from_bytes(data[18:20], endian),
                int.from_bytes(data[flags:flags + 4], endian))
    if data[:4] == bytes.fromhex("cffaedfe") and int.from_bytes(data[12:16], "little") == 1:
        return macho_signature(data)
    if data[:2] in (b"\x64\x86", b"\x64\xaa") and data[16:18] == b"\0\0":
        return ("coff", data[:2].hex())
    return None


def compare(control, candidate):
    if isinstance(control, str):
        return "control-" + control
    if control is None:
        return "control-failed"
    if isinstance(candidate, str):
        return "backend-" + candidate
    if candidate is None:
        return "backend-failed"
    a, b = signature(control), signature(candidate)
    if a is None or b is None:
        return "unclassified"
    return "header-match" if a == b else "header-difference"


def observation(result):
    if isinstance(result, str):
        return result
    if result is None:
        return "failed"
    return "classified" if signature(result) is not None else "unclassified"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path, help="compiler for the requested mode")
    parser.add_argument("backend", nargs="?", type=Path, help="staged Cranelift dylib")
    parser.add_argument("--target", action="append")
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=3)
    parser.add_argument("--require-match", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--control-only", action="store_true", help="record LLVM headers without a plugin")
    modes.add_argument("--baseline", type=Path, help="compare only the plugin against a control-only report")
    modes.add_argument("--candidate-only", action="store_true",
                        help="inspect candidate headers without invoking the LLVM control")
    args = parser.parse_args()
    if args.control_only == bool(args.backend):
        parser.error("supply a backend except with --control-only")
    if args.require_match and (args.candidate_only or args.control_only):
        parser.error("--require-match needs a control")
    compiler = args.compiler.resolve(strict=True)
    backend = args.backend.resolve(strict=True) if args.backend else None
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")
    query = [compiler]
    if args.candidate_only or args.baseline:
        query.append(f"-Zcodegen-backend={backend}")
    elif args.control_only:
        query.append("-Zcodegen-backend=llvm")
    available = subprocess.check_output([*query, "--print", "target-list"], env=env,
                                        text=True, timeout=30).splitlines()
    fixture = hashlib.sha256(SOURCE).hexdigest()
    if args.control_only or args.baseline:
        version = subprocess.check_output([*query, "-vV"], env=env, text=True, timeout=30)
        hashes = re.findall(r"^commit-hash: ([0-9a-f]{40})$", version, re.M)
        if len(hashes) != 1:
            parser.error("offline comparison needs a known rustc revision")
        revision = hashes[0]
    baseline = {}
    if args.baseline:
        report = json.loads(args.baseline.read_text())
        if (not isinstance(report, dict) or report.get("mode") != "control-only"
                or report.get("fixture") != fixture or not isinstance(report.get("headers"), dict)):
            parser.error("expected a control-only report for this fixture")
        if report.get("rustc_commit") != revision:
            parser.error("control and candidate rustc revisions must match")
        baseline = report["headers"]
        if not baseline or any(not isinstance(value, list) or not value for value in baseline.values()):
            parser.error("control did not classify every requested target")
        if args.target and set(args.target) != baseline.keys():
            parser.error("target selection differs from the baseline")
    targets = sorted(set(args.target or baseline or available))
    if not targets or any(t not in available or not re.fullmatch(r"[a-zA-Z0-9_.-]+", t)
                          for t in targets):
        parser.error("expected built-in targets")

    def check(target):
        def build(engine):
            with tempfile.TemporaryDirectory() as cwd:
                command = [compiler, f"-Zcodegen-backend={engine}", "--target", target,
                           "--crate-name=probe", "--crate-type=lib", "-Cpanic=abort",
                           "--emit=obj", "-o", "probe.o", "-"]
                try:
                    result = subprocess.run(command, input=SOURCE, env=env, cwd=cwd,
                                            timeout=30, capture_output=True)
                except subprocess.TimeoutExpired:
                    return "timeout"
                if result.returncode < 0 or result.returncode == 101 or b"internal compiler error" in result.stderr:
                    return "crash"
                path = Path(cwd) / "probe.o"
                return path.read_bytes() if not result.returncode and path.is_file() else None
        if args.control_only:
            control = build("llvm")
            status = observation(control)
            header = signature(control) if status == "classified" else None
            return "control-" + status, {"control": status}, header
        if args.candidate_only or args.baseline:
            candidate = build(backend)
            status = observation(candidate)
            state = "backend-" + status
            detail = {"backend": status}
            if args.baseline:
                detail["control"] = "classified"
                if status == "classified":
                    matches = json.dumps(signature(candidate)) == json.dumps(baseline[target])
                    state = "header-match" if matches else "header-difference"
            return state, detail, None
        control = build("llvm")
        candidate = build(backend)
        return compare(control, candidate), {
            "control": observation(control), "backend": observation(candidate),
        }, None

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = dict(zip(targets, pool.map(check, targets)))
    rows = {t: state for t, (state, _, _) in results.items()}
    observations = {t: detail for t, (_, detail, _) in results.items()}
    counts = Counter(rows.values())
    output = dict(counts=counts, targets=rows, observations=observations)
    if args.control_only:
        output.update(mode="control-only", fixture=fixture, rustc_commit=revision,
                      headers={t: header for t, (_, _, header) in results.items()})
    print(json.dumps(output, sort_keys=True))
    if args.control_only:
        if counts["control-classified"] != len(rows):
            raise SystemExit(1)
        return
    success = "backend-classified" if args.candidate_only else "header-match"
    if not counts[success] or (args.require_match or args.baseline) and counts[success] != len(rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

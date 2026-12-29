"""Collect Rustle source-region counts and export lines and branch outcomes as LCOV."""
import argparse
from collections import Counter, defaultdict
import os
from pathlib import Path
import struct
import subprocess
import tempfile


def _records(data):
    pos = 0
    while pos < len(data):
        hits, length = struct.unpack_from("<QQ", data, pos)
        end = pos + length
        if length <= 16 or length % 8 or end > len(data):
            raise ValueError("Invalid coverage record")
        pos += 16
        while pos < end:
            start, low, last, high, size = struct.unpack_from("<5Q", data, pos)
            pos += 40
            if pos + size > end or not size or not start or last < start:
                raise ValueError("Invalid source region")
            name = os.fsdecode(data[pos:pos + size])
            if any(ch in name for ch in "\r\n\0"):
                raise ValueError("Invalid LCOV file name")
            side, low = divmod(low, 1 << 62)
            if side > 2:
                raise ValueError("Invalid source region kind")
            yield (name, start, low, last, high), side, hits
            pos += (size + 7) & ~7


def read_regions(data):
    for region, side, hits in _records(data):
        if not side:
            yield region, hits


def lcov(folder):
    regions = Counter()
    branches = defaultdict(lambda: defaultdict(Counter))
    for record in folder.glob("regions.*"):
        for region, side, count in _records(record.read_bytes()):
            if side:
                branches[region[0]][region[1:]][side] += count
            else:
                regions[region] += count
    if not regions and not branches:
        raise ValueError("No coverage records. Run an instrumented executable or test.")
    files = defaultdict(Counter)
    for (name, start, _, last, high), hits in regions.items():
        # Overlapping source expressions should not multiply a line's hit count.
        for line in range(start, last + int(high != 0 or start == last)):
            files[name][line] = max(files[name][line], hits)
    for name in sorted(files.keys() | branches.keys()):
        counts = files[name]
        yield "SF:" + name
        for line, hits in sorted(counts.items()):
            yield f"DA:{line},{hits}"
        yield f"LF:{len(counts)}"
        yield f"LH:{sum(hits > 0 for hits in counts.values())}"
        if name in branches:
            taken = 0
            # Stable block IDs distinguish conditions sharing the same line.
            for block, (span, pair) in enumerate(sorted(branches[name].items())):
                executed = pair[1] or pair[2]
                for edge, hits in enumerate((pair[1], pair[2])):
                    taken += int(hits > 0)
                    yield f"BRDA:{span[0]},{block},{edge},{hits if executed else '-'}"
            yield f"BRF:{2 * len(branches[name])}"
            yield f"BRH:{taken}"
        yield "end_of_record"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", type=Path, required=True, help="new LCOV file")
    parser.add_argument("--level", choices=("block", "branch", "condition"),
                        help="choose the pinned compiler's coverage instrumentation level")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- cargo +rustle test")
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.o.exists():
        parser.error("provide a test or run command and a fresh output path")
    if os.environ.get("RUSTFLAGS"):
        parser.error("use CARGO_ENCODED_RUSTFLAGS for additional compiler flags")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        collector = folder / "coverage.o"
        subprocess.run(["gcc", "-fPIC", "-c", Path(__file__).with_name("native-coverage.c"),
                        "-o", collector], check=True)
        flags = ["-Cinstrument-coverage", "-Zno-profiler-runtime", f"-Clink-arg={collector}"]
        if args.level:
            flags.append(f"-Zcoverage-options={args.level}")
        if extra := os.environ.get("CARGO_ENCODED_RUSTFLAGS"):
            flags.insert(0, extra)
        env = dict(os.environ, CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags),
                   RUSTLE_COVERAGE_DIR=str(folder))
        if code := subprocess.call(command, env=env):
            raise SystemExit(code)
        report = "\n".join(lcov(folder)) + "\n"
        with args.o.open("x", errors="surrogateescape") as out:
            out.write(report)


if __name__ == "__main__":
    main()

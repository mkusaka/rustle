"""Collect Rustle source-region counts and export executable lines as LCOV."""
import argparse
from collections import Counter, defaultdict
import os
from pathlib import Path
import struct
import subprocess
import tempfile


def read_regions(data):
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
            yield (name, start, low, last, high), hits
            pos += (size + 7) & ~7


def lcov(folder):
    regions = Counter()
    for record in folder.glob("regions.*"):
        for region, count in read_regions(record.read_bytes()):
            regions[region] += count
    if not regions:
        raise ValueError("No coverage records. Run an instrumented executable or test.")
    files = defaultdict(Counter)
    for (name, start, _, last, high), hits in regions.items():
        # Overlapping source expressions should not multiply a line's hit count.
        for line in range(start, last + int(high != 0 or start == last)):
            files[name][line] = max(files[name][line], hits)
    for name, counts in sorted(files.items()):
        yield "SF:" + name
        for line, hits in sorted(counts.items()):
            yield f"DA:{line},{hits}"
        yield f"LF:{len(counts)}"
        yield f"LH:{sum(hits > 0 for hits in counts.values())}"
        yield "end_of_record"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", type=Path, required=True, help="new LCOV file")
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

"""Collect Rustle source-region counts and export function, line and branch counts as LCOV."""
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
            kind, low = divmod(low, 1 << 62)
            payload = data[pos:pos + size]
            function = None
            if kind == 3:
                payload, _, symbol = payload.partition(b"\0")
                if not symbol or any(ch in symbol for ch in b"\r\n\0,"):
                    raise ValueError("Invalid LCOV function name")
                function = symbol.decode("utf-8")
            name = os.fsdecode(payload)
            if not name or any(ch in name for ch in "\r\n\0"):
                raise ValueError("Invalid LCOV file name")
            yield (name, start, low, last, high), kind, hits, function
            pos += (size + 7) & ~7


def read_regions(data):
    for region, side, hits, _ in _records(data):
        if not side:
            yield region, hits


def lcov(folder):
    regions = Counter()
    functions = defaultdict(dict)
    branches = defaultdict(lambda: defaultdict(Counter))
    for record in folder.glob("regions.*"):
        for region, side, count, function in _records(record.read_bytes()):
            if function is not None:
                entries = functions[region[0]]
                line, hits = entries.get(function, (region[1], 0))
                entries[function] = min(line, region[1]), hits + count
            elif side:
                branches[region[0]][region[1:]][side] += count
            else:
                regions[region] += count
    if not regions and not branches and not functions:
        raise ValueError("No coverage records. Run an instrumented executable or test.")
    files = defaultdict(Counter)
    for (name, start, _, last, high), hits in regions.items():
        # Overlapping source expressions should not multiply a line's hit count.
        for line in range(start, last + int(high != 0 or start == last)):
            files[name][line] = max(files[name][line], hits)
    for name in sorted(files.keys() | branches.keys() | functions.keys()):
        counts = files[name]
        yield "SF:" + name
        if name in functions:
            entries = sorted(functions[name].items(), key=lambda item: (item[1][0], item[0]))
            for function, (line, _) in entries:
                yield f"FN:{line},{function}"
            for function, (_, hits) in entries:
                yield f"FNDA:{hits},{function}"
            yield f"FNF:{len(entries)}"
            yield f"FNH:{sum(hits > 0 for _, (_, hits) in entries)}"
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
    from native_flags import instrument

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
        env = dict(os.environ, RUSTLE_COVERAGE_DIR=str(folder))
        instrument(env, flags)
        if code := subprocess.call(command, env=env):
            raise SystemExit(code)
        report = "\n".join(lcov(folder)) + "\n"
        with args.o.open("x", errors="surrogateescape") as out:
            out.write(report)


if __name__ == "__main__":
    main()

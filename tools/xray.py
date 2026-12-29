"""Collect Rustle native function events as Chrome Trace Event JSON."""
import argparse
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile


def events(stream):
    header = struct.Struct("<5Q")
    kinds = ("entry", "return", "tail")
    while data := stream.read(header.size):
        if len(data) != header.size:
            raise ValueError("Truncated Rustle trace event")
        ns, pid, tid, kind, size = header.unpack(data)
        if kind >= len(kinds) or not 0 < size <= 1 << 24:
            raise ValueError("Invalid Rustle trace event")
        name = stream.read(size)
        if len(name) != size:
            raise ValueError("Truncated Rustle trace symbol")
        # An unwind may cross a frame without visiting a return block.
        # Instant events keep later calls readable after a caught panic.
        yield dict(name=name.decode(), cat=kinds[kind], ph="i", s="t",
                   pid=pid, tid=tid, ts=ns / 1000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", type=Path, required=True, help="new JSON trace file")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- cargo +rustle test")
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.o.exists():
        parser.error("provide a test or run command and a fresh output path")
    if os.environ.get("RUSTFLAGS"):
        parser.error("use CARGO_ENCODED_RUSTFLAGS for additional compiler flags")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        collector = root / "trace.o"
        raw = root / "events"
        raw.touch(mode=0o600)
        subprocess.run(["gcc", "-fPIC", "-O2", "-c", Path(__file__).with_suffix(".c"),
                        "-o", collector], check=True)
        flags = ["--cfg=rustle_native_trace", f"-Clink-arg={collector}"]
        # Doctest binaries may link instrumented rlibs. Cargo sends them
        # rustdoc flags separately from the flags used to build the library.
        docs = os.environ.get("CARGO_ENCODED_RUSTDOCFLAGS")
        if docs is None:
            docs = "\x1f".join(os.environ.get("RUSTDOCFLAGS", "").split())
        docflags = "\x1f".join(([docs] if docs else []) + flags)
        if extra := os.environ.get("CARGO_ENCODED_RUSTFLAGS"):
            flags.insert(0, extra)
        env = dict(os.environ, CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags),
                   CARGO_ENCODED_RUSTDOCFLAGS=docflags, RUSTLE_TRACE_FILE=str(raw))
        if code := subprocess.call(command, env=env):
            raise SystemExit(code)
        if not raw.stat().st_size:
            raise SystemExit("No function events. Use a matching Rustle Cranelift host.")
        trace = root / "trace.json"
        with raw.open("rb") as source, trace.open("w") as output:
            output.write('{"traceEvents":[')
            for i, event in enumerate(events(source)):
                if i:
                    output.write(",\n")
                json.dump(event, output)
            output.write("]}\n")
        with trace.open("rb") as source, args.o.open("xb") as output:
            while chunk := source.read(65536):
                output.write(chunk)


if __name__ == "__main__":
    main()

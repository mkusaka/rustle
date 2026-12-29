"""Convert Rustle native or XRay entry events to Chrome Trace Event JSON."""
import argparse
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile


def events(stream):
    header = struct.Struct("<5Q")
    kinds = ("entry", "return", "tail", "unwind")
    while data := stream.read(header.size):
        if len(data) != header.size:
            raise ValueError("Truncated Rustle trace event")
        ns, pid, tid, kind, size = header.unpack(data)
        if kind >= len(kinds) or not 0 < size <= 1 << 24:
            raise ValueError("Invalid Rustle trace event")
        name = stream.read(size)
        if len(name) != size:
            raise ValueError("Truncated Rustle trace symbol")
        # An unwind can skip frames with no local cleanup entirely.
        # Instant events keep later calls readable after a caught panic.
        yield dict(name=name.decode(), cat=kinds[kind], ph="i", s="t",
                   pid=pid, tid=tid, ts=ns / 1000)


def entry_names(binary):
    """Resolve only function addresses recorded in this executable's v2 map."""
    binary = binary.resolve(strict=True)

    def lines(tool, *args):
        result = subprocess.run([tool, *args, binary], capture_output=True, text=True,
                                env=dict(os.environ, LC_ALL="C"), errors="replace")
        if result.returncode:
            raise ValueError(f"{tool} could not read the XRay ELF or its entry map")
        return result.stdout.splitlines()

    # GNU objdump -s emits 16 bytes per row in four groups of four.
    dump = lines("objdump", "-s", "-j", "xray_instr_map")
    if not any(row.endswith("file format elf64-x86-64") for row in dump):
        raise ValueError("Expected a GNU x86-64 ELF executable")
    data = bytearray()
    base = None
    for row in dump[dump.index("Contents of section xray_instr_map:") + 1:]:
        if not row.strip():
            continue
        fields = row.split()
        addr = int(fields[0], 16)
        if base is None:
            base = addr
        block = bytes.fromhex("".join(fields[1:5]))
        if addr != base + len(data) or len(block) != 16:
            raise ValueError("Malformed XRay map dump")
        data.extend(block)
    if not data or len(data) % 32:
        raise ValueError("Expected complete XRay v2 entry records")
    entries = set()
    for index, (offset, function, flags) in enumerate(struct.iter_unpack("<qq16s", data)):
        pos = base + 32 * index
        pc = pos + offset
        if (pc % 2 or pc != pos + 8 + function or pc in entries
                or flags != bytes([0, 1, 2]) + bytes(13)):
            raise ValueError("Invalid or unsupported XRay v2 entry map")
        entries.add(pc)

    names = {}
    for row in lines("gcc-nm", "-n", "--defined-only", "-C"):
        fields = row.split(None, 2)
        if len(fields) == 3 and fields[1] in ("t", "T", "w", "W"):
            pc = int(fields[0], 16)
            if pc in entries:
                names.setdefault(pc, fields[2])
    if not names:
        raise ValueError("No XRay function symbols found. Use the original unstripped executable.")
    return names


def entry_events(stream, names):
    # There is no clock or process ID in an entry record. Use one synthetic
    # process and file order as the viewer coordinate, never elapsed time.
    record = struct.Struct("<QQ")
    index = 0
    while data := stream.read(record.size):
        if len(data) != record.size:
            raise ValueError("Truncated XRay entry record")
        tid, pc = record.unpack(data)
        if not tid or tid > 0x7fffffff:
            raise ValueError("Invalid XRay thread ID")
        if pc not in names:
            raise ValueError(f"Unknown XRay entry {pc:#x}. Use the matching unstripped executable.")
        yield dict(name=names[pc], cat="entry (sequence only)", ph="i", s="t",
                   pid=0, tid=tid, ts=index, args={"sequence": index, "elf_pc": hex(pc)})
        index += 1
    if not index:
        raise ValueError("No XRay entry events")


def write_trace(decode, raw, root, destination):
    trace = root / "trace.json"
    with raw.open("rb") as source, trace.open("w") as output:
        output.write('{"traceEvents":[')
        for i, event in enumerate(decode(source)):
            if i:
                output.write(",\n")
            json.dump(event, output)
        output.write("]}\n")
    with trace.open("rb") as source, destination.open("xb") as output:
        while chunk := source.read(65536):
            output.write(chunk)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", type=Path, required=True, help="new JSON trace file")
    parser.add_argument("--entries", type=Path, help="read RUSTLE_XRAY_FILE in sequence order")
    parser.add_argument("--elf", type=Path, help="matching unstripped executable for --entries")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- cargo +rustle test")
    args = parser.parse_args()
    if args.entries or args.elf:
        if not args.entries or not args.elf or args.command:
            parser.error("use --entries FILE and --elf EXECUTABLE without a command")
        try:
            names = entry_names(args.elf)
            with tempfile.TemporaryDirectory() as tmp:
                write_trace(lambda stream: entry_events(stream, names), args.entries, Path(tmp), args.o)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        return

    from native_flags import instrument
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
        env = dict(os.environ, RUSTLE_TRACE_FILE=str(raw))
        instrument(env, flags)
        if code := subprocess.call(command, env=env):
            raise SystemExit(code)
        if not raw.stat().st_size:
            raise SystemExit("No function events. Use a matching Rustle Cranelift host.")
        write_trace(events, raw, root, args.o)


if __name__ == "__main__":
    main()

"""Convert Rustle native or XRay sled events to Chrome Trace Event JSON."""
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
    """Resolve each sled to the owning function and its event category."""
    binary = binary.resolve(strict=True)

    def lines(tool, *args):
        result = subprocess.run([tool, *args, binary], capture_output=True, text=True,
                                env=dict(os.environ, LC_ALL="C"), errors="replace")
        if result.returncode:
            raise ValueError(f"{tool} could not read the XRay ELF or its entry map")
        return result.stdout.splitlines()

    # Cross objdump can report only "elf64-little". Read e_machine
    # directly and require an executable or PIE in a supported ABI.
    with binary.open("rb") as source:
        header = source.read(20)
    if len(header) != 20 or header[:7] != b"\x7fELF\x02\x01\x01":
        raise ValueError("Expected a little-endian ELF64 executable")
    kind, machine = struct.unpack_from("<HH", header, 16)
    if kind not in (2, 3) or machine not in (62, 183):
        raise ValueError("Expected an x86-64 or AArch64 ELF executable")
    arm = machine == 183
    # GNU objdump -s emits 16 bytes per row in four groups of four.
    dump = lines("objdump", "-s", "-j", "xray_instr_map")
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
    entries = {}
    for index, (offset, function, flags) in enumerate(struct.iter_unpack("<qq16s", data)):
        pos = base + 32 * index
        pc = pos + offset
        kind = flags[0]
        owner = pos + 8 + function
        alignment = 4 if arm else 2
        if (pc % alignment or pc in entries or kind > 2 or owner % alignment or not 0 < owner <= pc
                or (not kind and pc - owner > (255 * 4 if arm else 260)) or flags[1:] != bytes([1, 2]) + bytes(13)):
            raise ValueError("Invalid or unsupported XRay v2 entry map")
        entries[pc] = (owner, ("entry", "return", "tail")[kind])

    owners = {owner for owner, _ in entries.values()}
    names = {}
    for row in lines("gcc-nm", "-n", "--defined-only", "-C"):
        fields = row.split(None, 2)
        if len(fields) == 3 and fields[1] in ("t", "T", "w", "W"):
            pc = int(fields[0], 16)
            if arm and fields[2].split(".", 1)[0] in ("$x", "$d"):
                continue  # AArch64 mapping symbols can alias a function start.
            if pc in owners:
                names.setdefault(pc, fields[2])
    if not names:
        raise ValueError("No XRay function symbols found. Use the original unstripped executable.")
    return {pc: (names[owner], kind) for pc, (owner, kind) in entries.items() if owner in names}


def check_build_id(stream, binary):
    size = stream.read(8)
    length = int.from_bytes(size, "little")
    if len(size) != 8 or not 1 <= length <= 64:
        raise ValueError("Invalid XRay build ID length")
    expected = stream.read(length)
    if len(expected) != length:
        raise ValueError("Truncated XRay build ID")
    notes = subprocess.run(["readelf", "-n", binary.resolve(strict=True)], text=True,
                           capture_output=True, env=dict(os.environ, LC_ALL="C"), errors="replace")
    ids = [row.split(":", 1)[1].strip() for row in notes.stdout.splitlines()
           if row.strip().startswith("Build ID:")]
    if notes.returncode or ids != [expected.hex()]:
        raise ValueError("XRay build ID mismatch. Use the matching unstripped executable.")


def entry_events(stream, names, binary=None):
    # The version header cannot be confused with a valid Linux TID.
    prefix = stream.read(8)
    if prefix == b"RXELF001":
        if binary is None:
            raise ValueError("An executable is required to verify the XRay build ID")
        check_build_id(stream, binary)
        prefix = stream.read(8)
    timed = prefix == b"RXTIME01"
    record = struct.Struct("<4Q" if timed else "<2Q")
    data = stream.read(record.size) if timed else prefix + stream.read(8)
    index = 0
    while data:
        if len(data) != record.size:
            raise ValueError("Truncated XRay entry record")
        tid, pc, *metadata = record.unpack(data)
        if not tid or tid > 0x7fffffff:
            raise ValueError("Invalid XRay thread ID")
        if pc not in names:
            raise ValueError(f"Unknown XRay entry {pc:#x}. Use the matching unstripped executable.")
        name, kind = names[pc]
        args = {"sequence": index, "elf_pc": hex(pc)}
        if timed:
            pid, ns = metadata
            if not 0 < pid <= 0x7fffffff:
                raise ValueError("Invalid XRay process ID")
            args["monotonic_ns"] = ns
            category, ts = kind, ns / 1000
        else:
            category, pid, ts = kind + " (sequence only)", 0, index
        yield dict(name=name, cat=category, ph="i", s="t",
                   pid=pid, tid=tid, ts=ts, args=args)
        index += 1
        data = stream.read(record.size)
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
    parser.add_argument("--entries", type=Path, help="read compact or timed RUSTLE_XRAY_FILE entries")
    parser.add_argument("--elf", type=Path, help="matching unstripped executable for --entries")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- cargo +rustle test")
    args = parser.parse_args()
    if args.entries or args.elf:
        if not args.entries or not args.elf or args.command:
            parser.error("use --entries FILE and --elf EXECUTABLE without a command")
        try:
            names = entry_names(args.elf)
            with tempfile.TemporaryDirectory() as tmp:
                write_trace(lambda stream: entry_events(stream, names, args.elf), args.entries, Path(tmp), args.o)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        return

    from native_flags import collector_compiler, instrument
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
        subprocess.run([collector_compiler(command), "-fPIC", "-O2", "-c", Path(__file__).with_suffix(".c"),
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

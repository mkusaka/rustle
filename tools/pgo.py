"""Train or apply a native Rustle basic block profile on x86-64 GNU/Linux."""
import argparse
from collections import Counter
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile


def merge(folder, output):
    counts = Counter()
    for f in folder.glob("regions.*"):
        for hits, key, block in struct.iter_unpack("<QQQ", f.read_bytes()):
            counts[key, block] += hits
    if not any(counts.values()):
        raise ValueError("no Rustle profiles collected, run an instrumented workload")
    with output.open("xb") as out:
        out.write(b"RUSTPGO1")
        for (key, block), hits in sorted(counts.items()):
            out.write(struct.pack("<QQQ", key, block, min(hits, 2**64-1)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("generate", "use"))
    parser.add_argument("profile", type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    generate = args.mode == "generate"
    path = args.profile.absolute()
    if not args.command or (path.exists() if generate else not path.is_file()):
        parser.error("provide a fresh training path or existing input and a Cargo command")
    if os.environ.get("RUSTFLAGS"):
        parser.error("use CARGO_ENCODED_RUSTFLAGS for additional compiler flags")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        flags = ["-Zno-profiler-runtime"]
        env = dict(os.environ, CARGO_INCREMENTAL="0")
        if generate:
            collector = folder / "collector.o"
            subprocess.run(["gcc", "-DRUSTLE_PGO", "-fPIC", "-c",
                            Path(__file__).with_name("native-coverage.c"), "-o", collector],
                           check=True)
            flags.extend(["-Cprofile-generate", f"-Clink-arg={collector}"])
            env["RUSTLE_PGO_DIR"] = str(folder)
        else:
            # Invalidate Cargo's cached objects even on retraining in place.
            data = path.read_bytes()
            if not data.startswith(b"RUSTPGO1") or len(data) <= 8 or (len(data)-8) % 24:
                parser.error("expected a native RUSTPGO1 profile")
            flags.extend([f"-Cprofile-use={path}", "--cfg",
                          "rustle_pgo_" + hashlib.sha256(data).hexdigest()])
        if extra := env.get("CARGO_ENCODED_RUSTFLAGS"):
            flags.insert(0, extra)
        env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)
        if code := subprocess.call(args.command, env=env):
            raise SystemExit(code)
        if generate:
            merge(folder, path)


if __name__ == "__main__":
    main()

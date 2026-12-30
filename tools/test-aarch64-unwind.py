"""Check Windows ARM64 runtime function records without a Windows host."""
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

forward = runpy.run_path(str(Path(__file__).with_name("test-aarch64-va-forward.py")))


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    readobj, = (root / "lib/rustlib").glob("*/bin/llvm-readobj")
    objdump = readobj.with_name("llvm-objdump")
    source = forward["fixture"]() + b"""
#[unsafe(no_mangle)] pub extern "C" fn keep(
    first:u64, visitor:extern "C" fn(u64), value:u64
) -> u64 { visitor(value); first }
"""
    with tempfile.TemporaryDirectory() as cwd:
        for level in ("0", "3"):
            for engine in ("llvm", plugin):
                args = [compiler, "-Zcodegen-backend=" + engine,
                        "--target=aarch64-pc-windows-msvc", "-Cpanic=abort", "-Awarnings",
                        "-Cforce-unwind-tables=yes", "-Copt-level=" + level,
                        "--crate-type=lib", "--emit=obj", "-o", "probe.obj", "-"]
                if engine == "llvm":
                    args.insert(1, "-Zmerge-functions=disabled")
                subprocess.run(args, input=source, cwd=cwd, timeout=90, check=True)
                dump = subprocess.check_output([readobj, "-u", "-r", "probe.obj"],
                                               cwd=cwd, text=True, timeout=30)
                records = {}
                for entry in dump.split("RuntimeFunction {")[1:]:
                    name = re.search(r"Function: (\w+)", entry)[1]
                    if name in records:
                        raise AssertionError(f"duplicate record for {name}")
                    records[name] = entry
                names = ["keep"] + [f"send_{n}" for n in range(1, 11)]
                if missing := set(names) - records.keys():
                    raise AssertionError(f"missing ARM64 runtime functions: {sorted(missing)}")
                if engine == "llvm":
                    continue
                if dump.count("IMAGE_REL_ARM64_ADDR32NB") != 2 * len(records):
                    raise AssertionError("expected two image-relative relocations per record")
                asm = subprocess.check_output([objdump, "-d", "probe.obj"], cwd=cwd,
                                              text=True, timeout=30)
                for name in names:
                    record = records[name]
                    frame = 80 if name in names[1:8] else 16
                    code = asm.split(f"<{name}>:", 1)[1].split("\n\n", 1)[0]
                    instructions = re.findall(r"^\s*[0-9a-f]+:\s+[0-9a-f]{8}\s+(.+)$", code, re.M)
                    if int(re.search(r"FunctionLength: (\d+)", record)[1]) != 4 * len(instructions):
                        raise AssertionError(f"incorrect function length for {name}")
                    # Each unwind operation before 'end' consumes one
                    # instruction. The next instruction must be the ret.
                    scopes = re.findall(r"StartOffset: (\d+).*?Opcodes \[(.*?)\n\s*\]", record, re.S)
                    expected = [i for i, op in enumerate(instructions) if op.strip() == "ret"]
                    described = [int(start) + ops.count(";") - 1 for start, ops in scopes]
                    if not expected or described != expected:
                        raise AssertionError(f"incorrect epilogue offsets for {name}")
                    if f"stp x29, x30, [sp, #-{frame}]!" not in record:
                        raise AssertionError(f"wrong frame allocation for {name}")
                    if f"ldp x29, x30, [sp], #{frame}" not in record:
                        raise AssertionError(f"wrong frame restoration for {name}")
                print(f"Windows ARM64 verified {len(names)} unwind entries at opt-level {level}")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

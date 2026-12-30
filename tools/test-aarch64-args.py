"""Compare the location of a trailing C argument in real AArch64 calls."""
from pathlib import Path
import os
import platform
import re
import runpy
import subprocess
import sys
import tempfile

probe_code = runpy.run_path(str(Path(__file__).with_name("aarch64_probe.py")))["probe_code"]


compiler, backend = (Path(p).resolve(strict=True) for p in sys.argv[1:])
source = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
objdump = "objdump" if platform.machine() == "aarch64" else "aarch64-linux-gnu-objdump"


def trace(body):
    # Track register origins and stack slots in the straight-line integer
    # probes. A call consumes x0..x7 and the stack at the current SP.
    regs = {f"x{i}": f"x{i}" for i in range(31)}
    regs["sp"] = 0
    stack = {}
    for line in body.splitlines():
        insn = re.match(r"\s*[0-9a-f]+:\s*(\w+)\s*(.*)", line)
        if not insn:
            continue
        op, operands = insn.groups()
        args = re.findall(r"\b(?:[wx]\d+|sp|xzr)\b|#-?(?:0x[0-9a-f]+|[0-9]+)", operands.partition("//")[0])
        if op == "ret":
            return regs["x0"]
        if op in ("br", "blr"):
            if regs[args[0]] != "x1":
                raise AssertionError("wrong indirect callee")
            slots = [f"x{i}" for i in range(8) if regs[f"x{i}"] == "x0"]
            slots.extend(f"stack{off - regs['sp']}" for off, value in stack.items() if value == "x0")
            return slots
        if op == "mov":
            dst, src = args
            regs[dst.replace("w", "x")] = regs.get(src)
        elif op in ("sub", "add"):
            dst, src, n = args
            regs[dst] = regs[src] + int(n[1:], 0) * (1 if op == "add" else -1)
        elif op in ("ldr", "ldur", "str", "stur", "ldp", "stp"):
            count = 2 if op.endswith("p") else 1
            base = args[count]
            delta = int(args[-1][1:], 0) if args[-1].startswith("#") else 0
            addr = regs[base] + (0 if "]," in operands else delta)
            for i, name in enumerate(args[:count]):
                off = addr + 8 * i
                if op.startswith("ld"):
                    regs[name] = stack.get(off, f"stack{off}")
                else:
                    stack[off] = regs.get(name)
            if "!" in operands or "]," in operands:
                regs[base] += delta
        else:
            raise AssertionError(f"unrecognized instruction {op}")
    raise AssertionError("no return or indirect branch")


def compile_probe(target, kind, count, mode):
    args = ",".join(f"a{i}:u64" for i in range(count))
    values = ",".join(str(i + 1) for i in range(count))
    probe = source + f"""
#[repr(C)] pub struct Pair {{ a:u64, b:u64 }}
#[repr(C,align(16))] pub struct Aligned {{ a:u64, b:u64 }}
type Sink = extern "C" fn({args}, x:{kind}, y:u64) -> u64;
#[unsafe(no_mangle)] pub extern "C" fn incoming({args}, x:{kind}, y:u64) -> u64 {{ y }}
#[unsafe(no_mangle)] pub extern "C" fn outgoing(y:u64, sink:Sink, x:{kind}) -> u64 {{
    sink({values}, x, y)
}}
""".encode()
    cmd = [compiler, "--target", target, "--crate-type=lib", "-Awarnings", "-O",
           "--emit=obj", "-o", "probe.o", "-Zcodegen-backend=" + mode, "-"]
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(cmd, cwd=cwd, env=dict(os.environ, RUSTC_BOOTSTRAP="1"),
                                input=probe, capture_output=True, timeout=60)
        if result.returncode:
            raise AssertionError("probe compilation failed")
        code = probe_code(Path(cwd, "probe.o").read_bytes(), 0x10000, ("incoming", "outgoing"))
        bodies = {}
        for name in ("incoming", "outgoing"):
            Path(cwd, name).write_bytes(code[name])
            bodies[name] = subprocess.check_output(
                [objdump, "-D", "-b", "binary", "-m", "aarch64", "--no-show-raw-insn", name],
                cwd=cwd, text=True, timeout=30)
    incoming = trace(bodies["incoming"])
    outgoing = trace(bodies["outgoing"])
    if incoming not in outgoing:
        raise AssertionError(f"incoming {incoming} disagrees with outgoing {outgoing}")
    return incoming


for target in ("aarch64-unknown-linux-gnu", "aarch64-apple-darwin", "aarch64-pc-windows-msvc"):
    for kind in ("Pair", "Aligned", "u128"):
        for count in (5, 7, 8):
            ctx = f"{target} {kind} after {count} integers"
            try:
                control = compile_probe(target, kind, count, "llvm")
                actual = compile_probe(target, kind, count, str(backend))
            except AssertionError as exc:
                raise SystemExit(f"{ctx}: {exc}") from None
            if control != actual or (count == 7 and actual != "stack16"):
                raise SystemExit(f"{ctx}: LLVM {control}, Rustle {actual}")

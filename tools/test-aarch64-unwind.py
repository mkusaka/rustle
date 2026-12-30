"""Check Windows ARM64 runtime function records without a Windows host."""
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

forward = runpy.run_path(str(Path(__file__).with_name("test-aarch64-va-forward.py")))


def verify_steps(code, prologue, scope):
    """Compare each executed frame instruction with the decoded unwind state."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    import unicorn.arm64_const as regs

    base, top = 0x10000, 0x90000
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(base, top - base)
    words = re.findall(r"^\s*[0-9a-f]+:\s+([0-9a-f]{8})\s+", code, re.M)
    cpu.mem_write(base, b"".join(int(w, 16).to_bytes(4, "little") for w in words))
    cpu.reg_write(regs.UC_ARM64_REG_SP, top)
    saved = {r: getattr(regs, f"UC_ARM64_REG_X{r}") for r in range(19, 31)}
    initial = {r: 0x1234567800000000 + r for r in saved}
    for r, reg in saved.items():
        cpu.reg_write(reg, initial[r])

    def check(ops):
        sp = cpu.reg_read(regs.UC_ARM64_REG_SP)
        values = {r: cpu.reg_read(reg) for r, reg in saved.items()}
        for op in ops:
            if op == "nop":
                continue
            if op == "mov fp, sp":
                sp = values[29]
            elif alloc := re.fullmatch(r"(?:add|sub) sp, #(\d+)", op):
                sp += int(alloc[1])
            elif pair := re.fullmatch(r"(?:stp|ldp) x(\d+), x(\d+), \[sp(?:\])?, #-?(\d+)(?:\]!)?", op):
                for i in (1, 2):
                    data = cpu.mem_read(sp + (i - 1) * 8, 8)
                    values[int(pair[i])] = int.from_bytes(data, "little")
                sp += int(pair[3])
            else:
                raise AssertionError(f"unexpected unwind opcode {op}")
        if sp != top or initial != values:
            raise AssertionError(f"failed to restore frame at {cpu.reg_read(regs.UC_ARM64_REG_PC):#x}")

    ops = re.findall(r"; (.*)", prologue)[:-1]
    pc = base
    for _ in range(1024):
        step = (pc - base) // 4
        check(ops[len(ops) - step:])
        if step == len(ops):
            break
        cpu.emu_start(pc, top, count=1)
        pc = cpu.reg_read(regs.UC_ARM64_REG_PC)
    else:
        raise AssertionError("unterminated stack probe")

    start, epilogue = scope
    ops = re.findall(r"; (.*)", epilogue)[:-1]
    # Model the body clobbering all registers that it saved.
    for r in re.findall(r"ldp x(\d+), x(\d+)", epilogue):
        for n in r:
            if int(n) != 29:
                cpu.reg_write(saved[int(n)], 0)
    for step in range(len(ops) + 1):
        check(ops[step:])
        if step < len(ops):
            cpu.emu_start(base + 4 * (int(start) + step), top, count=1)


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    readobj, = (root / "lib/rustlib").glob("*/bin/llvm-readobj")
    objdump = readobj.with_name("llvm-objdump")
    source = forward["fixture"]() + b"""
#[unsafe(no_mangle)] pub extern "C" fn keep(
    first:u64, visitor:extern "C" fn(u64), value:u64
) -> u64 { visitor(value); first }
"""
    sizes = (512, 4080, 4096, 4112, 8192, 12272, 16400, 32768, 65808, 131104)
    for size in sizes:
        source += f"""
#[unsafe(no_mangle)] pub extern "C" fn large_{size}(
    visit:extern "C" fn(*mut [u8;{size}])
) {{
    let mut buf = [0u8; {size}];
    visit(&raw mut buf)
}}
""".encode()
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
                names += [f"large_{size}" for size in sizes]
                if missing := set(names) - records.keys():
                    raise AssertionError(f"missing ARM64 runtime functions: {sorted(missing)}")
                if engine == "llvm":
                    continue
                if dump.count("IMAGE_REL_ARM64_ADDR32NB") != 2 * len(records):
                    raise AssertionError("expected two image-relative relocations per record")
                asm = subprocess.check_output([objdump, "-d", "--disassemble-zeroes", "probe.obj"], cwd=cwd,
                                              text=True, timeout=30)
                for name in names:
                    record = records[name]
                    frame = 80 if name in names[1:8] else 16
                    code = asm.split(f"<{name}>:", 1)[1].split("\n\n", 1)[0]
                    instructions = re.findall(r"^\s*[0-9a-f]+:\s+[0-9a-f]{8}\s+(.+)$", code, re.M)
                    if int(re.search(r"FunctionLength: (\d+)", record)[1]) != 4 * len(instructions):
                        raise AssertionError(f"incorrect function length for {name}")
                    prologue = re.search(r"Prologue \[(.*?)\n\s*\]", record, re.S)[1]
                    if name.startswith("large_"):
                        # The final stack allocation ends the prologue. Account
                        # for page probes and scratch-register loads as well.
                        alloc = max(i for i, op in enumerate(instructions)
                                    if re.match(r"sub\s+sp, sp,", op))
                        if prologue.count(";") - 1 != alloc + 1:
                            raise AssertionError(f"incorrect prologue span for {name}")
                    # Each unwind operation before 'end' consumes one
                    # instruction. The next instruction must be the ret.
                    scopes = re.findall(r"StartOffset: (\d+).*?Opcodes \[(.*?)\n\s*\]", record, re.S)
                    for scope in scopes:
                        verify_steps(code, prologue, scope)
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

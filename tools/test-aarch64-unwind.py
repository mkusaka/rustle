"""Check Windows ARM64 runtime function records without a Windows host."""
from pathlib import Path
from struct import unpack_from
import runpy
import subprocess
import sys
import tempfile

coff_parts = runpy.run_path(str(Path(__file__).with_name("aarch64_probe.py")))["coff_parts"]


forward = runpy.run_path(str(Path(__file__).with_name("test-aarch64-va-forward.py")))


def unwind_ops(data, start):
    """Decode the subset of Windows ARM64 unwind bytecode used in these frames."""
    ops = []
    while start < len(data):
        op = data[start]
        start += 1
        if op == 0xe4:  # end
            return ops
        if op == 0xe3:
            ops.append(("nop",))
        elif op == 0xe1:
            ops.append(("fp",))
        elif op < 0x20:
            ops.append(("alloc", op * 16))
        elif 0xc0 <= op < 0xc8:
            ops.append(("alloc", ((op & 7) * 256 + data[start]) * 16))
            start += 1
        elif op == 0xe0:
            ops.append(("alloc", int.from_bytes(data[start:start+3], "big") * 16))
            start += 3
        elif 0x80 <= op < 0xc0:
            ops.append(("pair", 29, ((op & 63) + 1) * 8))
        elif 0xcc <= op < 0xd0:
            pair = ((op & 3) << 8) | data[start]
            start += 1
            ops.append(("pair", 19 + (pair >> 6), ((pair & 63) + 1) * 8))
        else:
            raise AssertionError(f"unexpected unwind opcode {op:#x}")
    raise AssertionError("missing unwind terminator")


def xdata(data, offset):
    header, = unpack_from("<I", data, offset)
    length, count, words = header & 0x3ffff, (header >> 22) & 31, header >> 27
    if header & 0x3c0000:
        raise AssertionError("expected ordinary explicit ARM64 unwind scopes")
    offset += 4
    if not count and not words:
        count, words = unpack_from("<HB", data, offset)
        offset += 4
    entries = unpack_from(f"<{count}I", data, offset)
    offset += 4 * count
    codes = data[offset:offset + words * 4]
    if len(codes) != words * 4:
        raise AssertionError("truncated .xdata")
    scopes = [(item & 0x3ffff, unwind_ops(codes, item >> 22)) for item in entries]
    return length, unwind_ops(codes, 0), scopes


def records(data, stock):
    sections, symbols = coff_parts(data)
    functions = {(index, pos): name for name, index, pos, storage in symbols.values() if storage == 2}
    out = {}
    for section, _, body, sites in sections.values():
        if section != ".pdata":
            continue
        # IMAGE_REL_ARM64_ADDR32NB gives image-relative addresses. Stock
        # objects can use compact records with only one relocation.
        refs = {at: symbols[sym] for at, sym, kind in sites if kind == 2}
        if not stock and (len(refs) != len(sites) or len(refs) * 4 != len(body)):
            raise AssertionError("expected two image-relative relocations per record")
        for pos in range(0, len(body), 8):
            start, extra = unpack_from("<II", body, pos)
            _, index, base, _ = refs[pos]
            start += base
            name = functions[index, start]
            if name in out:
                raise AssertionError(f"duplicate record for {name}")
            if stock:
                out[name] = None
                continue
            _, unwind, offset, _ = refs[pos+4]
            if sections[unwind][0] != ".xdata":
                raise AssertionError("missing .xdata reference")
            length, prologue, scopes = xdata(sections[unwind][2], offset + extra)
            text = sections[index][2]
            end = min((at for i, at in functions if i == index and at > start), default=len(text))
            if end - start != length * 4:
                raise AssertionError(f"incorrect function length for {name}")
            out[name] = text[start:end], prologue, scopes
    return out


def verify_steps(code, prologue, scope):
    """Compare each executed frame instruction with the decoded unwind state."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    import unicorn.arm64_const as regs

    base, top = 0x10000, 0x90000
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(base, top - base)
    cpu.mem_write(base, code)
    cpu.reg_write(regs.UC_ARM64_REG_SP, top)
    saved = {r: getattr(regs, f"UC_ARM64_REG_X{r}") for r in range(19, 31)}
    initial = {r: 0x1234567800000000 + r for r in saved}
    for r, reg in saved.items():
        cpu.reg_write(reg, initial[r])

    def check(ops):
        sp = cpu.reg_read(regs.UC_ARM64_REG_SP)
        values = {r: cpu.reg_read(reg) for r, reg in saved.items()}
        for op in ops:
            if op[0] == "nop":
                continue
            if op[0] == "fp":
                sp = values[29]
            elif op[0] == "alloc":
                sp += op[1]
            elif op[0] == "pair":
                reg, size = op[1:]
                values[reg], values[reg+1] = unpack_from("<QQ", cpu.mem_read(sp, 16))
                sp += size
            else:
                raise AssertionError(f"unexpected unwind opcode {op}")
        if sp != top or initial != values:
            raise AssertionError(f"failed to restore frame at {cpu.reg_read(regs.UC_ARM64_REG_PC):#x}")

    ops = prologue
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

    start, ops = scope
    for op in ops:
        if op[0] == "pair":
            for n in (op[1], op[1]+1):
                if n != 29:
                    cpu.reg_write(saved[n], 0)
    for step in range(len(ops) + 1):
        check(ops[step:])
        if step < len(ops):
            cpu.emu_start(base + 4 * (int(start) + step), top, count=1)


def main(compiler, plugin):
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
                frames = records(Path(cwd, "probe.obj").read_bytes(), engine == "llvm")
                names = ["keep"] + [f"send_{n}" for n in range(1, 11)]
                names += [f"large_{size}" for size in sizes]
                if missing := set(names) - frames.keys():
                    raise AssertionError(f"missing ARM64 runtime functions: {sorted(missing)}")
                if engine == "llvm":
                    continue
                for name in names:
                    code, prologue, scopes = frames[name]
                    frame = 80 if name in names[1:8] else 16
                    instructions = unpack_from(f"<{len(code)//4}I", code)
                    if name.startswith("large_"):
                        # SUB SP, SP, #imm or SUB SP, SP, Xm (extended register).
                        alloc = max(i for i, op in enumerate(instructions)
                                    if op & 0xff8003ff == 0xd10003ff or op & 0xffe003ff == 0xcb2003ff)
                        if len(prologue) != alloc + 1:
                            raise AssertionError(f"incorrect prologue span for {name}")
                    if ("pair", 29, frame) not in prologue:
                        raise AssertionError(f"wrong frame allocation for {name}")
                    for scope in scopes:
                        if ("pair", 29, frame) not in scope[1]:
                            raise AssertionError(f"wrong frame restoration for {name}")
                        verify_steps(code, prologue, scope)
                    expected = [i for i, word in enumerate(instructions) if word == 0xd65f03c0]
                    described = [start + len(ops) for start, ops in scopes]
                    if not expected or described != expected:
                        raise AssertionError(f"incorrect epilogue offsets for {name}")
                print(f"Windows ARM64 verified {len(names)} unwind entries at opt-level {level}")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

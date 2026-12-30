"""Exercise LLVM/Rustle x86-64 aggregate calls and returns under Unicorn."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import re
from unicorn import Uc, UC_ARCH_X86, UC_MODE_64
from unicorn.x86_const import (UC_X86_REG_RSP, UC_X86_REG_RIP, UC_X86_REG_RCX,
                              UC_X86_REG_RDI, UC_X86_REG_RSI, UC_X86_REG_RDX,
                              UC_X86_REG_RAX, UC_X86_REG_XMM0, UC_X86_REG_XMM1,
                              UC_X86_REG_XMM2, UC_X86_REG_XMM3)

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
GOT, MEMCPY, MEMSET = 0x31000, 0x32000, 0x33000
SEND, READ, END, STACK = 0x10000, 0x20000, 0x30000, 0x5fff8
VALUE = 0x76543210deadbeef
LOW, HIGH = 0xfff8000023456789, 0x7ff8000012345678


def fixture(align, reduced=False):
    src = [SOURCE.decode()]
    cases = []
    for ty, members in (("Dual", "ff"), ("Mixed", "gf"), ("Reverse", "fg"),
                        ("Pair", "gg"), ("Triple", "fgf"), ("Quad", "ffgg")):
        fields = [("u64", "word", VALUE) if m=="g" else ("f64","low",LOW) if i==0 else ("f64","high",HIGH)
                  for i,m in enumerate(members)]
        decl = ",".join(f"a{i}:{t}" for i,(t,_,_) in enumerate(fields))
        val = ",".join(f"a{i}:{v}" for i,(_,v,_) in enumerate(fields))
        repr_c = f"C,align({align})" if align else "C"
        src.append(f"#[repr({repr_c})] pub struct {ty} {{ {decl} }}")
        for gp, fp in ((0,0), (3,2), (5,7), (6,7), (7,8), (7,9), (8,9)):
            if reduced and (ty not in ("Dual", "Mixed", "Quad") or gp not in (0, 5, 7)):
                continue
            key = f"{ty}_{gp}_{fp}"
            args = [f"g{i}:u64" for i in range(gp)] + [f"f{i}:f64" for i in range(fp)]
            sig = ",".join(args + [f"item:{ty}", "last:u64", "tail:f64"])
            call = ",".join(["word"]*gp + ["low"]*fp + [f"{ty}{{{val}}}", "word", "high"])
            src.append(f'#[unsafe(no_mangle)] pub extern "C" fn read_{key}({sig})->{ty}{{item}}')
            for i,(t,_,expected) in enumerate(fields):
                src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn send_{key}_{i}(
    sink:extern "C" fn({sig})->{ty}, word:u64,low:f64,high:f64
) -> {t} {{sink({call}).a{i}}}
""")
                cases.append((f"send_{key}_{i}", f"read_{key}", t, expected))
            for field,t,expected in (("tail", "f64", HIGH), ("last","u64",VALUE)):
                src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn send_{key}_{field}(
    sink:extern "C" fn({sig})->{t}, word:u64,low:f64,high:f64
) -> {t} {{sink({call})}}
#[unsafe(no_mangle)] pub extern "C" fn read_{key}_{field}({sig})->{t}{{{field}}}
""")
                cases.append((f"send_{key}_{field}", f"read_{key}_{field}", t, expected))
    return "\n".join(src).encode(), cases


def compile_code(compiler, objdump, target, engine, source, *, win_copies=None):
    cmd = [compiler, "-Zcodegen-backend=" + engine, "--target", target, "-Cpanic=abort",
           "--crate-type=lib", "-O", "-Awarnings", "--emit=obj", "-o", "abi.o", "-"]
    if engine == "llvm":
        cmd.insert(1, "-Zmerge-functions=disabled")
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(cmd, cwd=cwd, input=source, capture_output=True, timeout=90)
        if result.returncode:
            raise RuntimeError(f"compilation failed for {target}")
        disassembly = subprocess.check_output(
            [objdump, "-dr", "--show-all-symbols", "--disassemble-zeroes", "abi.o"],
            cwd=cwd, text=True, timeout=30)
    code = {}
    branches = []
    active = None
    for line in disassembly.splitlines():
        if line.startswith("Disassembly of section"):
            active = None
            continue
        label = re.fullmatch(r"([0-9a-f]+) <_?((?:read|send)_\w+(?:@@\d+)?|\.Lfn[0-9a-f]+|__rustle_winvec_[0-9a-f]+)>:", line)
        if label:
            address, name = label.groups()
            if name in code:
                raise AssertionError("duplicate probe symbol")
            active = code[name] = bytearray()
            start = int(address, 16)
            continue
        if active is None or not line.strip() or re.fullmatch(r"[0-9a-f]+ <[^>]+>:", line):
            continue
        branch = re.fullmatch(r"\s*([0-9a-f]+):\s+(?:X86_64_RELOC_BRANCH\s+_|IMAGE_REL_AMD64_REL32\s+)(\.Lfn[0-9a-f]+|__rustle_winvec_[0-9a-f]+)", line)
        if not branch:
            branch = re.fullmatch(r"\s*([0-9a-f]+):\s+R_X86_64_PLT32\s+(\.Lfn[0-9a-f]+)-0x4", line)
        if branch:
            offset = int(branch[1],16) - start
            if not 0 < offset <= len(active)-4 or active[offset:offset+4] != bytes(4):
                raise AssertionError("unexpected local branch displacement")
            branches.append((name, offset, branch[2]))
            continue
        if win_copies is not None:
            reloc = re.fullmatch(r"\s*([0-9a-f]+):\s+IMAGE_REL_AMD64_REL32\s+\.refptr\.memcpy", line)
            if reloc:
                offset = int(reloc[1], 16) - start
                if offset <= 0 or offset != len(active) - 4 or active[offset:] != bytes(4):
                    raise AssertionError("unexpected COFF memcpy pointer displacement")
                win_copies.setdefault(name, []).append(offset)
                continue
        relocation = re.fullmatch(
            r"\s*([0-9a-f]+):\s+(?:R_X86_64_GOTPCREL\s+(memcpy|memset)-0x4|X86_64_RELOC_GOT\s+_(memcpy|memset)@GOTPCREL)", line)
        if relocation:
            offset = int(relocation[1],16) - start
            if not 0 <= offset <= len(active)-4 or active[offset:offset+4] != bytes(4):
                raise AssertionError("unexpected GOT addend")
            pc = (SEND if name.startswith("send_") else READ) + offset + 4
            got = GOT + (8 if "memset" in relocation.groups() else 0)
            active[offset:offset+4] = (got - pc).to_bytes(4, "little", signed=True)
            continue
        word = re.match(r"\s*([0-9a-f]+):\s+((?:[0-9a-f]{2}\s+)+)", line)
        if not word or int(word[1], 16) != start + len(active):
            raise AssertionError(f"relocation or noncontiguous code in {name}: {line}")
        active.extend(bytes.fromhex(word[2]))
    for name, offset, dest in branches:
        # Place the local, relocation-free adapter immediately after the caller.
        body = code[name]
        body[offset:offset+4] = (len(body) - offset - 4).to_bytes(4, "little", signed=True)
        if win_copies is not None and dest in win_copies:
            win_copies.setdefault(name, []).extend(len(body) + pos for pos in win_copies[dest])
        body.extend(code[dest])
    if not code or any(not 0 < len(body) < READ-SEND for body in code.values()):
        raise AssertionError("invalid probe size")
    return code


def execute(caller, callee, result, windows, align):
    cpu = Uc(UC_ARCH_X86, UC_MODE_64)
    cpu.mem_map(SEND, 0x60000)
    cpu.mem_write(SEND, bytes(caller))
    cpu.mem_write(READ, bytes(callee))
    cpu.mem_write(STACK, END.to_bytes(8, "little"))
    cpu.mem_write(GOT, MEMCPY.to_bytes(8, "little"))
    cpu.mem_write(GOT+8, MEMSET.to_bytes(8, "little"))
    # SysV memset: preserve dst, broadcast sil, return dst.
    cpu.mem_write(MEMSET, bytes.fromhex("4989f889f04889d1f3aa4c89c0c3"))
    # SysV memcpy: mov rax,rdi; mov rcx,rdx; rep movsb; ret.
    cpu.mem_write(MEMCPY, bytes.fromhex("4889f84889d1f3a4c3"))
    cpu.reg_write(UC_X86_REG_RSP, STACK)
    regs = (UC_X86_REG_RCX, UC_X86_REG_RDX, UC_X86_REG_XMM2, UC_X86_REG_XMM3) if windows else (
        UC_X86_REG_RDI, UC_X86_REG_RSI, UC_X86_REG_XMM0, UC_X86_REG_XMM1)
    for reg,bits in zip(regs, (READ,VALUE,LOW,HIGH)):
        cpu.reg_write(reg, bits)
    cpu.emu_start(SEND, READ, count=50000)
    if cpu.reg_read(UC_X86_REG_RIP) != READ:
        raise AssertionError("missing C call")
    boundary = 16 if windows else max(16, align)
    if (cpu.reg_read(UC_X86_REG_RSP) + 8) % boundary:
        raise AssertionError("misaligned arguments on callee entry")
    cpu.emu_start(READ, END, count=50000)
    if cpu.reg_read(UC_X86_REG_RIP) != END or cpu.reg_read(UC_X86_REG_RSP) != STACK+8:
        raise AssertionError("C call did not restore the stack and return")
    reg = UC_X86_REG_RAX if result=="u64" else UC_X86_REG_XMM0
    return cpu.reg_read(reg) & 0xffffffffffffffff


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    extras = ("x86_64-unknown-freebsd", "x86_64-unknown-netbsd", "x86_64-unknown-openbsd",
              "x86_64-unknown-illumos", "x86_64-unknown-dragonfly", "x86_64-pc-solaris",
              "x86_64-linux-android", "x86_64-unknown-fuchsia", "x86_64-unknown-redox",
              "x86_64-unknown-haiku", "x86_64-unknown-hurd-gnu")
    for target in (*extras, "x86_64-unknown-linux-gnu", "x86_64-pc-windows-msvc", "x86_64-apple-darwin"):
        count = 0
        alignments = (16, 32) if target in extras else (0, 16)
        if "windows" in target:
            alignments += (32,)
        if "apple" in target:
            alignments += (32, 64)
        for align in alignments:
            source, cases = fixture(align, target in extras)
            stock = compile_code(compiler, objdump, target, "llvm", source)
            rustle = compile_code(compiler, objdump, target, plugin, source)
            for label, sender, receiver in (("control",stock,stock),("send",rustle,stock),("receive",stock,rustle)):
                for send, recv, result, expected in cases:
                    actual = execute(sender[send], receiver[recv], result, "windows" in target, align)
                    if actual != expected:
                        raise AssertionError((target, label, align, send, hex(actual), hex(expected)))
                    count += 1
        print(f"{target} passed {count} aggregate calls including LLVM controls")

    # A variadic caller places the count of XMM arguments in AL, including
    # calls where the adapter gets its private target on the stack.
    src = [SOURCE.decode()]
    counts = {}
    for gp in range(1, 8):
        for fp in (0, 1, 7, 8, 9):
            key = f"send_var_{gp}_{fp}"
            args = ",".join(["word"] * gp + ["low"] * fp)
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {key}(
    sink:unsafe extern "C" fn(u64,...)->u64, word:u64,low:f64,high:f64
) -> u64 {{unsafe {{ sink({args}) }} }}
""")
            counts[key] = min(fp, 8)
    for engine in ("llvm", plugin):
        code = compile_code(compiler, objdump, "x86_64-apple-darwin", engine, "\n".join(src).encode())
        for key, expected in counts.items():
            # movzx eax,al; ret
            if execute(code[key], bytes.fromhex("0fb6c0c3"), "u64", False, 16) != expected:
                raise AssertionError(f"wrong variadic vector-register count for {key}")
    print(f"Darwin passed {len(counts)} variadic calls and matching controls")


    # Check the page-probing loop with a naturally page-sized value.
    page = SOURCE + b"""
#[repr(C,align(4096))] pub struct Page { a:u64, b:u64 }
#[unsafe(no_mangle)] pub extern "C" fn send_page(sink:extern "C" fn(Page)->u64,word:u64)->u64 {
    sink(Page{a:word,b:word})
}
"""
    code = compile_code(compiler, objdump, "x86_64-apple-darwin", plugin, page)
    # mov rax,[rsp+8]; ret
    if execute(code["send_page"], bytes.fromhex("488b442408c3"), "u64", False, 4096) != VALUE:
        raise AssertionError("wrong page-aligned stack argument")
    cmd = [compiler, "-Zcodegen-backend="+plugin, "--target", "x86_64-apple-darwin",
           "--crate-type=lib", "-Cpanic=unwind", "-O", "-Awarnings", "--emit=obj", "-o", "probe.o", "-"]
    with tempfile.TemporaryDirectory() as cwd:
        source = page.replace(b'extern "C"', b'extern "C-unwind"')
        result = subprocess.run(cmd, cwd=cwd, input=source, capture_output=True, timeout=90)
        if not result.returncode or b"unwinding through a realigned Darwin" not in result.stderr:
            raise AssertionError("missing Darwin unwinding diagnostic")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

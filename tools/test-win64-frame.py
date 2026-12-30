"""Unwind suspended Win64 calls through the linked PE's actual .pdata records."""
import os
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_X86, UC_MODE_64, UC_HOOK_CODE
from unicorn import x86_const as x86

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
BASE, SINK, STACK = 0x10000, 0x38000, 0x1feff8
INT = [getattr(x86, "UC_X86_REG_" + name) for name in
       "RAX RCX RDX RBX RSP RBP RSI RDI R8 R9 R10 R11 R12 R13 R14 R15".split()]
XMM = [getattr(x86, f"UC_X86_REG_XMM{i}") for i in range(16)]
NONVOL = INT[3:4] + INT[5:8] + INT[12:] + XMM[6:]


def fixture():
    src = ["#![feature(repr_simd,abi_vectorcall)]", SOURCE.decode(), '#[lang = "drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}', "#[unsafe(no_mangle)] pub static mut _fltused: i32 = 0;"]
    for ty in ("u64", "f64"):
        for count in (0, 5, 12, 18, 28, 30, 64, 300, 480, 508, 600, 1050):
            signature = ",".join(["u64"] * count)
            args = ",".join(["n"] * count)
            src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn read_{ty}_{count}(
    sink: extern "C" fn({signature}), keep:{ty}, n:u64
) -> {ty} {{ sink({args}); keep }}
""")
    for abi in ("win64", "sysv64"):
        for count in (0, 64, 600):
            params = ",".join(["u64"] * count)
            args = ",".join(["n"] * count)
            src.append(f"""
#[unsafe(no_mangle)] pub extern "{abi}" fn read_{abi}_{count}(
    sink: extern "C" fn({params}), keep:u64, n:u64
) -> u64 {{ sink({args}); keep }}
""")
    for ty, size in (("u64", 540000), ("f64", 1100000)):
        src.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn read_big_{ty}(
    sink:extern "C" fn(*mut [u8; {size}]), keep:{ty}
) -> {ty} {{
    let mut data = [0u8; {size}];
    sink(&mut data);
    keep
}}
""")
    src.append("""
#[repr(C)] pub struct Mixed { pub n0:u64,pub n1:u64,pub n2:u64,pub f0:f64,pub f1:f64 }
#[unsafe(no_mangle)] pub extern "C" fn read_both(
    sink:extern "C" fn(), n0:u64,f0:f64,n1:u64,f1:f64,n2:u64
)->Mixed {
    sink();Mixed{n0,n1,n2,f0,f1}
}
""")
    for width, feature in ((32, "avx"), (64, "avx512f")):
        src.append(f"""
#[repr(simd)] pub struct V{width}([u8;{width}]);
#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]
#[unsafe(link_section=".vcode$enter")]
pub unsafe extern "vectorcall" fn enter{width}(x:V{width}, keep:u64) -> u64 {{ keep }}
#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]
pub unsafe extern "C" fn send{width}(sink:unsafe extern "C" fn()->V{width}, out:*mut V{width}) {{
    unsafe {{ *out = sink() }}
}}
""")
    src.append(f"""
#[unsafe(no_mangle)] #[target_feature(enable="avx")]
pub unsafe extern "vectorcall" fn enterbig(x:V32, {"_:u64,"*600}) {{}}
#[unsafe(no_mangle)] #[target_feature(enable="avx")]
pub unsafe extern "C" fn sendbig(sink:unsafe extern "C" fn({"u64,"*600})->V32, n:u64, out:*mut V32) {{
    unsafe {{ *out = sink({"n,"*600}) }}
}}
""")
    return "\n".join(src).encode()


def image(data):
    pe, = struct.unpack_from("<I", data, 0x3c)
    count, = struct.unpack_from("<H", data, pe + 6)
    optional, = struct.unpack_from("<H", data, pe + 20)
    out = bytearray(SINK - BASE)
    preferred, = struct.unpack_from("<Q", data, pe + 24 + 24)
    records = []
    for i in range(count):
        at = pe + 24 + optional + 40 * i
        name, size, rva, _, offset = struct.unpack_from("<8sIIII", data, at)
        if rva + size > len(out):
            raise AssertionError("PE probe too large")
        out[rva:rva+size] = data[offset:offset+size]
        if name.rstrip(b"\0") == b".pdata":
            records = list(struct.iter_unpack("<III", out[rva:rva+size]))
    return out, records, preferred


def check_return(cpu, dll, fixed, limit, before, load):
    # Step the actual return path. Once RSP has advanced, slots below it
    # are volatile. The unwinder must be able to finish using just the
    # remaining pops and RET, without consulting the old save area.
    cpu.emu_start(SINK, SINK + 16, count=1)
    for _ in range(128):
        pc = cpu.reg_read(x86.UC_X86_REG_RIP)
        if pc == SINK + 16:
            return
        sp = cpu.reg_read(x86.UC_X86_REG_RSP)
        if sp > fixed:
            tail = dll[pc - BASE:limit]
            registers = {reg: cpu.reg_read(reg) for reg in before}
            while tail and tail[0] != 0xc3:
                high = tail[0] == 0x41
                if high:
                    tail = tail[1:]
                if not tail or not 0x58 <= tail[0] <= 0x5f:
                    raise AssertionError(f"invalid Win64 epilogue after releasing frame: {tail.hex()}")
                reg = INT[tail[0] - 0x58 + 8 * high]
                registers[reg] = load(sp)
                sp += 8
                tail = tail[1:]
            if not tail or sp != STACK or registers != before or load(sp) != SINK + 16:
                raise AssertionError("Win64 epilogue did not recover caller at instruction boundary")
        cpu.emu_start(pc, SINK + 16, count=1)
    raise AssertionError("callee did not return")


def check(dll, records, rva, rustle, name, probe):
    hidden = name == "read_both"
    sysv = name.startswith("read_sysv64_")
    observations = []
    def record(uc, _address, _size, _user):
        observations.append((uc.reg_read(x86.UC_X86_REG_RAX), uc.reg_read(x86.UC_X86_REG_RSP) + 8))

    cpu = Uc(UC_ARCH_X86, UC_MODE_64)
    cpu.mem_map(BASE, 0x200000 - BASE)
    cpu.mem_write(BASE, bytes(dll))
    cpu.mem_write(STACK, (SINK + 16).to_bytes(8, "little"))
    cpu.mem_write(SINK, b"\xc3")
    cpu.reg_write(x86.UC_X86_REG_RSP, STACK)
    # Mixed returns through a hidden pointer in RCX, moving sink to RDX.
    cpu.reg_write(x86.UC_X86_REG_RCX, SINK if not hidden else SINK + 0x100)
    cpu.reg_write(x86.UC_X86_REG_RDX, SINK)
    before = {}
    for reg in NONVOL:
        bits = reg | 0x123456789abcd000
        if reg in XMM:
            bits |= 0xabcdef1234567890 << 64
        cpu.reg_write(reg, bits)
        before[reg] = bits
    if sysv:
        cpu.reg_write(x86.UC_X86_REG_RDI, SINK)
        before = {reg: before[reg] for reg in [INT[3], INT[5], *INT[12:]]}
    cpu.hook_add(UC_HOOK_CODE, record, begin=BASE + probe, end=BASE + probe)
    cpu.emu_start(BASE + rva, SINK, count=0x200000)
    if cpu.reg_read(x86.UC_X86_REG_RIP) != SINK:
        raise AssertionError("probe did not call sink")
    def load(address, size=8):
        return int.from_bytes(cpu.mem_read(address, size), "little")
    sp = cpu.reg_read(x86.UC_X86_REG_RSP)
    pc = load(sp) - BASE
    sp += 8
    if observations:
        [(amount, top)] = observations
        if top - sp != amount or amount < 4096:
            raise AssertionError(f"{name} probed {amount} bytes for a {top - sp} byte allocation")
    elif name.startswith("read_big_") or name.endswith(("_600", "_1050")):
        raise AssertionError(f"{name} skipped stack probe")
    [(start, limit, meta)] = [r for r in records if r[0] <= pc < r[1]]
    assert start == rva
    version, prolog, nodes, fp = dll[meta:meta+4]
    assert version == 1 and pc >= start + prolog
    restored = {reg: cpu.reg_read(reg) for reg in before}
    fixed = restored[INT[fp & 15]] - (fp & 0xf0) if fp else sp
    cursor = meta + 4
    end = cursor + nodes * 2
    allocation = 0
    while cursor < end:
        offset, op = dll[cursor:cursor+2]
        assert offset <= prolog
        cursor += 2
        kind, reg = op & 15, op >> 4
        if kind == 0:
            restored[INT[reg]] = load(sp)
            sp += 8
        elif kind == 1 and reg == 0:
            allocation = struct.unpack_from("<H", dll, cursor)[0] * 8
            sp += allocation
            cursor += 2
        elif kind == 1 and reg == 1:
            allocation = struct.unpack_from("<I", dll, cursor)[0]
            sp += allocation
            cursor += 4
        elif kind == 2:
            sp += reg * 8 + 8
        elif kind == 3:
            sp = fixed
        elif kind in (5, 9):
            width, bank = (8, INT) if kind == 5 else (16, XMM)
            disp, = struct.unpack_from("<I", dll, cursor)
            restored[bank[reg]] = load(fixed + disp, width)
            cursor += 4
        elif kind in (4, 8):
            width, bank = (8, INT) if kind == 4 else (16, XMM)
            slot, = struct.unpack_from("<H", dll, cursor)
            restored[bank[reg]] = load(fixed + slot * width, width)
            cursor += 2
        else:
            raise AssertionError(f"unexpected unwind operation {kind}")
    if cursor != end or sp != STACK or restored != before:
        raise AssertionError("metadata did not recover caller SP and nonvolatile registers")
    if rustle and allocation > 240:
        epilogue = b"\x48\x81\xc4" + allocation.to_bytes(4, "little") + b"\x5d\xc3"
        if fp or not dll[start:limit].endswith(epilogue):
            raise AssertionError("noncanonical RSP-based Win64 epilogue")
    check_return(cpu, dll, fixed, limit, before, load)
    if (cpu.reg_read(x86.UC_X86_REG_RIP) != SINK + 16
            or cpu.reg_read(x86.UC_X86_REG_RSP) != STACK + 8
            or any(cpu.reg_read(reg) != bits for reg, bits in before.items())):
        raise AssertionError("normal return disagrees with virtual unwind")


def check_vector_entry(dll, records, rva, probe, *, outgoing=False):
    # Check actual linked prologue and epilogue boundaries. The separate
    # native wide-call test executes the AVX section between these points.
    [(start, end, info)] = [r for r in records if r[0] == rva]
    code = dll[start:end]
    prefix = 10 if code[0] == 0xb8 else 0
    if code[prefix:prefix+3] != b"\x48\x81\xec" or code[-8:-5] != b"\x48\x81\xc4" or code[-1] != 0xc3:
        raise AssertionError("invalid vectorcall stack adjustment")
    if outgoing:
        if bytes.fromhex("ff9424") not in code or code[-11:-8] != bytes.fromhex("c5f877"):
            raise AssertionError("missing indirect call or AVX cleanup")
    else:
        if code[-13] != 0xe8:
            raise AssertionError("missing inner vectorcall body")
        body = end - 8 + struct.unpack_from("<i", code, len(code)-12)[0]
        if not 0 < body < len(dll) or start <= body < end:
            raise AssertionError("invalid vectorcall body relocation")
    version, prologue, slots, base, offset, opcode = dll[info:info+6]
    if (version, prologue, base, offset) != (1, prefix + 7, 0, prefix + 7):
        raise AssertionError("invalid vectorcall unwind header")
    if slots == 1 and opcode & 15 == 2:
        frame = 8 * (1 + (opcode >> 4))
    elif slots == 2 and opcode == 1:
        frame = 8 * struct.unpack_from("<H", dll, info+6)[0]
    elif slots == 3 and opcode == 0x11:
        frame = struct.unpack_from("<I", dll, info+6)[0]
    else:
        raise AssertionError("invalid vectorcall allocation record")
    if (frame >= 4096) != bool(prefix) or frame % 16 != 8:
        raise AssertionError("vectorcall stack probe or alignment mismatch")
    if prefix:
        if code[5] != 0xe8 or start + 10 + struct.unpack_from("<i", code, 6)[0] != probe:
            raise AssertionError("wrong target in vectorcall stack probe")
        if struct.unpack_from("<I", code, 1)[0] != frame:
            raise AssertionError("wrong frame size passed to stack probe")
    cpu = Uc(UC_ARCH_X86, UC_MODE_64)
    cpu.mem_map(BASE, 0x200000 - BASE)
    cpu.mem_write(BASE, bytes(dll))
    cpu.mem_write(STACK, (SINK + 16).to_bytes(8, "little"))
    cpu.reg_write(x86.UC_X86_REG_RSP, STACK)
    cpu.emu_start(BASE + start, BASE + start + prologue, count=128)
    if cpu.reg_read(x86.UC_X86_REG_RSP) + frame != STACK:
        raise AssertionError("vectorcall prologue disagrees with unwind data")
    cpu.emu_start(BASE + end - 8, SINK + 16, count=2)
    if cpu.reg_read(x86.UC_X86_REG_RSP) != STACK + 8 or cpu.reg_read(x86.UC_X86_REG_RIP) != SINK + 16:
        raise AssertionError("vectorcall epilogue did not restore caller")
    return slots, bool(prefix)


def probe_helper(target, lld, tmp):
    # Exercise the target-specific symbol and __chkstk calling convention
    # with an independent leaf that reads each page down to RSP - RAX.
    # No platform CRT is linked under Unicorn.
    name = "__chkstk" if target.endswith("-msvc") else "___chkstk_ms"
    lines = [".text", ".globl " + name, name + ":", "leaq 8(%rsp),%r10",
             "movq %r10,%r11", "subq %rax,%r11", "1:", "subq $4096,%r10",
             "cmpq %r11,%r10", "jbe 2f", "testb $0,(%r10)", "jmp 1b",
             "2:", "testb $0,(%r11)", "retq",
             ".globl memcpy", "memcpy:", "pushq %rsi", "pushq %rdi", "movq %rcx,%rax",
             "movq %rcx,%rdi", "movq %rdx,%rsi", "movq %r8,%rcx", "rep movsb",
             "popq %rdi", "popq %rsi", "retq",
             ".globl memset", "memset:", "pushq %rdi", "movq %rcx,%r10", "movq %rcx,%rdi",
             "movq %r8,%rcx", "movl %edx,%eax", "rep stosb", "movq %r10,%rax", "popq %rdi", "retq"]
    ir = f'target triple = "{target}"\n' + "".join(f'module asm "{line}"\n' for line in lines)
    subprocess.run([lld.with_name("llc"), "-filetype=obj", "-o", "stack.obj", "-"],
                   input=ir.encode(), cwd=tmp, check=True, timeout=30)


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    lld, = (root / "lib/rustlib").glob("*/bin/rust-lld")
    with tempfile.TemporaryDirectory() as tmp:
        for target in ("x86_64-pc-windows-msvc", "x86_64-pc-windows-gnu"):
            probe_helper(target, lld, tmp)
            for engine in ("llvm", plugin):
                cmd = [compiler, "-Zcodegen-backend=" + engine, "--target", target, "-Cpanic=abort",
                       "-Cforce-unwind-tables", "--crate-type=lib", "-O", "-Awarnings",
                       "--emit=obj", "-o", "probe.obj", "-"]
                subprocess.run(cmd, cwd=tmp, input=fixture(), check=True, timeout=90,
                               env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
                subprocess.run([lld, "-flavor", "link", "-machine:x64", "-dll", "-noentry",
                                "-nodefaultlib", "-base:0x10000", "-fixed", "-opt:noref,noicf", "-out:probe.dll",
                                "-map:probe.map", "probe.obj", "stack.obj"], cwd=tmp, check=True, timeout=30)
                dll, records, preferred = image((Path(tmp) / "probe.dll").read_bytes())
                symbols = (Path(tmp) / "probe.map").read_text()
                rvas = re.findall(r"^ \w+:\w+\s+(read_\w+)\s+([0-9a-fA-F]+)\s", symbols, re.M)
                assert len(rvas) == 33
                [probe] = re.findall(r"^ \w+:\w+\s+_+chkstk(?:_ms)?\s+([0-9a-fA-F]+)\s", symbols, re.M)
                probe = int(probe, 16) - preferred
                if engine == plugin:
                    entries = re.findall(r"^ \w+:\w+\s+enter(?:32|64|big)@@\d+\s+([0-9a-fA-F]+)\s", symbols, re.M)
                    assert len(entries) == 3
                    sizes = {check_vector_entry(dll, records, int(addr, 16) - preferred, probe)
                             for addr in entries}
                    assert sizes == {(1, False), (2, False), (2, True)}
                    # Two small frames and one 600-argument result call.
                    outgoing = [start for start, end, _ in records
                                if dll[end-11:end-8] == bytes.fromhex("c5f877")]
                    assert len(outgoing) == 3
                    sizes = [check_vector_entry(dll, records, start, probe, outgoing=True)
                             for start in outgoing]
                    assert sorted(sizes) == [(1, False), (1, False), (2, True)]
                for name, addr in rvas:
                    check(dll, records, int(addr, 16) - preferred, engine == plugin, name, probe)
            print(f"{target} recovered thirty-three interrupted calls and matching controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

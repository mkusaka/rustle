"""Cross-call Windows and SysV SIMD argument slots using independent LLVM controls."""
from pathlib import Path
import runpy
import subprocess
import sys

from unicorn import Uc, UC_ARCH_X86, UC_MODE_64
from unicorn import x86_const as x86

h = runpy.run_path(str(Path(__file__).with_name("test-x64-aggregate.py")))
SEND, READ, SRC, STOP, STACK = 0x10000, 0x20000, 0x30000, 0x40000, 0x5fff8
BITS = 0xfff80000aabbccdd7faabbcc12345678


def fixture(abi, sysv=False):
    src = ["#![feature(repr_simd,abi_vectorcall,f128,f16)]", h["SOURCE"].decode()]
    cases = []
    regular = (("f16", 0, 2), ("f32", 0, 4), ("f64", 0, 8),
               ("u8", 1, 1), ("u32", 1, 4), ("f32", 1, 4), ("u8", 2, 2),
               ("u16", 2, 4), ("f32", 2, 8), ("u32", 2, 8), ("u16", 4, 8),
               ("u8", 16, 16), ("f32", 4, 16), ("f64", 2, 16), ("u64", 2, 16))
    for ty, lanes, width in (() if sysv else regular):
        # Zero lanes here denotes an ordinary scalar float.
        vector = f"V{ty}_{lanes}" if lanes else ty
        if lanes:
            src.append(f"#[repr(simd)] pub struct {vector}([{ty};{lanes}]); impl Copy for {vector} {{}}")
        for index in (0, 1, 3, 4, 5, 6, 7):
            args = "u64," * index
            named = "".join(f"a{i}:u64," for i in range(index))
            vals = "0," * index
            key = f"{vector}_{index}"
            src.append(f"""
#[unsafe(no_mangle)] pub extern "{abi}" fn read_{key}({named} x:{vector}) -> {vector} {{ x }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}(
    sink:extern "{abi}" fn({args}{vector})->{vector}, src:*const {vector}
) -> {vector} {{ sink({vals}unsafe{{*src}}) }}
""")
            one_int = lanes == 1 and ty.startswith("u")
            result = x86.UC_X86_REG_RAX if one_int else x86.UC_X86_REG_XMM0
            xmm = abi == "vectorcall" and not one_int and index < 6
            suffix = f"@@{index*8 + max(8, width)}" if abi == "vectorcall" else ""
            cases.append((key, width, result, index if xmm or lanes > 1 else None, xmm, suffix))
    # LLVM splits narrow odd vectors and single i128 lanes on both
    # x86-64 ABIs. A single i128 lane can straddle the last GPR and the
    # first stack slot, even when a scalar i128 would not.
    # Win64 also passes and returns a single binary128 lane indirectly,
    # while vectorcall assigns it to XMM registers when available.
    # Store the return to memory to compare the independent lanes, including
    # the third result register and hidden result-pointer paths.
    for ty, lanes, width in (("u8", 3, 3), ("u16", 3, 6), ("u8", 5, 5),
                             ("u8", 6, 6), ("u8", 7, 7), ("u32", 3, 12),
                             ("u128", 1, 16), ("i128", 1, 16), ("f128", 1, 16),
                             ("f16", 1, 2), ("f16", 2, 4), ("f16", 3, 6),
                             ("f16", 4, 8), ("f16", 5, 10), ("f16", 6, 12),
                             ("f16", 7, 14), ("f16", 8, 16)):
        vector = f"V{ty}_{lanes}"
        src.append(f"#[repr(simd)] pub struct {vector}([{ty};{lanes}]); impl Copy for {vector} {{}}")
        positions = (0, 1, 3, 4, 5, 6, 7) if lanes == 1 else (0, 1, 3, 5)
        for index in positions:
            key = f"{vector}_{index}"
            args = "u64," * index
            named = "".join(f"a{i}:u64," for i in range(index))
            vals = "0," * index
            src.append(f"""
#[unsafe(no_mangle)] pub extern "{abi}" fn read_{key}({named} x:{vector}) -> {vector} {{ x }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}(
    sink:extern "{abi}" fn({args}{vector})->{vector}, src:*const {vector}, dst:*mut {vector}
) {{ unsafe {{ *dst = sink({vals}*src); }} }}
""")
            suffix = f"@@{index*8 + (8 if width <= 8 else 16)}" if abi == "vectorcall" else ""
            # Win64 half vectors are always passed indirectly, even
            # when a single lane has the same CLIF type as a scalar.
            indirect = ty == "f16" and (abi == "win64" or (abi == "C" and not sysv)
                                        or (abi == "vectorcall" and index >= 6))
            # Linux vectorcall omits the four Windows shadow slots.
            slot = (index, 4) if sysv and abi == "vectorcall" else (index, 0)
            cases.append((key, width, None, slot if indirect else None, False, suffix))
        if width <= 8 and ty != "f16":
            # A subsequent float advances by the actual lane count. Only
            # vectorcall can still use XMM5 after five integer lanes.
            key = f"{vector}_tail"
            src.append(f"""
#[unsafe(no_mangle)] pub extern "{abi}" fn read_{key}(x:{vector}, y:f64) -> f64 {{ y }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}(
    sink:extern "{abi}" fn({vector}, f64)->f64, src:*const {vector}
) -> f64 {{ unsafe {{ sink(*src, *(src as *const f64)) }} }}
""")
            xmm = lanes < (6 if abi == "vectorcall" else 4)
            suffix = "@@16" if abi == "vectorcall" else ""
            if sysv and abi in ("C", "sysv64"):
                cases.append((key, 8, x86.UC_X86_REG_XMM0, 0, True, suffix))
            else:
                cases.append((key, 8, x86.UC_X86_REG_XMM0, lanes if xmm else None, xmm, suffix))
    # A direct one-lane integer vector uses the integer ABI. On SysV
    # repr(C) wraps it as an SSE-class record, while repr(transparent)
    # keeps the direct classification. Returning the second argument
    # prevents stale XMM0 contents from making a wrong return look valid.
    for element in ("u64", "i64"):
        base = f"Single{element}"
        src.append(f"#[repr(simd)] pub struct {base}([{element};1]); impl Copy for {base} {{}}")
        for style in ("direct", "transparent", "C"):
            vector = base if style == "direct" else f"{base}{style}"
            if style != "direct":
                src.append(f"#[repr({style})] pub struct {vector}({base}); impl Copy for {vector} {{}}")
            src.append(f"""
#[repr(C)] pub struct Pair{vector} {{ bits: {vector}, zero: {vector} }}
#[unsafe(no_mangle)] pub extern "{abi}" fn read_{vector}(x:{vector}, y:{vector})->{vector} {{ y }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{vector}(
    sink:extern "{abi}" fn({vector}, {vector})->{vector}, src:*const Pair{vector}, dst:*mut {vector}
) {{ unsafe {{ *dst = sink((*src).zero, (*src).bits); }} }}
""")
            suffix = "@@16" if abi == "vectorcall" else ""
            xmm = sysv and abi in ("C", "sysv64") and style == "C"
            cases.append((vector, 8, None, 1 if xmm else None, xmm, suffix))
    return "\n".join(src).encode(), cases


def execute(caller, callee, width, result, index, xmm, sysv=False):
    cpu = Uc(UC_ARCH_X86, UC_MODE_64)
    cpu.mem_map(SEND, 0x60000 - SEND)
    cpu.mem_write(SEND, bytes(caller))
    cpu.mem_write(READ, bytes(callee))
    cpu.mem_write(SRC, BITS.to_bytes(16, "little"))
    cpu.mem_write(STACK, STOP.to_bytes(8, "little"))
    cpu.reg_write(x86.UC_X86_REG_RSP, STACK)
    args = ("RDI", "RSI", "RDX") if sysv else ("RCX", "RDX", "R8")
    for name, value in zip(args, (READ, SRC, SRC + 32)):
        cpu.reg_write(getattr(x86, "UC_X86_REG_" + name), value)
    saved = ("RBX", "RBP", "R12", "R13", "R14", "R15")
    if not sysv:
        saved += ("RSI", "RDI")
    nonvolatile = {
        getattr(x86, "UC_X86_REG_" + name): BITS & ((1 << 64) - 1)
        for name in saved
    }
    if not sysv:
        # Native Windows vectorcall also preserves XMM6..15.
        nonvolatile.update({x86.UC_X86_REG_XMM0 + i: BITS ^ i for i in range(6, 16)})
    for reg, bits in nonvolatile.items():
        cpu.reg_write(reg, bits ^ reg)
    cpu.emu_start(SEND, READ, count=256)
    assert cpu.reg_read(x86.UC_X86_REG_RIP) == READ
    if xmm:
        bits = cpu.reg_read(x86.UC_X86_REG_XMM0 + index)
        assert (bits ^ BITS) & ((1 << (8 * width)) - 1) == 0
    elif index is not None:
        index, skip = index if isinstance(index, tuple) else (index, 0)
        regs = (x86.UC_X86_REG_RCX, x86.UC_X86_REG_RDX, x86.UC_X86_REG_R8, x86.UC_X86_REG_R9)
        if index < len(regs):
            pointer = cpu.reg_read(regs[index])
        else:
            slot = cpu.reg_read(x86.UC_X86_REG_RSP) + 8 * (index + 1 - skip)
            pointer = int.from_bytes(cpu.mem_read(slot, 8), "little")
        assert pointer % 16 == 0 and cpu.mem_read(pointer, width) == BITS.to_bytes(16, "little")[:width]
        # A stale copy in a volatile XMM register is not an argument.
        for i in range(6):
            cpu.reg_write(x86.UC_X86_REG_XMM0 + i, 0)
    cpu.emu_start(READ, STOP, count=256)
    assert cpu.reg_read(x86.UC_X86_REG_RIP) == STOP
    assert cpu.reg_read(x86.UC_X86_REG_RSP) == STACK + 8
    assert all(cpu.reg_read(reg) == bits ^ reg for reg, bits in nonvolatile.items())
    if result is None:
        return int.from_bytes(cpu.mem_read(SRC + 32, width), "little")
    return cpu.reg_read(result) & ((1 << (8 * width)) - 1)


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    for target in ("x86_64-pc-windows-msvc", "x86_64-pc-windows-gnu", "x86_64-pc-windows-gnullvm",
                   "x86_64-unknown-linux-gnu", "x86_64-apple-darwin", "x86_64-unknown-freebsd"):
        sysv = "windows" not in target
        abis = ("vectorcall", "C", "win64")
        if sysv:
            abis = ("C", "sysv64", "win64", "vectorcall") if "linux" in target else ("C", "sysv64")
        for abi in abis:
            source, cases = fixture(abi, sysv)
            stock = h["compile_code"](compiler, objdump, target, "llvm", source)
            rustle = h["compile_code"](compiler, objdump, target, plugin, source)
            for label, sender, receiver in (("control", stock, stock), ("receive", stock, rustle),
                                            ("send", rustle, stock)):
                for key, width, result, index, xmm, suffix in cases:
                    actual = execute(sender["send_" + key], receiver["read_" + key + suffix],
                                     width, result, index, xmm, sysv)
                    expected = BITS & ((1 << (width * 8)) - 1)
                    if actual != expected:
                        raise AssertionError((target, abi, label, key, hex(actual), hex(expected)))
            print(f"{target} {abi} passed {2*len(cases)} cross-calls and {len(cases)} controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

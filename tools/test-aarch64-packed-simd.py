"""Check short-vector ABI lanes and packed ARM64 SIMD memory accesses."""
import argparse
from pathlib import Path
import runpy

from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, UC_MEM_WRITE
from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_Q0, UC_ARM64_REG_SP, UC_ARM64_REG_X0

scalar = runpy.run_path(str(Path(__file__).with_name("test-aarch64-strict-scalars.py")))
fpcr = scalar["fpcr"]
DATA = scalar["DATA"]
SHAPES = (("u8", 2), ("u8", 4), ("i16", 2), ("u16", 4), ("i32", 2),
          ("u8", 16), ("f32", 4), ("f64", 2))


def fixture():
    lines = ["#![feature(repr_simd, simd_ffi)]", fpcr["BASE"].decode(), """
#[lang = "freeze"] pub unsafe trait Freeze {}
#[lang = "unpin"] pub trait Unpin {}
"""]
    for element, lanes in SHAPES:
        name = f"{element}x{lanes}"
        lines.append(f"""
#[repr(simd)] pub struct V{name}([{element}; {lanes}]);
#[repr(C, packed)] pub struct P{name}(u8, V{name});
impl Copy for V{name} {{}}
#[unsafe(no_mangle)] pub extern "C" fn send_{name}(d:&mut P{name}, s:V{name}) {{ d.1 = s; }}
#[unsafe(no_mangle)] pub extern "C" fn read_{name}(s:&P{name})->V{name} {{ s.1 }}
""")
    return "\n".join(lines).encode()


def exercise(cpu, addresses, strict):
    initial = cpu.context_save()
    accesses = []
    hook = cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                        lambda cpu, op, addr, size, val, ctx: accesses.append((op, addr, size)),
                        begin=DATA, end=DATA + 127)
    count = 0
    for element, lanes in SHAPES:
        width = int(element[1:])
        size = lanes * width // 8
        # Short integer vectors widen each lane in the argument register.
        stride = max(width, 64 // lanes)
        unit = (1 << width) - 1
        mask = sum(unit << (i * stride) for i in range(lanes))
        value = bytes((0x81 + i * 23) % 256 for i in range(size))
        packed = int.from_bytes(value, "little")
        reg = sum(((packed >> (i * width)) & unit) << (i * stride) for i in range(lanes))
        for store in (False, True):
            name = ("send_" if store else "read_") + f"{element}x{lanes}"
            for skew in range(16):
                original = bytes(range(128))
                memory = bytearray(original)
                memory[skew + 1:skew + 1 + size] = value
                cpu.context_restore(initial)
                cpu.mem_write(DATA, original if store else bytes(memory))
                cpu.reg_write(UC_ARM64_REG_X0, DATA + skew)
                cpu.reg_write(UC_ARM64_REG_Q0, reg | (((1 << 128) - 1) ^ mask) if store else 0)
                accesses.clear()
                cpu.emu_start(addresses[name], fpcr["END"], count=1024)
                if cpu.reg_read(UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(UC_ARM64_REG_SP) != fpcr["SP"]:
                    raise AssertionError((name, "invalid return"))
                if cpu.mem_read(DATA, 128) != memory or (not store and cpu.reg_read(UC_ARM64_REG_Q0) & mask != reg):
                    raise AssertionError((name, skew, "lane or guard mismatch"))
                touched = []
                for op, addr, width_bytes in accesses:
                    if op != (UC_MEM_WRITE if store else UC_MEM_READ) or (strict and addr % width_bytes):
                        raise AssertionError((name, skew, accesses))
                    touched.extend(range(addr, addr + width_bytes))
                start = DATA + skew + 1
                if sorted(touched) != list(range(start, start + size)):
                    raise AssertionError((name, skew, "unexpected coverage", accesses))
                count += 1
    cpu.hook_del(hook)
    return count


def main(compiler, plugin, linker="aarch64-linux-gnu-ld"):
    cases = [(t, "", True) for t in scalar["TARGETS"]]
    cases.extend((("aarch64-unknown-linux-gnu", "+strict-align", True),
                  (scalar["TARGETS"][0], "-strict-align", False)))
    for target, flags, strict in cases:
        for level in (0, 3):
            opts = ["-Ctarget-feature=" + flags] if flags else []
            cpu, addresses = fpcr["link"](compiler, plugin, linker, target, level, fixture(), "read_u8x2", opts)
            count = exercise(cpu, addresses, strict)
            print(f"{target} {flags or 'defaults'} O{level}: {count} packed SIMD cases passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.linker)

"""Check interleaved, sequential, replicate and single-lane AArch64 NEON transfers."""
import argparse
from pathlib import Path
import runpy

from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, UC_MEM_WRITE
from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1

fpcr = runpy.run_path(str(Path(__file__).with_name("test-aarch64-fpcr.py")))
DATA = 0x30000
VECTORS = 256
SHAPES = ((2, "u16", 8), (3, "u32", 4), (4, "u64", 2), (2, "u8", 8), (3, "f32", 2))
FORMS = ("ld1x{}", "st1x{}", "ld{}", "st{}", "ld{}r", "ld{}lane", "st{}lane")


def fixture():
    lines = ["#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]", fpcr["BASE"].decode(), """
#[lang = "freeze"] pub unsafe trait Freeze {}
#[lang = "unpin"] pub trait Unpin {}
"""]
    cases = {}
    for i, (count, ty, lanes) in enumerate(SHAPES):
        vector = f"V{i}"
        block = f"B{i}"
        fields = ", ".join([vector] * count)
        raw = ty.replace("u", "i")
        lines.append(f"""
#[repr(simd)] pub struct {vector}([{ty}; {lanes}]);
impl Copy for {vector} {{}}
#[repr(C)] pub struct {block}({fields});
""")
        for form in FORMS:
            op = form.format(count)
            name = f"send_{op}_{i}"
            load = op.startswith("ld")
            single = op.endswith("lane")
            args = []
            types = []
            if not load or single:
                for j in range(count):
                    args.append(f"(*v).{j}")
                    types.append(f"v{j}: {vector}")
            if single:
                args.append(str(lanes - 1))
                types.append("index: i64")
            args.append("p")
            types.append("p: *mut u8")
            result = f" -> {block}" if load else ""
            # Copy vectors individually to keep the fixture independent
            # of libc for bundles larger than 32 bytes.
            assign = "let result = " if load else ""
            fields = " ".join(f"(*v).{j} = result.{j};" for j in range(count)) if load else ""
            lines.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {name}(v:*mut {block}, p:*mut u8) {{
    unsafe extern "llvm-intrinsic" {{
        #[link_name="llvm.aarch64.neon.{op}.v{lanes}{raw}.p0"]
        fn transfer({", ".join(types)}){result};
    }}
    unsafe {{ {assign}transfer({", ".join(args)}); {fields} }}
}}
""")
            cases[name] = (op, count, int(ty[1:]) // 8, lanes)
    return "\n".join(lines).encode(), cases


def expected(data, address, op, count, width, lanes):
    # Always read from the original snapshot, including in-place transfers.
    result = bytearray(data)
    for j in range(count):
        for i in range(lanes):
            if op.endswith("lane") and i != lanes - 1:
                continue
            if op.endswith(("r", "lane")):
                slot = j
            elif "x" in op:
                slot = j * lanes + i
            else:
                slot = i * count + j
            reg = VECTORS + (j * lanes + i) * width
            mem = address + slot * width
            dst, src = (reg, mem) if op.startswith("ld") else (mem, reg)
            result[dst:dst+width] = data[src:src+width]
    return result


def exercise(cpu, addresses, cases, strict):
    initial = cpu.context_save()
    accesses = []
    hook = cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                        lambda cpu, op, addr, size, val, ctx: accesses.append((op, addr - DATA, size)),
                        begin=DATA, end=DATA + 511)
    original = bytes((i * 23 + 0x81 + (i >> 8)) % 256 for i in range(512))
    tests = 0
    for name, params in cases.items():
        op, count, width, lanes = params
        for start in (*range(32, 48), VECTORS):
            cpu.context_restore(initial)
            cpu.mem_write(DATA, original)
            cpu.reg_write(UC_ARM64_REG_X0, DATA + VECTORS)
            cpu.reg_write(UC_ARM64_REG_X1, DATA + start)
            accesses.clear()
            cpu.emu_start(addresses[name], fpcr["END"], count=8192)
            if cpu.reg_read(UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(UC_ARM64_REG_SP) != fpcr["SP"]:
                raise AssertionError((name, start, "invalid return"))
            if cpu.mem_read(DATA, 512) != expected(original, start, *params):
                raise AssertionError((name, start, "incorrect lane or guard bytes"))
            if start != VECTORS:
                touched = set()
                action = UC_MEM_READ if op.startswith("ld") else UC_MEM_WRITE
                for access, offset, size in accesses:
                    if offset >= VECTORS:
                        continue
                    if access != action or (strict and offset % size):
                        raise AssertionError((name, start, access, offset, size))
                    touched.update(range(offset, offset + size))
                length = count * width * (1 if op.endswith(("r", "lane")) else lanes)
                if touched != set(range(start, start + length)):
                    raise AssertionError((name, start, "incorrect transfer region"))
            tests += 1
    cpu.hook_del(hook)
    return tests


def main(compiler, plugin, linker="aarch64-linux-gnu-ld"):
    source, cases = fixture()
    for target, flag, strict in (("aarch64-unknown-linux-gnu", "+strict-align", True),
                                 ("aarch64v8r-unknown-none", "", True),
                                 ("aarch64v8r-unknown-none", "-strict-align", False)):
        for level in (0, 3):
            opts = ["-Ctarget-feature=" + flag] if flag else []
            cpu, addresses = fpcr["link"](compiler, plugin, linker, target, level, source, next(iter(cases)), opts)
            count = exercise(cpu, addresses, cases, strict)
            print(f"{target} {flag or 'defaults'} O{level}: {count} NEON memory cases passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.linker)

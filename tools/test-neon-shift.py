"""Compare NEON shifts and integer arithmetic over all signed byte counts and edge data."""
from itertools import product
from pathlib import Path
import runpy
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_CPU_ARM64_MAX, UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                UC_ARM64_REG_SP, UC_ARM64_REG_X0)

rdm = runpy.run_path(str(Path(__file__).with_name("test-aarch64-rdm.py")))
ops = ("sshl", "ushl", "srshl", "urshl", "sqshl", "uqshl", "sqrshl", "uqrshl", "sqshlu")
cases = list(product(ops, (8, 16, 32, 64), (64, 128)))


arithmetic = [sign + op for sign in "su" for op in ("abd", "hadd", "hsub", "rhadd")]
cases.extend(product(arithmetic, (8, 16, 32), (64, 128)))
saturating = ("sqabs", "sqneg", "suqadd", "usqadd")
cases.extend(product(saturating, (8, 16, 32, 64), (64, 128)))
cases.extend(product(("sqabs", "suqadd", "usqadd"), (32, 64), (0,)))


def fixture():
    lines = [b"#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]", rdm["SOURCE"]]
    for op, bits, size in cases:
        n = size // bits or 1
        name = f"shift_{op}_{bits}_{size}"
        # SQSHLU has an immediate shift. Use the largest legal constant.
        rhs = f"V{name}({[bits-1] * n})" if op == "sqshlu" else "*y"
        ty = (f"#[repr(simd)] pub struct V{name}([i{bits};{n}]); impl Copy for V{name} {{}}"
              if size else f"pub type V{name}=i{bits};")
        shape = f"v{n}i{bits}" if size else f"i{bits}"
        unary = op in ("sqneg", "sqabs")
        args = "a:V" if unary else "a:V,b:V"
        call = "*x" if unary else "*x,"+rhs
        lines.append(f"""
{ty}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {name}(dst:*mut V{name}, x:*const V{name}, y:*const V{name}) {{
    type V = V{name};
    unsafe extern "llvm-intrinsic" {{
        #[link_name="llvm.aarch64.neon.{op}.{shape}"] fn shift({args})->V;
    }}
    unsafe {{ *dst = shift({call}); }}
}}
""".encode())
    return b"\n".join(lines)


def expected(op, x, shift, bits):
    if op == "sqshlu":
        shift = bits - 1
    if op in saturating:
        limit = 1 << (bits-1)
        if op == "usqadd":
            return max(0, min(2*limit-1, x % (2*limit) + shift))
        raw = {"sqabs": abs(x), "sqneg": -x, "suqadd": x + shift % (2*limit)}[op]
        return min(limit-1, raw) % (2*limit)
    if op.startswith("u"):
        x %= 1 << bits
    if op in arithmetic:
        y = shift % (1 << bits) if op.startswith("u") else shift
        value = {"abd": abs(x-y), "hadd": (x+y)//2, "hsub": (x-y)//2,
                 "rhadd": (x+y+1)//2}[op[1:]]
        return value % (1 << bits)
    if shift < 0:
        if "r" in op:
            x += 1 << (-shift - 1)
        x >>= -shift
    else:
        x <<= shift
    if "q" in op:
        low = -(1 << (bits-1)) if op.startswith("s") and op != "sqshlu" else 0
        x = min(low + (1 << bits) - 1, max(low, x))
    return x % (1 << bits)


def execute(code):
    total = 0
    for op, bits, size in cases:
        name = f"shift_{op}_{bits}_{size}"
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
        cpu.mem_map(0x10000, 0x40000)
        cpu.mem_write(0x10000, code[name])
        limit = 1 << (bits - 1)
        inputs = [-limit, -limit+1, -3, -1, 0, 1, 3, limit-1]
        lanes = size // bits or 1
        width = bits // 8
        def encode(vals):
            return b"".join((x % (1 << bits)).to_bytes(width, "little") for x in vals)
        rhs = inputs if op in arithmetic or op in saturating else range(-128, 128)
        if op == "sqshlu":
            rhs = [bits-1, bits-1]
        rows = list(product(inputs, rhs))
        for i in range(0, len(rows), lanes):
            chunk = rows[i:i+lanes]
            cpu.mem_write(0x20010, encode(x for x, _ in chunk))
            cpu.mem_write(0x20020, encode(s if op == "sqshlu" or op in arithmetic or op in saturating else s + 256 for _, s in chunk))
            for j in range(3):
                cpu.reg_write(UC_ARM64_REG_X0+j, 0x20000+16*j)
            cpu.reg_write(UC_ARM64_REG_SP, 0x48000)
            cpu.reg_write(UC_ARM64_REG_LR, 0x30000)
            cpu.emu_start(0x10000, 0x30000, count=4096)
            actual = cpu.mem_read(0x20000, lanes*width)
            want = encode(expected(op, x, s, bits) for x, s in chunk)
            if cpu.reg_read(UC_ARM64_REG_PC) != 0x30000 or actual != want:
                raise AssertionError((name, chunk, actual.hex(), want.hex()))
            total += len(chunk)
    return total


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    for backend in (plugin, "llvm"):
        code = rdm["compile_code"](compiler, backend, fixture(), "shift_")
        print("control" if backend == "llvm" else "candidate", execute(code), flush=True)

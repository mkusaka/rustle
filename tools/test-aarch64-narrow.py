"""Check every legal NEON narrowing shift against an unbounded integer model."""
from pathlib import Path
import runpy
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_CPU_ARM64_MAX, UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2)

rdm = runpy.run_path(str(Path(__file__).with_name("test-aarch64-rdm.py")))
ops = ("rshrn", "sqshrn", "uqshrn", "sqshrun", "sqrshrn", "uqrshrn", "sqrshrun")
moves = ("sqxtn", "uqxtn", "sqxtun")
pairs = ("raddhn", "rsubhn")
forms = [(op, bits, 64 // bits) for op in ops + moves + pairs for bits in (8, 16, 32)]
forms.extend((op, 32, 1) for op in ("sqshrn", "uqshrn"))


def counts(op, bits):
    if op in moves:
        return [0]
    if op in pairs:
        return [bits]
    return range(1, bits+1)


def fixture():
    lines = [b"#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]", rdm["SOURCE"]]
    for op, bits, n in forms:
        tag = f"{op}_{bits}_{n}"
        shape = f"v{n}i{bits}" if n > 1 else "i32"
        for name, width in (("X"+tag, bits*2), ("Y"+tag, bits)):
            if n == 1:
                lines.append(f"pub type {name}=i{width};".encode())
            else:
                lines.append(f"""#[repr(simd)] pub struct {name}([i{width};{n}]);
impl Copy for {name} {{}}""".encode())
        rhs = "" if op in moves else f", b:X{tag}" if op in pairs else ", b:i32"
        lines.append(f"""unsafe extern "llvm-intrinsic" {{
    #[link_name="llvm.aarch64.neon.{op}.{shape}"]
    fn intrinsic_{tag}(a:X{tag}{rhs})->Y{tag};
}}""".encode())
        for shift in counts(op, bits):
            arg = "" if op in moves else ", *y" if op in pairs else f", {shift}"
            lines.append(f"""#[unsafe(no_mangle)]
pub unsafe extern "C" fn narrow_{tag}_{shift}(dst:*mut Y{tag}, x:*const X{tag}, y:*const X{tag}) {{
    unsafe {{ *dst = intrinsic_{tag}(*x{arg}); }}
}}""".encode())
    return b"\n".join(lines)


def execute(code):
    total = 0
    for op, bits, n in forms:
        modulus = 1 << (2*bits)
        lo = -(1 << (bits-1)) if op in ("sqshrn", "sqrshrn", "sqxtn") else 0
        hi = lo + (1 << bits) - 1
        for shift in counts(op, bits):
            name = f"narrow_{op}_{bits}_{n}_{shift}"
            cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            cpu.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
            cpu.mem_map(0x10000, 0x40000)
            cpu.mem_write(0x10000, code[name])
            half = (1 << shift) // 2
            inputs = [0, 1, -1, -2, modulus//2, modulus//2-1, half, -half]
            inputs.extend((v << shift) + delta for v in (lo-1, lo, hi, hi+1)
                          for delta in (-1, 0, half-1, half, half+1, 1))
            for i in range(0, len(inputs), n):
                chunk = [x % modulus for x in inputs[i:i+n]]
                want = bytearray()
                rhs = [x % modulus for x in inputs[::-1][i:i+n]]
                for x, y in zip(chunk, rhs):
                    if op in pairs:
                        x += half + (y if op == "raddhn" else -y)
                    if op.startswith("s") and x >= modulus//2:
                        x -= modulus
                    if op in ("rshrn", "sqrshrn", "sqrshrun", "uqrshrn"):
                        x += half
                    x >>= shift
                    if op not in pairs and op != "rshrn":
                        x = max(lo, min(hi, x))
                    want.extend((x % (1 << bits)).to_bytes(bits//8, "little"))
                cpu.mem_write(0x20010, b"".join(x.to_bytes(bits//4, "little") for x in chunk))
                cpu.mem_write(0x20020, b"".join(x.to_bytes(bits//4, "little") for x in rhs))
                cpu.reg_write(UC_ARM64_REG_X2, 0x20020)
                cpu.reg_write(UC_ARM64_REG_X0, 0x20000)
                cpu.reg_write(UC_ARM64_REG_X1, 0x20010)
                cpu.reg_write(UC_ARM64_REG_SP, 0x48000)
                cpu.reg_write(UC_ARM64_REG_LR, 0x30000)
                cpu.emu_start(0x10000, 0x30000, count=4096)
                actual = cpu.mem_read(0x20000, len(want))
                if cpu.reg_read(UC_ARM64_REG_PC) != 0x30000 or actual != want:
                    raise AssertionError((name, chunk, actual.hex(), want.hex()))
                total += n
    return total


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    for backend in (plugin, "llvm"):
        code = rdm["compile_code"](compiler, backend, fixture(), "narrow_")
        print("control" if backend == "llvm" else "candidate", execute(code), flush=True)

"""Compare AArch64 widening reductions, dot products and matrix operations."""
from pathlib import Path
import random
import runpy
import shutil
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (UC_CPU_ARM64_MAX, UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                UC_ARM64_REG_SP, UC_ARM64_REG_X0)

rdm = runpy.run_path(str(Path(__file__).with_name("test-aarch64-rdm.py")))
forms = [(s+"addlv", size//bits, bits) for s in "su" for bits in (8, 16, 32)
         for size in (64, 128)]
forms.extend((s+op, size, 8) for s in ("s", "u", "us") for op in ("dot", "mmla")
             for size in ((8, 16) if op == "dot" else (16,)))


def fixture():
    lines = [b"#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]", rdm["SOURCE"]]
    for op, n, bits in forms:
        name = f"dot_{op}_{n}_{bits}"
        reduce = op.endswith("addlv")
        out = f"i{max(32,2*bits)}" if reduce else f"v{n//4}i32"
        args = "a:X" if reduce else "acc:Y,a:X,b:X"
        call = "*a" if reduce else "*acc,*a,*b"
        result = (f"pub type Y{name}={out};" if reduce else
                  f"#[repr(simd)] pub struct Y{name}([i32;{n//4}]); impl Copy for Y{name} {{}}")
        lines.append(f"""
#[repr(simd)] pub struct X{name}([i{bits};{n}]);
impl Copy for X{name} {{}}
{result}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {name}(dst:*mut Y{name}, acc:*const Y{name}, a:*const X{name}, b:*const X{name}) {{
    type X=X{name};
    type Y=Y{name};
    unsafe extern "llvm-intrinsic" {{
        #[link_name="llvm.aarch64.neon.{op}.{out}.v{n}i{bits}"] fn run({args})->Y;
    }}
    unsafe {{ *dst=run({call}); }}
}}
""".encode())
    return b"\n".join(lines)


def i8mm_results(body, inputs, size):
    # Run the relocation-free LLVM function in a minimal static Linux
    # executable. Unicorn 2.1.4 cannot execute the I8MM instructions.
    source = f"""
    .text
    .globl _start
_start:
    sub sp,sp,#16
    adr x19,inputs
    mov x20,#{len(inputs)//48}
1:
    mov x0,sp
    mov x1,x19
    add x2,x19,#16
    add x3,x19,#32
    bl probe
    mov x0,#1
    mov x1,sp
    mov x2,#{size}
    mov x8,#64
    svc #0
    add x19,x19,#48
    subs x20,x20,#1
    b.ne 1b
    mov x0,#0
    mov x8,#93
    svc #0
probe:
    .incbin "probe.bin"
    .balign 16
inputs:
    .incbin "inputs.bin"
"""
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp)/"probe.bin").write_bytes(body)
        (Path(tmp)/"inputs.bin").write_bytes(inputs)
        subprocess.run(["aarch64-linux-gnu-as", "-o", "probe.o"], cwd=tmp, check=True,
                       input=source, text=True, timeout=30)
        subprocess.run(["aarch64-linux-gnu-ld", "-static", "-o", "probe", "probe.o"],
                       cwd=tmp, check=True, timeout=30)
        return subprocess.check_output(["qemu-aarch64", "-cpu", "max", "./probe"],
                                       cwd=tmp, timeout=30)


def execute(code, control=False):
    total = 0
    for op, n, bits in forms:
        qemu = control and (op.endswith("mmla") or op == "usdot")
        if qemu and not all(shutil.which(exe) for exe in (
                "qemu-aarch64", "aarch64-linux-gnu-as", "aarch64-linux-gnu-ld")):
            print("skipping LLVM I8MM control without QEMU and GNU binutils", op, n)
            continue
        inputs, results = bytearray(), bytearray()
        rng = random.Random(49 + bits + n)
        name = f"dot_{op}_{n}_{bits}"
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
        cpu.mem_map(0x10000, 0x40000)
        cpu.mem_write(0x10000, code[name])
        for case in range(64):
            def data():
                return bytes([case]*16) if case in (0, 1) else rng.randbytes(16)
            acc, a, b = data(), data(), data()
            if case == 2:
                acc, a, b = bytes([255]*16), bytes([128]*16), bytes([255]*16)
            if qemu:
                inputs.extend(acc+a+b)
            else:
                for j, x in enumerate((bytes(16), acc, a, b)):
                    cpu.mem_write(0x20000+j*16, x)
                    cpu.reg_write(UC_ARM64_REG_X0+j, 0x20000+j*16)
                cpu.reg_write(UC_ARM64_REG_SP, 0x48000)
                cpu.reg_write(UC_ARM64_REG_LR, 0x30000)
                cpu.emu_start(0x10000, 0x30000, count=4096)
            def lanes(buf, width, count, signed):
                return [int.from_bytes(buf[i*width:(i+1)*width], "little", signed=signed)
                        for i in range(count)]
            x = lanes(a, bits//8, n, op.startswith("s"))
            y = lanes(b, bits//8, n, not op.startswith(("udot", "ummla")))
            if op.endswith("addlv"):
                want = [sum(x) % (1 << (2*bits))]
            else:
                step = 8 if op.endswith("mmla") else 4
                rows = [x[i:i+step] for i in range(0, n, step)]
                cols = [y[i:i+step] for i in range(0, n, step)]
                pairs = [(r,c) for r in rows for c in cols] if step == 8 else zip(rows, cols)
                want = [v+sum(a*b for a,b in zip(r,c))
                        for v,(r,c) in zip(lanes(acc,4,n//4,False),pairs)]
            width = max(4,bits//4)
            expected = b"".join((v % (1 << (width*8))).to_bytes(width,"little") for v in want)
            if qemu:
                results.extend(expected)
            else:
                actual = cpu.mem_read(0x20000, len(expected))
                if cpu.reg_read(UC_ARM64_REG_PC) != 0x30000 or actual != expected:
                    raise AssertionError((name, case, actual.hex(), expected.hex()))
            total += len(want)
        if qemu and i8mm_results(code[name], inputs, n) != results:
            raise AssertionError((name, "QEMU I8MM result mismatch"))
    return total


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:])
    for backend in (plugin, "llvm"):
        code = rdm["compile_code"](compiler, backend, fixture(), "dot_", "+dotprod,+i8mm")
        print("control" if backend == "llvm" else "candidate", execute(code, backend == "llvm"), flush=True)

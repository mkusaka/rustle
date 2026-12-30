"""Run a standalone CAS16 function from ELF, Mach-O and COFF objects."""
from pathlib import Path
import runpy
import subprocess
import sys

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
import unicorn.arm64_const as reg

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
SOURCE = b"""#![feature(adt_const_params,intrinsics,rustc_attrs,auto_traits)]
#![allow(incomplete_features)]
""" + mixed["SOURCE"] + b"""
#[lang="destruct"] pub trait Destruct {}
#[lang="freeze"] pub unsafe auto trait Freeze {}
#[lang="const_param_ty"] pub trait ConstParamTy {}
pub enum Ordering { Relaxed, Release, Acquire, AcqRel, SeqCst }
impl ConstParamTy for Ordering {}
#[rustc_intrinsic]
pub unsafe fn atomic_cxchg<T,const A:Ordering,const B:Ordering>(p:*mut T,old:T,new:T)->(T,bool);
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read_cas(x:u128,y:u128,p:*mut u128)->u128 {
    unsafe { atomic_cxchg::<_,{Ordering::SeqCst},{Ordering::SeqCst}>(p,x,y).0 }
}
"""


def execute(code, initial, expected, replacement, lse):
    base, end, data, stack = 0x10000, 0x20000, 0x30000, 0x50000
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.ctl_set_cpu_model(reg.UC_CPU_ARM64_MAX if lse else reg.UC_CPU_ARM64_A53)
    cpu.mem_map(base, stack - base)
    cpu.mem_write(base, bytes(code))
    cpu.mem_write(data, initial.to_bytes(16, "little"))
    saved = {getattr(reg, f"UC_ARM64_REG_X{i}"): 0xabc000 + i for i in range(19, 30)}
    for key, value in saved.items():
        cpu.reg_write(key, value)
    cpu.reg_write(reg.UC_ARM64_REG_SP, stack)
    cpu.reg_write(reg.UC_ARM64_REG_LR, end)
    for i, value in enumerate((expected, expected >> 64, replacement, replacement >> 64, data)):
        cpu.reg_write(reg.UC_ARM64_REG_X0 + i, value & ((1 << 64) - 1))
    cpu.emu_start(base, end, count=1000)
    if cpu.reg_read(reg.UC_ARM64_REG_PC) != end or cpu.reg_read(reg.UC_ARM64_REG_SP) != stack:
        raise AssertionError("CAS did not return cleanly")
    if any(cpu.reg_read(key) != value for key, value in saved.items()):
        raise AssertionError("CAS clobbered a callee-saved register")
    old = cpu.reg_read(reg.UC_ARM64_REG_X0) | cpu.reg_read(reg.UC_ARM64_REG_X1) << 64
    final = int.from_bytes(cpu.mem_read(data, 16), "little")
    if old != initial or final != (replacement if initial == expected else initial):
        raise AssertionError(f"wrong CAS result: {old:#x} -> {final:#x}")


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    initial = 0xfedcba98765432100123456789abcdef
    replacement = initial ^ ((1 << 128) - 1)
    for target in mixed["TARGETS"]:
        for engine in ("llvm", plugin):
            for lse in (False, True):
                feature = "+lse" if lse else "-lse"
                code = mixed["compile_code"](compiler, objdump, target, engine, SOURCE,
                                             f"-Ctarget-feature={feature},-outline-atomics")["read_cas"]
                if engine == plugin:
                    # Pinned register pairs for CASPAL or the fallback LDAXP.
                    word = 0x4878ff9a if lse else 0xc87fc790
                    if word.to_bytes(4, "little") not in code:
                        raise AssertionError(f"missing {feature} lowering on {target}")
                for mask in (0, 1, 1 << 127, (1 << 128) - 1):
                    execute(code, initial, initial ^ mask, replacement, lse)
        print(f"{target}: both backends returned and stored the correct 128-bit pairs")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

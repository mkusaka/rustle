"""Execute portable native cmpxchg16b probes under Win64 and SysV ABIs."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_X86, UC_MODE_64
import unicorn.x86_const as reg

bodies = runpy.run_path(str(Path(__file__).with_name("x64_probe.py")))["bodies"]
base = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]

SOURCE = b"""#![feature(adt_const_params,intrinsics,rustc_attrs,auto_traits)]
#![allow(incomplete_features)]
""" + base + b"""
#[lang="destruct"] pub trait Destruct {}
#[lang="freeze"] pub unsafe auto trait Freeze {}
#[lang="const_param_ty"] pub trait ConstParamTy {}
pub enum Ordering { Relaxed, Release, Acquire, AcqRel, SeqCst }
impl ConstParamTy for Ordering {}
impl ConstParamTy for bool {}
impl Copy for u128 {}
use Ordering::SeqCst;
#[rustc_intrinsic]
pub unsafe fn atomic_cxchg<T,const A:Ordering,const B:Ordering>(p:*mut T,old:T,new:T)->(T,bool);
#[rustc_intrinsic]
pub unsafe fn atomic_load<T,const A:Ordering,const V:bool>(p:*const T)->T;
#[rustc_intrinsic]
pub unsafe fn atomic_store<T,const A:Ordering,const V:bool>(p:*mut T,val:T);
#[rustc_intrinsic]
pub unsafe fn atomic_xadd<T,U,const A:Ordering>(p:*mut T,val:U)->T;
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read_load(p:*mut u128,_x:*mut u128,out:*mut u128) {
    unsafe { *out = atomic_load::<_,{SeqCst},false>(p); }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read_store(p:*mut u128,x:*mut u128,_out:*mut u128) {
    unsafe { atomic_store::<_,{SeqCst},false>(p,*x); }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read_add(p:*mut u128,x:*mut u128,out:*mut u128) {
    unsafe { *out = atomic_xadd::<_,_,{SeqCst}>(p,*x); }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read_cas(p:*mut u128,x:*mut u128,out:*mut u128) {
    unsafe { *out = atomic_cxchg::<_,{SeqCst},{SeqCst}>(p,*x,*out).0; }
}
"""


def run(code, win64, values):
    start, end, data, stack = 0x10000, 0x20000, 0x30000, 0x4ff08
    cpu = Uc(UC_ARCH_X86, UC_MODE_64)
    cpu.mem_map(start, 0x40000)
    cpu.mem_write(start, bytes(code))
    cpu.mem_write(stack, end.to_bytes(8, "little"))
    cpu.reg_write(reg.UC_X86_REG_RSP, stack)
    cpu.reg_write(reg.UC_X86_REG_RBX, 0x1122334455667788)
    for i, name in enumerate(("RCX", "RDX", "R8") if win64 else ("RDI", "RSI", "RDX")):
        addr = data + i * 16
        cpu.reg_write(getattr(reg, f"UC_X86_REG_{name}"), addr)
        cpu.mem_write(addr, values[i].to_bytes(16, "little"))
    cpu.emu_start(start, end, count=2000)
    assert cpu.reg_read(reg.UC_X86_REG_RIP) == end
    assert cpu.reg_read(reg.UC_X86_REG_RSP) == stack + 8
    assert cpu.reg_read(reg.UC_X86_REG_RBX) == 0x1122334455667788
    return tuple(int.from_bytes(cpu.mem_read(data + i * 16, 16), "little") for i in range(3))


def check(compiler, plugin, target, flags, output):
    cmd = [compiler, f"-Zcodegen-backend={plugin}", "--edition=2024", "--crate-type=lib",
           "--target", target, "-Cpanic=abort", *flags]
    subprocess.run([*cmd, "--emit=obj", "-o", output, "-"], input=SOURCE, check=True, timeout=60)
    code = {}
    for name, body, sites in bodies(output.read_bytes()):
        if name.startswith("read_"):
            if sites or name in code:
                raise AssertionError((target, name, sites))
            code[name] = body
    initial = 0x123456789abcdef0ffffffffffffffff
    new = 0xfedcba9876543210123456789abcdef0
    for name, x, updated, result in [
        ("load", 0, initial, initial), ("store", 1, 1, new),
        ("add", 1, initial + 1, initial), ("cas", initial, new, initial),
        ("cas", initial - 1, initial, initial),
    ]:
        actual = run(code["read_" + name], "windows" in target, (initial, x, new))
        assert actual == (updated, x, result), (target, name, actual)
    print(target, flags, "native load/store/add/CAS matched")


if __name__ == "__main__":
    compiler, plugin = sys.argv[1:]
    targets = subprocess.check_output([compiler, "--print=target-list"], text=True).splitlines()
    count = 0
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "probe.o"
        for target in targets:
            if not target.startswith("x86_64"):
                continue
            cfg = subprocess.check_output([compiler, f"-Zcodegen-backend={plugin}",
                                           "--target", target, "--print=cfg"], text=True)
            if 'target_feature="cmpxchg16b"' in cfg.splitlines():
                check(compiler, plugin, target, [], output)
                count += 1
        if count != 12:
            raise AssertionError(f"expected 12 built-in cmpxchg16b targets, got {count}")
        for target in ("x86_64-win7-windows-gnu", "x86_64-unknown-linux-gnu"):
            check(compiler, plugin, target, ["-Ctarget-feature=+cmpxchg16b"], output)

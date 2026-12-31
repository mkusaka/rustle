"""Run BE8 atomic operations against an independently supplied GNU BE8 runtime."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_BIG_ENDIAN
from unicorn import arm64_const as reg

BASE = runpy.run_path(str(Path(__file__).with_name("test-aarch64-cas.py")))["SOURCE"]
BASE = BASE.rpartition(b"#[unsafe(no_mangle)]")[0]
BASE += b"impl ConstParamTy for bool {}\n"
ORDERS = {"Relaxed": "relax", "Acquire": "acq", "Release": "rel", "SeqCst": "acq_rel"}
OPERATIONS = {"cxchg": "cas", "xchg": "swp", "xadd": "ldadd", "xsub": "ldadd",
              "and": "ldclr", "or": "ldset", "xor": "ldeor"}


def cases():
    return product((1, 2, 4, 8), OPERATIONS, ORDERS)


def source():
    items = [BASE.decode()]
    for op in OPERATIONS:
        if op == "cxchg":
            continue
        t, x = ("T", "T") if op == "xchg" else ("T,U", "U")
        items.append(f"#[rustc_intrinsic] unsafe fn atomic_{op}<{t},const A:Ordering>(p:*mut T,x:{x})->T;")
    for size, op, order in cases():
        ty = f"u{8 * size}"
        args = f"_,{{Ordering::{order}}}"
        if op == "cxchg":
            call = f"atomic_cxchg::<{args},{{Ordering::Relaxed}}>(p,x,_y).0"
        else:
            call = f"atomic_{op}::<{'' if op == 'xchg' else '_,'}{args}>(p,x)"
        items.append(f"""#[unsafe(no_mangle)]
pub unsafe extern "C" fn test_{op}{size}_{order}(p:*mut {ty},x:{ty},_y:{ty})->{ty} {{
    unsafe {{ {call} }}
}}""")
    return "\n".join(items).encode()


def execute(path, lse):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_BIG_ENDIAN)
    cpu.ctl_set_cpu_model(reg.UC_CPU_ARM64_MAX if lse else reg.UC_CPU_ARM64_A53)
    cpu.mem_map(0x10000, 0x800000)
    with path.open("rb") as f:
        elf = ELFFile(f)
        for segment in elf.iter_segments():
            if segment["p_type"] == "PT_LOAD":
                cpu.mem_write(segment["p_vaddr"], segment.data())
        symbols = {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols()}
    end, data, stack = 0x20000, 0x30000, 0x50000

    def call(name, *args):
        for i, value in enumerate(args):
            cpu.reg_write(reg.UC_ARM64_REG_X0 + i, value)
        cpu.reg_write(reg.UC_ARM64_REG_SP, stack)
        cpu.reg_write(reg.UC_ARM64_REG_LR, end)
        cpu.emu_start(symbols[name], end, count=3000)
        assert cpu.reg_read(reg.UC_ARM64_REG_PC) == end
        assert cpu.reg_read(reg.UC_ARM64_REG_SP) == stack
        return cpu.reg_read(reg.UC_ARM64_REG_X0)

    if lse:
        call("__rust_enable_lse")
    for size, op, order in cases():
        name = f"test_{op}{size}_{order}"
        mask = (1 << (8 * size)) - 1
        old, x = 0xfedcba98765432e1 & mask, 0x123456789abcdef3 & mask
        for v in ([old, x] if op == "cxchg" else [x]):
            expected = {"cxchg": x if old == v else old, "xchg": x,
                        "xadd": old + x, "xsub": old - x, "and": old & x,
                        "or": old | x, "xor": old ^ x}[op] & mask
            guard = bytes.fromhex("feedface")
            cpu.mem_write(data - 4, guard + old.to_bytes(size, "big") + guard)
            assert call(name, data, v, x) & mask == old, name
            assert cpu.mem_read(data - 4, size + 8) == guard + expected.to_bytes(size, "big") + guard, name


def unsupported(op):
    ty = "i128" if op in ("min", "max", "cxchgweak") else "u128"
    order = "{Ordering::SeqCst}"
    decl = f"#[rustc_intrinsic] unsafe fn atomic_{op}"
    if op in ("cxchg", "cxchgweak"):
        decl += "<T,const A:Ordering,const B:Ordering>(p:*mut T,x:T,y:T)->(T,bool);"
        if op == "cxchg":
            decl = ""
        call = f"atomic_{op}::<_,{order},{order}>(p,1,2)"
    elif op in ("load", "store"):
        decl += "<T,const A:Ordering,const V:bool>"
        decl += "(p:*const T)->T;" if op == "load" else "(p:*mut T,x:T);"
        call = f"atomic_{op}::<_,{order},false>(p{',1' if op == 'store' else ''})"
    else:
        extra = op in ("xadd", "xsub", "and", "or", "xor", "nand")
        decl += f"<T,{'U,' if extra else ''}const A:Ordering>(p:*mut T,x:{'U' if extra else 'T'})->T;"
        call = f"atomic_{op}::<_,{'_,' if extra else ''}{order}>(p,1{ty})"
    return BASE + f"""
{decl}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn bad(p:*mut {ty}) {{ unsafe {{ {call}; }} }}
""".encode()


def main(compiler, plugin, archive, tmp):
    expected = {f"__aarch64_{OPERATIONS[op]}{size}_{ORDERS[order]}" for size, op, order in cases()}
    assert len(expected) == 96
    for os_name in ("linux-gnu", "linux-musl"):
        target = "aarch64_be-unknown-" + os_name
        cmd = [compiler, f"-Zcodegen-backend={plugin}", "--target", target,
               "--crate-type=lib", "--edition=2024", "-Cpanic=abort", "--emit=obj", "-o", "probe.o", "-"]
        if plugin != "llvm":
            for op in (*OPERATIONS, "cxchgweak", "load", "store", "nand", "min", "max", "umin", "umax"):
                result = subprocess.run(cmd, input=unsupported(op), cwd=tmp, capture_output=True, timeout=60)
                assert result.returncode and b"big-endian AArch64 atomics require at most 64 bits" in result.stderr, (
                    target, op, result.stderr)
            print(target, "rejected all 15 unsupported 128-bit atomic operations")
        for flags in ([], ["-Ctarget-feature=-outline-atomics"], ["-Ctarget-feature=+outline-atomics"]):
            subprocess.run([*cmd, *flags], input=source(), cwd=tmp, check=True, timeout=90)
            names = subprocess.check_output(["aarch64-linux-gnu-nm", "-u", "probe.o"], cwd=tmp, text=True)
            actual = {s for s in names.split() if s.startswith("__aarch64_")}
            outlined = not flags or "+" in flags[0]
            assert actual == (expected if outlined else set()), (target, flags, expected ^ actual)
            subprocess.run(["aarch64-linux-gnu-ld", "-EB", "-static", "--gc-sections", "-e", "test_xchg1_Acquire",
                            *[f"-utest_{op}{size}_{order}" for size, op, order in cases()],
                            "-u", "__rust_enable_lse", "probe.o", archive, "-o", "probe"],
                           cwd=tmp, check=True, timeout=60)
            for lse in (False, True):
                execute(tmp / "probe", lse)
            print(target, flags, len(actual), "helpers, all widths and both CPU paths passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        main(Path(sys.argv[1]).resolve(strict=True), sys.argv[2],
             Path(sys.argv[3]).resolve(strict=True), Path(directory))

"""Cross-check AArch64 va_list register saves and stack progression under Unicorn."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

mixed = runpy.run_path(str(Path(__file__).with_name("test-aarch64-mixed.py")))
PRELUDE = '#![feature(intrinsics,rustc_attrs,auto_traits)]\n' + mixed["SOURCE"].decode() + """
#[lang="destruct"] pub trait Destruct {}
#[lang="freeze"] pub unsafe auto trait Freeze {}
#[lang = "va_list"]
#[repr(C)] pub struct VaList<'a> {
  pub stack:*mut u8,
  #[cfg(not(any(target_vendor="apple",windows,target_os="uefi")))] pub gr_top:*mut u8,
  #[cfg(not(any(target_vendor="apple",windows,target_os="uefi")))] pub vr_top:*mut u8,
  #[cfg(not(any(target_vendor="apple",windows,target_os="uefi")))] pub gr_offs:i32,
  #[cfg(not(any(target_vendor="apple",windows,target_os="uefi")))] pub vr_offs:i32,
  pub phantom:[&'a u8;0],
}
#[rustc_intrinsic] pub const unsafe fn va_arg<T>(ap:&mut VaList<'_>)->T;
"""
FP = [0xfff8000011223344, 0x7ff8000044332211]
GP = [mixed["FIRST"], mixed["SECOND"]]


def fixture():
    src = [PRELUDE]
    cases = []
    for fixed, pattern in product((1, 7, 9, 14, 19), ("i32", "f64", "mixed")):
        key = f"{pattern}_{fixed}"
        tys = ["i32", "f64", "u64", "f64"] * 9 if pattern == "mixed" else [pattern] * 33
        sig = ",".join(tys[:fixed])
        named = ",".join(f"a{i}:{ty}" for i, ty in enumerate(tys[:fixed]))
        vals = []
        expected = []
        counts = {"f64":0, "i32":0, "u64":0}
        for ty in tys:
            i = counts[ty] % 2
            counts[ty] += 1
            vals.append(f"d{i}" if ty == "f64" else f"n{i} as {ty}")
            expected.append(FP[i] if ty == "f64" else ((GP[i] & 0xffffffff) ^ 0x80000000) - 0x80000000 & 0xffffffffffffffff if ty == "i32" else GP[i])
        for result in ("u64", "f64"):
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}_{result}(
    sink:unsafe extern "C" fn({sig}, ...)->{result}, _dummy:u64, n0:u64, n1:u64, d0:f64, d1:f64
) -> {result} {{unsafe {{ sink({','.join(vals)}) }} }}
""")
        reads = ""
        for i in range(fixed, min(len(tys), fixed + 17)):
            ty = tys[i]
            result = "f64" if ty == "f64" else "u64"
            reads += f"let v{i}:{ty}=unsafe{{va_arg(&mut ap)}};\n"
            recv = f"read_{key}_{i}"
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {recv}({named},mut ap:...)->{result} {{
    {reads} v{i} as {result}
}}
""")
            cases.append((f"send_{key}_{result}", recv, result, expected[i]))
    return "\n".join(src).encode(), cases


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    source, cases = fixture()
    for target in mixed["TARGETS"][:2]:
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, source)
        for label, sender, receiver in (("control", stock, stock), ("send", rustle, stock), ("receive", stock, rustle)):
            for send, recv, result, expected in cases:
                actual = mixed["execute"](sender[send], receiver[recv], FP, result)
                if actual != expected:
                    raise AssertionError(f"{target} {label} {recv} {actual:#x} != {expected:#x}")
        print(f"{target} passed {2 * len(cases)} variadic calls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

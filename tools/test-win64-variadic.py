"""Compare x86-64 C varargs and va_list against the stock compiler."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

h = runpy.run_path(str(Path(__file__).with_name("test-x64-aggregate.py")))
PRELUDE = '#![feature(intrinsics,rustc_attrs,auto_traits,repr_simd,simd_ffi)]\n' + h["SOURCE"].decode() + """
#[lang="destruct"] pub trait Destruct {}
#[lang="freeze"] pub unsafe auto trait Freeze {}
#[lang = "va_list"]
#[repr(C)] pub struct VaList<'a> {
    #[cfg(not(windows))] pub gp_offset:i32,
    #[cfg(not(windows))] pub fp_offset:i32,
    pub stack:*mut u8,
    #[cfg(not(windows))] pub save:*mut u8,
    pub phantom:[&'a u8;0],
}
#[rustc_intrinsic] pub const unsafe fn va_arg<T>(ap:&mut VaList<'_>)->T;
"""


def fixture():
    src = [PRELUDE]
    cases = []
    for fixed, pattern in product((1, 2, 3, 4, 5, 7), ("floats", "mixed", "wide")):
        key = f"{fixed}_{pattern}"
        types = {"floats": ["f64", "f64"], "mixed": ["u64", "f64", "u32", "f64"],
                 "wide": ["f64", "u128", "u64", "f64"]}[pattern] * 8
        sig = ",".join(f"a{i}:{ty}" for i, ty in enumerate(types[:fixed]))
        args = []
        expected = []
        alt = False
        for ty in types[:fixed+8]:
            if ty == "f64":
                args.append("hi" if alt else "lo")
                expected.append(h["HIGH"] if alt else h["LOW"])
                alt = not alt
            else:
                args.append("n as " + ty)
                expected.append(h["VALUE"] & 0xffffffff if ty == "u32" else h["VALUE"])
        for result in ("u64", "f64"):
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}_{result}(
    sink:unsafe extern "C" fn({sig}, ...)->{result}, n:u64, lo:f64, hi:f64
) -> {result} {{unsafe {{ sink({','.join(args)}) }} }}
""")
        reads = ""
        for i, ty in enumerate(types[:fixed+8]):
            result = "f64" if ty == "f64" else "u64"
            if i >= fixed:
                reads += f"let a{i}:{ty}=unsafe{{va_arg(&mut ap)}};\n"
            elif i < fixed - 1:
                continue
            recv = f"read_{key}_{i}"
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {recv}({sig},mut ap:...)->{result} {{
    {reads} a{i} as {result}
}}
""")
            cases.append((f"send_{key}_{result}", recv, result, expected[i]))
    src.append("#[repr(C)] pub struct Record { word:u64, low:f64, high:f64 }")
    for count in range(1, 5):
        args = ",".join(["lo", "hi", "lo", "hi"][:count])
        reads = "let _:f64=unsafe{va_arg(&mut ap)};" * max(0, count - 2)
        result = "named" if count == 1 else "unsafe{va_arg(&mut ap)}"
        src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_short_{count}(
    sink:unsafe extern "C" fn(f64, ...)->f64, n:u64, lo:f64, hi:f64
) -> f64 {{unsafe {{ sink({args}) }} }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_short_{count}(named:f64,mut ap:...)->f64 {{
    {reads} {result}
}}
""")
        expected = h["LOW"] if count % 2 else h["HIGH"]
        cases.append((f"send_short_{count}", f"read_short_{count}", "f64", expected))
    src.append("""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_record(low:f64, mut ap:...) -> Record {
    let high:f64 = unsafe{va_arg(&mut ap)};
    let word:u64 = unsafe{va_arg(&mut ap)};
    Record{word, low, high}
}
""")
    for field, result, expected in (("word", "u64", h["VALUE"]), ("low", "f64", h["LOW"]),
                                    ("high", "f64", h["HIGH"])):
        src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_record_{field}(
    sink:unsafe extern "C" fn(f64, ...)->Record, n:u64, lo:f64, hi:f64
) -> {result} {{unsafe {{ sink(lo, hi, n).{field} }} }}
""")
        cases.append((f"send_record_{field}", "read_record", result, expected))
    # On Windows the hidden Record result consumes RCX. The named vector
    # takes a pointer slot, and prepare_va_list appends the remaining GPRs
    # plus a stack cursor. Exercise both a mixed and an all-stack suffix.
    src.append("#[repr(simd)] pub struct V([u64;2]);")
    for count in range(6):
        named = "".join(f"a{i}:u64," for i in range(count))
        src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_vector_{count}(
    {named}fixed:V, mut ap:...
) -> Record {{
    let low:f64 = unsafe {{va_arg(&mut ap)}};
    let high:f64 = unsafe {{va_arg(&mut ap)}};
    let word:u64 = unsafe {{va_arg(&mut ap)}};
    Record {{word, low, high}}
}}
""")
        for field, result, expected in (("word", "u64", h["VALUE"]), ("low", "f64", h["LOW"]),
                                        ("high", "f64", h["HIGH"])):
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_vector_{count}_{field}(
    sink:unsafe extern "C" fn({"u64,"*count}V,...)->Record, n:u64, lo:f64, hi:f64
) -> {result} {{unsafe {{ sink({"n,"*count}V([n,n]),lo,hi,n).{field} }} }}
""")
            cases.append((f"send_vector_{count}_{field}", f"read_vector_{count}", result, expected))
    # Direct XMM results leave slot zero to the named SIMD pointer. Check
    # every remaining register count, then cross the stack boundary with
    # a named double before the variadic double.
    src.append("""
#[repr(simd)] pub struct Floats([f64;2]);
#[repr(C)] pub struct Fields { low:f64, high:f64 }
""")
    for count in range(6):
        ints = max(0, count - 1)
        named = "".join(f"a{i}:u64," for i in range(ints))
        named += "low:f64," if count else ""
        types = "u64," * ints + ("f64," if count else "")
        first = "" if count else "let low:f64 = unsafe {va_arg(&mut ap)};"
        src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_direct_{count}(
    fixed:V, {named}mut ap:...
) -> Floats {{
    {first}
    let high:f64 = unsafe {{va_arg(&mut ap)}};
    Floats([low,high])
}}
""")
        for field, expected in (("low", h["LOW"]), ("high", h["HIGH"])):
            src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_direct_{count}_{field}(
    sink:unsafe extern "C" fn(V,{types}...)->Floats, n:u64, lo:f64, hi:f64
) -> f64 {{ unsafe {{
    let pair = sink(V([n,n]),{"n,"*ints}lo,hi);
    (*(&raw const pair as *const Fields)).{field}
}} }}
""")
            cases.append((f"send_direct_{count}_{field}", f"read_direct_{count}", "f64", expected))
    return "\n".join(src).encode(), cases


def main(compiler, plugin):
    sysroot = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (sysroot / "lib/rustlib").glob("*/bin/llvm-objdump")
    source, cases = fixture()
    targets = ("x86_64-pc-windows-msvc", "x86_64-pc-windows-gnu", "x86_64-pc-windows-gnullvm",
               "x86_64-apple-darwin", "x86_64-unknown-freebsd", "x86_64-unknown-netbsd",
               "x86_64-unknown-openbsd", "x86_64-unknown-dragonfly", "x86_64-linux-android",
               "x86_64-unknown-illumos", "x86_64-pc-solaris", "x86_64-unknown-fuchsia",
               "x86_64-unknown-redox", "x86_64-unknown-haiku", "x86_64-unknown-hurd-gnu")
    for target in targets:
        stock = h["compile_code"](compiler, objdump, target, "llvm", source)
        rustle = h["compile_code"](compiler, objdump, target, plugin, source)
        for label, sender, receiver in (("control", stock, stock), ("send", rustle, stock), ("receive", stock, rustle)):
            for send, recv, result, expected in cases:
                actual = h["execute"](sender[send], receiver[recv], result, "windows" in target, 16)
                if actual != expected:
                    raise AssertionError(f"{target} {label} {recv} {actual:#x} != {expected:#x}")
        print(f"{target} passed {len(cases)*2} variadic cross-calls and {len(cases)} controls")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))

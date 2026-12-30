"""Check named AAPCS64 SIMD arguments and the following variadic scalars."""
from itertools import product
from pathlib import Path
import runpy
import subprocess
import sys

h = runpy.run_path(str(Path(__file__).with_name("test-aarch64-valist.py")))
mixed = h["mixed"]
TAIL = 0x7ff8000034567890


def vectors(windows=False):
    src = ["#![feature(repr_simd, simd_ffi, f16, f128)]\n" + h["PRELUDE"]]
    cases = []
    elements = ("u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64", "f16", "f32", "f64")
    shapes = list(product(elements, (64, 128)))
    shapes.extend((("f32", 32), ("f16", 32), ("f128", 128)))
    if not windows:
        shapes.append(("f16", 16))
    if windows:
        narrow = ((1, 8), (1, 16), (1, 32), (2, 8), (2, 16), (4, 8))
        shapes.extend((f"{sign}{bits}", n * bits) for sign, (n, bits) in product("ui", narrow))
    for elt, width in shapes:
        ty = f"V{width}{elt}"
        bits = int(elt[1:])
        count = width // bits
        src.append(f"#[repr(simd)] pub struct {ty}([{elt}; {count}]);")
        src.append(f"impl Copy for {ty} {{}}")
        # LLVM widens narrow integer lanes individually. Poison unused
        # bits on entry and compare only the ABI-defined bits on return.
        carrier = max(width, 64)
        stride = bits if elt.startswith("f") else carrier // count
        mask = sum(((1 << bits) - 1) << (j * stride) for j in range(count))
        word = 0x102030405060708090a0b0c0d0e0f101 & ((1 << carrier) - 1)
        values = [word, word ^ 0xff, TAIL]
        # Test the last register and the first spill for each lane type.
        prefix = (1, 7, 8, 9, 10) if elt in ("u8", "u32", "f32") else (8, 9)
        if width <= 32 and not windows:
            # Consecutive narrow floating vectors test the stack stride.
            prefix = range(7, 14)
        if windows:
            # Until all GPRs are used, keep the named vectors in registers.
            prefix = (1, 7, 8) if elt in ("u8", "u32", "f32", "f128") else (8,)
            if width < 64:
                prefix = (1, 8)
        prefixes = list(product((0, 7, 9) if windows else (7, 9), prefix))
        if windows and (elt, width) in (
            ("f128", 128), ("u8", 128), ("u8", 64), ("f16", 32),
            ("f32", 32), ("u64", 64), ("u8", 8), ("f64", 64),
        ):
            # Include odd spills before a 128-bit vector and adjacent spills
            # of narrow vectors. Check both the value and the next va_arg.
            prefixes.extend(product((8, 9, 10), (9, 10, 11)))
        for gp, fp in prefixes:
            key = f"{ty}_{gp}_{fp}"
            fields = [f"g{i}:u64" for i in range(gp)] + [f"f{i}:{ty}" for i in range(fp)]
            inputs = ["word"] * gp + ["first"] * (fp - 1) + ["value", "tail", "last"]
            extra = ""
            payload = values
            if windows and gp == fp == 7:
                # A quad and seven vectors exactly fill v0..v7.
                fields.insert(gp, "q:f128")
                inputs.insert(gp, "quad")
                extra = "quad:f128,"
                payload = values + [0x4001000000000000123456789abcdef0]
            sig = ", ".join(fields)
            args = ", ".join(inputs)
            for result, expr, register, expected in (
                (ty, f"f{fp - 1}", f"f{carrier}", values[1] & mask),
                ("f64", "tail", "f64", TAIL),
                ("u64", "last", "u64", mixed["FIRST"]),
            ):
                sender, recv = f"send_{key}_{result}", f"read_{key}_{result}"
                src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {sender}(
    sink: unsafe extern "C" fn({sig}, ...) -> {result}, word:u64, last:u64,
    first:{ty}, value:{ty}, tail:f64,{extra}
) -> {result} {{ unsafe {{ sink({args}) }} }}
#[unsafe(no_mangle)] pub unsafe extern "C" fn {recv}({sig},mut ap:...)->{result}{{
    let tail:f64=unsafe{{va_arg(&mut ap)}};
    let last:u64=unsafe{{va_arg(&mut ap)}};
    {expr}
}}
""")
                keep = mask if result == ty else (1 << 64) - 1
                cases.append((sender, recv, payload, register, expected, keep))
    # A SIMD vector of one i128 or u128 uses a pair of GPRs. Check
    # both halves and the next unnamed word, including odd prefixes
    # and prefixes that force the pair onto the stack.
    src.append("""
#[rustc_intrinsic] pub const unsafe fn transmute<T,U>(a:T)->U;
#[repr(C)] pub struct Pair(u64,u64);
""")
    for elem in ("i128", "u128"):
        ty = f"V{elem}"
        src.append(f"#[repr(simd)] pub struct {ty}([{elem}; 1]);")
        for n in range(11):
            sig = ", ".join([f"g{i}:u64" for i in range(n)] + [f"v:{ty}"])
            args = ", ".join(["a"] * n + ["v", "c"])
            for part, expected in enumerate((mixed["FIRST"], mixed["LAST"], mixed["SECOND"])):
                recv = f"read_{ty}_{n}_{part}"
                send = f"send_{ty}_{n}_{part}"
                value = f"unsafe {{ transmute::<{ty}, Pair>(v) }}.{part}" if part < 2 else "unsafe { va_arg(&mut ap) }"
                src.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn {send}(
    sink:unsafe extern "C" fn({sig}, ...) -> u64, a:u64, b:u64, c:u64
) -> u64 {{
    let v: {ty} = unsafe {{ transmute(Pair(b, a)) }};
    unsafe {{ sink({args}) }}
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn {recv}({sig}, mut ap:...) -> u64 {{ {value} }}
""")
                cases.append((send, recv, [], "u64", expected, (1 << 64) - 1))
    return "\n".join(src).encode(), cases


def check_windows(compiler, plugin, target):
    reject = runpy.run_path(str(Path(__file__).with_name("test-aarch64-va-half.py")))["reject"]
    # Include one-lane vectors, which CLIF carries in scalar types.
    for elt, count in (("f16", 2), ("f32", 1), ("u8", 2), ("u32", 2), ("u32", 4), ("u64", 1), ("f64", 1), ("f128", 1)):
        prelude = "#![feature(repr_simd, simd_ffi, f128, f16)]\n" + h["PRELUDE"] + f"""
#[repr(simd)] pub struct V([{elt}; {count}]);
impl Copy for V {{}}
#[repr(C)] pub struct Pair(V, V);
"""
        invalid = [
            (["u64"], ["word", "v"]),
            (["V"] * 9, ["v"] * 9 + ["word"]),
            (["f128"] + ["V"] * 8, ["0.0"] + ["v"] * 8 + ["word"]),
        ]
        if elt == "f128":
            # A later integer cannot repair an earlier spill into va_list.
            invalid += [
                (["u64"] * 7 + ["V"] * 9 + ["u64"], ["word"] * 7 + ["v"] * 9 + ["word", "word"]),
                (["u64"] * 7 + ["V"] * 7 + ["Pair"], ["word"] * 7 + ["v"] * 7 + ["Pair(v, v)", "word"]),
            ]
        if count * int(elt[1:]) >= 64:
            invalid += [
                (["u64"], ["word", "Pair(v, v)"]),
                (["V"] * 7 + ["Pair"], ["v"] * 7 + ["Pair(v, v)", "word"]),
            ]
        for fields, args in invalid:
            sig = ", ".join(f"p{i}:{t}" for i, t in enumerate(fields))
            send = prelude + f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn send(sink: unsafe extern "C" fn({sig}, ...) -> u64, v:V, word:u64) -> u64 {{
    unsafe {{ sink({", ".join(args)}) }}
}}
"""
            reject(compiler, plugin, target, send, b"unsupported AArch64 variadic argument class")
            if fields != ["u64"]:
                read = prelude + f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read({sig}, mut ap: ...) -> u64 {{ unsafe {{ va_arg(&mut ap) }} }}
"""
                reject(compiler, plugin, target, read, b"unsupported Windows ARM64 fixed parameter")


def main(compiler, plugin):
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    objdump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    targets = (
        "aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl", "aarch64-unknown-freebsd",
        "aarch64-apple-darwin", "aarch64-apple-ios-sim",
        "aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm", "aarch64-uwp-windows-msvc",
    )
    for target, level in product(targets, (0, 3)):
        windows = "windows" in target
        if windows and level == 0:
            check_windows(compiler, plugin, target)
        source, cases = vectors(windows)
        flag = f"-Copt-level={level}"
        stock = mixed["compile_code"](compiler, objdump, target, "llvm", source, flag)
        rustle = mixed["compile_code"](compiler, objdump, target, plugin, source, flag)
        for label, sender, receiver in (
            ("control", stock, stock), ("send", rustle, stock), ("receive", stock, rustle),
        ):
            for send, recv, values, result, expected, mask in cases:
                actual = mixed["execute"](sender[send], receiver[recv], values, result) & mask
                if actual != expected:
                    raise AssertionError((target, level, label, recv, hex(actual), hex(expected)))
        print(f"{target} O{level}: {len(cases)} controls and {2 * len(cases)} mixed variadic SIMD calls passed")


if __name__ == "__main__":
    main(*(str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:]))

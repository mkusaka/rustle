"""Mix pinned rustc and Rustle on the AArch64 Linux preserve-none ABI."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

TARGET = "aarch64-unknown-linux-gnu"
FEATURES = """#![feature(f16, f128, rust_preserve_none_cc, explicit_tail_calls)]
#![allow(incomplete_features)]
"""


def fixture():
    provider = [FEATURES, """
#[inline(never)]
pub extern "rust-preserve-none" fn fail(n: u64) -> u64 {
    if n == 17 { std::panic::panic_any(n); }
    n
}
"""]
    caller = ["""#![feature(rust_preserve_none_cc)]
fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    let err = std::panic::catch_unwind(|| provider::fail(17)).unwrap_err();
    assert_eq!(err.downcast_ref::<u64>(), Some(&17));
    assert_eq!(provider::fail(19), 19);
"""]
    # Check the non-monotone GP order, both sides of the register/stack
    # split, an existing FP spill before a split, and aligned full spills.
    for n in (1, 8, 16, 21, 22, 23, 24, 25):
        args = [(f"x{i}", "u64", str(101 + i)) for i in range(n)]
        if n == 23:
            args.extend((f"d{i}", "f64", f"{i}.5") for i in range(9))
        args.extend([("wide", "u128", "0xfeed_face_abcd_4321_0102_0304_fabc_de76"),
                     ("last", "u32", "777")])
        params = ", ".join(f"{v}: {ty}" for v, ty, _ in args)
        values = ", ".join(value for _, _, value in args)
        checks = " && ".join(f"{v} == {value}" for v, _, value in args)
        provider.append(f"""
#[inline(never)]
pub extern "rust-preserve-none" fn f{n}({params}) -> u128 {{
    assert!({checks});
    wide ^ last as u128
}}
""")
        expected = f"{args[-2][2]}u128 ^ 777"
        caller.append(f"""
    assert_eq!(provider::f{n}({values}), {expected});
    let fp = std::hint::black_box(provider::f{n} as extern "rust-preserve-none" fn({', '.join(t for _, t, _ in args)}) -> u128);
    assert_eq!(fp({values}), {expected});
""")
    # A wide scalar, a split pointer/length pair and 16-bit floats can use
    # different register banks. Run through both banks before spilling.
    for name, n, scalar in [("half", 22, "f16"), ("quad", 23, "f128"), ("single", 24, "f32")]:
        args = [(f"x{i}", "u64", str(301 + i)) for i in range(n)]
        args.extend((f"d{i}", scalar, f"{i}.5") for i in range(9))
        args.extend([("slice", "&[u8]", "&[8, 13, 21]"), ("end", "i16", "-4095")])
        params = ", ".join(f"{v}: {ty}" for v, ty, _ in args)
        values = ", ".join(value for _, _, value in args)
        checks = " && ".join(f"{v} == {value}" for v, _, value in args)
        provider.append(f"""
#[inline(never)]
pub extern "rust-preserve-none" fn {name}({params}) -> ({scalar}, i16) {{
    assert!({checks});
    (d8, end)
}}
""")
        caller.append(f"""
    let (last, end) = provider::{name}({values});
    assert!(last == 8.5 && end == -4095);
""")
    # Hidden pointer in x20. Indirect sibling transfer needs a scratch
    # register distinct from every argument, in particular x9.
    params = ", ".join(f"x{i}: u64" for i in range(26))
    names = ", ".join(f"x{i}" for i in range(26))
    values = ", ".join(str(i + 200) for i in range(26))
    provider.append(f"""
#[inline(never)]
pub extern "rust-preserve-none" fn result({params}) -> [u64; 26] {{
    [{names}]
}}

#[inline(never)]
pub extern "rust-preserve-none" fn relay({params}) -> [u64; 26] {{
    let f = std::hint::black_box(result as extern "rust-preserve-none" fn({', '.join(['u64'] * 26)}) -> [u64; 26]);
    become f({names})
}}
""")
    # Reenter the other compiler with an indirect tail call. The callback
    # and its hidden return pointer must survive reassignment of the last
    # register arguments and the stack arguments.
    callback_args = ', '.join(['u64'] * 26)
    provider.append(f"""
#[repr(transparent)]
pub struct Callback(pub extern "rust-preserve-none" fn(Callback, {callback_args}) -> [u64; 26]);

#[inline(never)]
pub extern "rust-preserve-none" fn dispatch(cb: Callback, {params}) -> [u64; 26] {{
    become (cb.0)(cb, {', '.join(f'x{i}' for i in reversed(range(26)))})
}}
""")
    caller.append(f"""
    #[inline(never)]
    extern "rust-preserve-none" fn callback(_: provider::Callback, {params}) -> [u64; 26] {{
        [{names}]
    }}
    let cb = std::hint::black_box(provider::Callback(callback));
    assert_eq!(provider::dispatch(cb, {values}), [{', '.join(str(i + 200) for i in reversed(range(26)))}]);
    assert_eq!(provider::result({values}), [{values}]);
    assert_eq!(provider::relay({values}), [{values}]);
}}
""")
    return "\n".join(provider), "\n".join(caller)


def main(compiler, plugin):
    native = f"host: {TARGET}" in subprocess.check_output([compiler, "-vV"], text=True)
    gcc = "gcc" if native else "aarch64-linux-gnu-gcc"
    prefix = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    runner = [] if native else ["qemu-aarch64", "-L", prefix]
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=120, check=True, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        provider, caller = fixture()
        Path(tmp, "provider.rs").write_text(provider)
        Path(tmp, "caller.rs").write_text(caller)
        backends = {"LLVM": "llvm", "Rustle": plugin}
        for opt in (0, 3):
            flags = [compiler, "--target", TARGET, "--edition=2024", "-Ccodegen-units=1",
                     f"-Copt-level={opt}", f"-Clinker={gcc}", "-Clink-arg=-fuse-ld=bfd"]
            for lib, backend in backends.items():
                subprocess.run([*flags, f"-Zcodegen-backend={backend}", "--crate-type=rlib",
                                "provider.rs"], **opts)
                for exe, backend in backends.items():
                    subprocess.run([*flags, f"-Zcodegen-backend={backend}", "caller.rs",
                                    "--extern", "provider=libprovider.rlib", "-o", "check"], **opts)
                    subprocess.run([*runner, "./check"], **opts)
                    print(f"{TARGET} O{opt} preserve-none {exe} caller / {lib} provider passed", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

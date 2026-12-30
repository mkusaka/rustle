"""Exercise LP64D aggregates, SIMD and over-aligned stack tails between Rust compilers."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

PRELUDE = """#![feature(portable_simd, f16)]
#![allow(improper_ctypes_definitions)]
use std::simd::Simd;
use std::hint::black_box;
"""


def fixture():
    lib = [PRELUDE]
    main = [PRELUDE, 'use aggregate::*;\nfn main() {']
    cases = []
    for a, b in [('f16', 'u8'), ('u16', 'f16'), ('f16', 'f16'), ('f16', 'f64'),
                 ('f32', 'u8'), ('u8', 'f64'), ('f64', 'f32'), ('f32', 'f32')]:
        for packed in (False, True):
            name = ("Packed" if packed else "Pair") + a + b
            layout = "C, packed" if packed else "C"
            lib.append(f'''#[repr({layout})]
#[derive(Copy, Clone, Debug, PartialEq)]
pub struct {name}(pub {a}, pub {b});''')
            cases.append((name, f'{name}(19 as {a}, 91 as {b})'))
    for t, n in [('u8', 1), ('u8', 3), ('u32', 3), ('u64', 2), ('f16', 2), ('f16', 4),
                 ('f32', 2), ('f32', 3), ('f64', 2), ('f64', 4)]:
        name = f'Simd<{t}, {n}>'
        vals = ', '.join(f'{3+i} as {t}' for i in range(n))
        cases.append((name, f'Simd::from_array([{vals}])'))
    # Each shape is both an argument and a result. Verify the incoming
    # value in the callee so that an unchanged return cannot hide a bad
    # argument location. The suffix exposes misplaced stack padding.
    count = 0
    for ty, value in cases:
        for conv in ('extern "C" ', ''):
            for gp, fp in ((0, 0), (7, 7), (8, 7), (7, 8), (9, 9)):
                sig = ', '.join(['_: u64'] * gp + ['_: f64'] * fp +
                                [f'v: {ty}', 'end: u64', 'after: f64', 'wide: u128', 'last: u64'])
                args = ', '.join(['1'] * gp + ['2.0'] * fp +
                                 ['black_box(expected)', '0x1f', '75.25', 'WIDE', '0x4a'])
                name = f'probe_{count}'
                params = ', '.join(['u64'] * gp + ['f64'] * fp + [ty, 'u64', 'f64', 'u128', 'u64'])
                label = f'{name} {ty} gp={gp} fp={fp}'
                lib.append(f'''#[inline(never)]
pub {conv}fn {name}({sig}) -> {ty} {{
    assert_eq!((end, after, wide, last), (0x1f, 75.25, WIDE, 0x4a), "{label}");
    assert_eq!(v, {value}, "argument {label}");
    black_box(v)
}}''')
                main.append(f'''    {{
        let expected: {ty} = {value};
        assert_eq!({name}({args}), expected, "direct {label}");
        let ptr: {conv}fn({params}) -> {ty} = black_box({name} as {conv}fn({params}) -> {ty});
        assert_eq!(ptr({args}), expected, "indirect {label}");
    }}''')
                count += 1
    lib.append('pub const WIDE: u128 = 0xfedcba98765432100123456789abcdef;')
    main.append('}')
    return '\n'.join(lib), '\n'.join(main), count


def main(compiler, plugin):
    lib, main_src, count = fixture()
    triple = "riscv64gc-unknown-linux-gnu"
    native = f"host: {triple}" in subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    prefix = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
    runner = [] if native else ["qemu-riscv64", "-L", prefix]
    gcc = "gcc" if native else "riscv64-linux-gnu-gcc"
    flags = [compiler, "--target", triple, "--edition=2024", f"-Clinker={gcc}",
             "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1"]
    backends = {"stock": "llvm", "rustle": plugin}
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=240, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "aggregate.rs").write_text(lib)
        Path(tmp, "main.rs").write_text(main_src)
        for level in (0, 3):
            for label, producer in backends.items():
                rlib = f"libaggregate_{label}.rlib"
                subprocess.run([*flags, f"-Zcodegen-backend={producer}", f"-Copt-level={level}",
                                "--crate-type=rlib", "aggregate.rs", "-o", rlib], check=True, **opts)
                for caller, backend in backends.items():
                    subprocess.run([*flags, f"-Zcodegen-backend={backend}", f"-Copt-level={level}",
                                    "--extern", f"aggregate={rlib}", "main.rs", "-o", "probe"], check=True, **opts)
                    subprocess.run([*runner, "./probe"], check=True, **opts)
                    print(f"RV64 {count} aggregate signatures, direct and indirect O{level}: {caller} caller, {label} library passed", flush=True)


if __name__ == "__main__":
    main(*(Path(a).resolve(strict=True) for a in sys.argv[1:]))

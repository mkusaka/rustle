"""Read Rust variadic short vectors and homogeneous quad records with GNU C."""
from itertools import product
import os
from pathlib import Path
import subprocess
import sys
import tempfile

C = """
#include <stdarg.h>
#include <stdint.h>
#include <string.h>
_Static_assert(sizeof(long double) == 16, "AAPCS64 binary128 required");
"""
RUST = """
#![feature(f128, portable_simd)]
use std::hint::black_box;
use std::simd::Simd;
#[derive(Copy, Clone)]
#[repr(C)] struct Record<const N: usize>([f128; N]);
"""


def shapes():
    for element, ctype, bits in (("u8", "uint8_t", 8), ("u32", "uint32_t", 32), ("f32", "float", 32)):
        for width in (64, 128):
            key = f"v{width}_{element}"
            typedef = f"typedef {ctype} {key}_t __attribute__((vector_size({width // 8})));"
            value = f"Simd::<{element}, {width // bits}>::from_array(std::array::from_fn(|i| (i+1) as {element}))"
            yield key, typedef, value
    for n in (1, 2, 3, 4):
        key = f"quad{n}"
        typedef = f"typedef struct {{ long double fields[{n}]; }} {key}_t;"
        value = f"Record::<{n}>(std::array::from_fn(|i| f128::from_bits(1.0f128.to_bits() + i as u128)))"
        yield key, typedef, value


def fixture():
    c = [C]
    rust = [RUST, "fn main() {"]
    count = 0
    for key, typedef, value in shapes():
        c.append(f"""
{typedef}
int check_{key}(unsigned gp, unsigned fp, const void *expected, ...) {{
    va_list ap;
    va_start(ap, expected);
    int status = 0;
    for (unsigned i=0; i<gp; i++) if (va_arg(ap, uint64_t) != 71) status |= 1;
    for (unsigned i=0; i<fp; i++) if (va_arg(ap, double) != 1.5) status |= 2;
    {key}_t v = va_arg(ap, {key}_t);
    if (memcmp(&v, expected, sizeof(v)) != 0) status |= 4;
    if (va_arg(ap, double) != -3.25) status |= 8;
    if (va_arg(ap, uint64_t) != 12345) status |= 16;
    va_end(ap);
    return status;
}}
""")
        rust.append(f"""
    unsafe extern "C" {{ fn check_{key}(gp:u32, fp:u32, expected:*const (), ...) -> i32; }}
    let value = black_box({value});
    let expected = (&raw const value).cast::<()>();
""")
        # The three named arguments consume x0..x2. Force both banks to
        # spill independently, including an odd stack word before a quad.
        for gp, fp in product((4, 6), range(3, 10)):
            args = ", ".join(["71u64"] * gp + ["1.5f64"] * fp + ["value", "-3.25f64", "12345u64"])
            rust.append(f'    assert_eq!(unsafe {{ check_{key}({gp}, {fp}, expected, {args}) }}, '
                        f'0, "{key} gp{gp} fp{fp}");')
            count += 1
    return "\n".join(c), "\n".join(rust + ["}"]), count


def main(compiler, plugin):
    target = "aarch64-unknown-linux-gnu"
    native = f"host: {target}" in subprocess.check_output([compiler, "-vV"], text=True)
    gcc = "gcc" if native else "aarch64-linux-gnu-gcc"
    prefix = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
    runner = [] if native else ["qemu-aarch64", "-L", prefix]
    c, rust, count = fixture()
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=180, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "receiver.c").write_text(c)
        Path(tmp, "caller.rs").write_text(rust)
        subprocess.run([gcc, "-O2", "-c", "receiver.c", "-o", "receiver.o"], check=True, **opts)
        for label, backend in (("LLVM", "llvm"), ("Rustle", plugin)):
            for opt in (0, 3):
                subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--target", target,
                                "--edition=2024", "-Ccodegen-units=1", f"-Copt-level={opt}", f"-Clinker={gcc}",
                                "-Clink-arg=-fuse-ld=bfd", "-Clink-arg=receiver.o", "caller.rs", "-o", "check"],
                               check=True, **opts)
                subprocess.run([*runner, "./check"], check=True, **opts)
                print(f"{target} {label} O{opt}: {count} GNU C va_arg checks passed")


if __name__ == "__main__":
    main(*(str(Path(arg).resolve(strict=True)) for arg in sys.argv[1:]))

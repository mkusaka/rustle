"""Verify binary128 C variadic calls with the GNU/Linux LP64D, AAPCS64 and x86-64 System V ABIs."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

PREFIXES = [(1, 0), (2, 1), (5, 6), (6, 7), (7, 6), (7, 7), (7, 8), (8, 7), (8, 8), (9, 9)]


def fixture():
    rust = ['''#![feature(f128)]
use std::ffi::VaList;

const BASE: u128 = 0x3ffeffedcba987650123456789abcdef;
unsafe extern "C" {
    fn check_tail(ap: VaList<'_>) -> u64;
}
''']
    c = ['''#include <float.h>
#include <stdint.h>
#include <stdarg.h>
#include <string.h>
typedef unsigned __int128 Bits;
_Static_assert(sizeof(long double) == 16 && LDBL_MANT_DIG == 113, "IEEE binary128 required");
#define BASE (((Bits)0x3ffeffedcba98765ULL << 64) | 0x0123456789abcdefULL)
static long double from_bits(Bits bits) {
    long double result;
    memcpy(&result, &bits, sizeof(result));
    return result;
}
static Bits to_bits(long double value) {
    Bits result;
    memcpy(&result, &value, sizeof(result));
    return result;
}
uint64_t check_tail(va_list ap) {
    return to_bits(va_arg(ap, long double)) == BASE+1
        && va_arg(ap, uint64_t) == 7
        && to_bits(va_arg(ap, long double)) == BASE+2
        && va_arg(ap, double) == 9.25
        && to_bits(va_arg(ap, long double)) == BASE+3
        && va_arg(ap, int) == -17;
}''']
    main = ['fn main() { unsafe {']
    count = 0
    for named in (False, True):
        for gp, fp in PREFIXES:
            key = f'{gp}_{fp}_{int(named)}'
            names = [f'i{i}' for i in range(gp)] + [f'f{i}' for i in range(fp)]
            vals = [str(i+1) for i in range(gp)] + [f'{i}.25' for i in range(fp)]
            rs = [f'{n}: {t}' for n, t in zip(names, ['u64'] * gp + ['f64'] * fp)]
            cs = [f'{t} {n}' for n, t in zip(names, ['uint64_t'] * gp + ['double'] * fp)]
            checks = [f'{n} == {v}' for n, v in zip(names, vals)]
            rsig = ', '.join(rs + (['quad: f128'] if named else []))
            csig = ', '.join(cs + (['long double quad'] if named else []))
            rargs = ', '.join(vals + (['f128::from_bits(BASE)'] if named else []))
            cargs = ', '.join(vals + (['from_bits(BASE)'] if named else []))
            rc = ' && '.join(checks + (['quad.to_bits() == BASE'] if named else []))
            cc = ' && '.join(checks + (['to_bits(quad) == BASE'] if named else []))
            last = 'quad' if named else names[-1]
            c.append(f'''extern uint64_t recv_{key}({csig}, ...);
uint64_t send_{key}(void) {{
    return recv_{key}({cargs}, from_bits(BASE+1), (uint64_t)7, from_bits(BASE+2),
        9.25, from_bits(BASE+3), -17);
}}
uint64_t read_{key}({csig}, ...) {{
    va_list ap;
    va_start(ap, {last});
    uint64_t ok = {cc} && check_tail(ap);
    va_end(ap);
    return ok;
}}''')
            rust.append(f'''unsafe extern "C" {{
    fn send_{key}() -> u64;
    fn read_{key}({rsig}, ...) -> u64;
}}
#[unsafe(no_mangle)]
unsafe extern "C" fn recv_{key}({rsig}, mut ap: ...) -> u64 {{
    unsafe {{
        ({rc} && check_tail(ap.clone()) == 1
            && ap.next_arg::<f128>().to_bits() == BASE+1
            && ap.next_arg::<u64>() == 7
            && ap.next_arg::<f128>().to_bits() == BASE+2
            && ap.next_arg::<f64>() == 9.25
            && ap.next_arg::<f128>().to_bits() == BASE+3
            && ap.next_arg::<i32>() == -17) as u64
    }}
}}''')
            main.append(f'''    assert_eq!(send_{key}(), 1, "C to Rust {key}");
    assert_eq!(read_{key}({rargs}, f128::from_bits(BASE+1), 7u64, f128::from_bits(BASE+2),
        9.25f64, f128::from_bits(BASE+3), -17i32), 1, "Rust to C {key}");''')
            count += 1
    main.append('} }')
    return '\n'.join(rust + main), '\n'.join(c), count


def main(compiler, plugin, arch):
    target = {"riscv64": "riscv64gc-unknown-linux-gnu", "aarch64": "aarch64-unknown-linux-gnu",
              "x86_64": "x86_64-unknown-linux-gnu"}[arch]
    native = f"host: {target}" in subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    gcc = "gcc" if native else f"{arch}-linux-gnu-gcc"
    guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
    runner = [] if native else [f"qemu-{arch}", "-L", guest_lib]
    rust, c, count = fixture()
    if arch == "x86_64":
        # GNU x86-64 long double uses the extended x87 format.
        c = c.replace("long double", "__float128").replace("LDBL_MANT_DIG", "__FLT128_MANT_DIG__")
    with tempfile.TemporaryDirectory() as tmp:
        def run(*cmd):
            subprocess.run(cmd, check=True, cwd=tmp, timeout=240, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "ffi.c").write_text(c)
        Path(tmp, "main.rs").write_text(rust)
        for level in (0, 3):
            run(gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", f"-O{level}", "-fPIC", "-c", "ffi.c")
            for label, backend in (("LLVM", "llvm"), ("Rustle", plugin)):
                run(compiler, "--edition=2024", "--target", target, f"-Clinker={gcc}",
                    "-Zunstable-options", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                    f"-Zcodegen-backend={backend}", f"-Copt-level={level}", "-Ccodegen-units=1",
                    "-Clink-arg=ffi.o", "-Clink-arg=-lc", "main.rs", "-o", "probe")
                run(*runner, "./probe")
                print(f"{arch} O{level} {label} and GCC passed {count} binary128 cases per direction", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve(strict=True), sys.argv[3])

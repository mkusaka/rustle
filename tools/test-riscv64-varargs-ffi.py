"""Check fixed and unnamed records in GNU C and Rust LP64D and AAPCS64 variadic calls."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

RECORDS = {
    "IF": ("u64", "f64"), "FI": ("f64", "u64"), "FF": ("f64", "f64"),
    "Aligned": ("u64", "f64"), "Singles": ("f32", "f32"),
    "Singles3": ("f32",) * 3, "Doubles3": ("f64",) * 3,
    "Half2": ("f16",) * 2, "Half3": ("f16",) * 3, "Half4": ("f16",) * 4,
    "Singles4": ("f32",) * 4, "Doubles4": ("f64",) * 4,
}
C_TYPES = {"u64": "uint64_t", "f64": "double", "f32": "float"}
PREFIXES = [(0, 0), (5, 6), (6, 7), (7, 6), (7, 7), (7, 8), (8, 7), (8, 8), (9, 9)]


def make_value(ty, seed, c=False):
    values = [str(seed + 26 * i) + ("" if c else f" as {t}") for i, t in enumerate(RECORDS[ty])]
    fields = ", ".join(values)
    return f"({ty}){{{fields}}}" if c else f"{ty}({fields})"


def check_value(ty, name, seed):
    return " && ".join(f"{name}.m{i} == {seed + 26*i}" for i in range(len(RECORDS[ty])))


def fixture(half):
    records = {ty: fields for ty, fields in RECORDS.items() if half or "f16" not in fields}
    c_types = {**C_TYPES, "f16": half}
    features = "c_variadic_int128, f16" if half else "c_variadic_int128"
    rust = [f'#![feature({features})]', 'use std::ffi::VaList;']
    c = ['''#include <stdint.h>
#include <stdarg.h>
typedef unsigned __int128 Wide;
#define WIDE (((Wide)0xfedcba9876543210ULL << 64) | 0x123456789abcdefULL)''']
    main = ['fn main() { unsafe {']
    for ty, fields in records.items():
        attr = ", align(16)" if ty == "Aligned" else ""
        cattr = " __attribute__((aligned(16)))" if ty == "Aligned" else ""
        rust.append(f'''#[repr(C{attr})]
#[derive(Copy, Clone, PartialEq)]
struct {ty}({", ".join(fields)});''')
        members = ' '.join(f'{c_types[t]} m{i};' for i, t in enumerate(fields))
        c.append(f'typedef struct{cattr} {{ {members} }} {ty};')
    rust.append('unsafe extern "C" { fn check_copy(ap: VaList<\'_>) -> u64; }')
    c.append('''uint64_t check_copy(va_list ap) {
    return va_arg(ap, Wide) == WIDE && va_arg(ap, double) == 0.75
        && va_arg(ap, uint64_t) == 0x1122334455667788ULL && va_arg(ap, int) == -37;
}''')
    cases = 0
    for ty in records:
        for gp, fp in PREFIXES:
            name = f"{ty.lower()}_{gp}_{fp}"
            names = [f"i{i}" for i in range(gp)] + [f"f{i}" for i in range(fp)]
            types = ["u64"] * gp + ["f64"] * fp
            vals = [str(i+1) for i in range(gp)] + [f"{i}.25" for i in range(fp)]
            rsig = ", ".join([f"{n}: {t}" for n, t in zip(names, types)] + [f"fixed: {ty}"])
            csig = ", ".join([f"{c_types[t]} {n}" for n, t in zip(names, types)] + [f"{ty} fixed"])
            rargs = ", ".join(vals + [make_value(ty, 27)])
            cargs = ", ".join(vals + [make_value(ty, 27, c=True)])
            checks = [f"{n} == {v}" for n, v in zip(names, vals)]
            rc = ' && '.join(checks + [f'fixed == {make_value(ty, 27)}'])
            cc = ' && '.join(checks + [check_value(ty, 'fixed', 27)])
            # Change the first anonymous aggregate so each shape sees the register boundary.
            order = [ty] + [other for other in records if other != ty]
            extra = ', '.join(make_value(t, i+31) for i, t in enumerate(order))
            cextra = ', '.join(make_value(t, i+31, c=True) for i, t in enumerate(order))
            reads = '\n'.join(f'    {t} v{i} = va_arg(ap, {t});' for i, t in enumerate(order))
            valid = ' && '.join(check_value(t, f'v{i}', i+31) for i, t in enumerate(order))
            c.append(f'''extern uint64_t rust_{name}({csig}, ...);
extern uint64_t bridge_{name}({csig}, ...);
uint64_t send_{name}(void) {{
    return rust_{name}({cargs}, WIDE, 0.75, (uint64_t)0x1122334455667788ULL, -37);
}}
uint64_t forward_{name}(void) {{
    return bridge_{name}({cargs}, {cextra}, WIDE, 0.75, (uint64_t)0x1122334455667788ULL, -37);
}}
uint64_t records_{name}(va_list ap) {{
{reads}
    return {valid} && check_copy(ap);
}}
uint64_t read_{name}({csig}, ...) {{
    va_list ap;
    va_start(ap, fixed);
    int ok = {cc} && records_{name}(ap);
    va_end(ap);
    return ok;
}}''')
            rust.append(f'''unsafe extern "C" {{
    fn send_{name}() -> u64;
    fn forward_{name}() -> u64;
    fn records_{name}(ap: VaList<'_>) -> u64;
    fn read_{name}({rsig}, ...) -> u64;
}}
#[unsafe(no_mangle)]
unsafe extern "C" fn bridge_{name}({rsig}, ap: ...) -> u64 {{
    // VaArgSafe excludes records. Let C inspect the incoming list.
    unsafe {{ ({rc} && records_{name}(ap) == 1) as u64 }}
}}
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_{name}({rsig}, mut ap: ...) -> u64 {{
    unsafe {{
        ({rc} && check_copy(ap.clone()) == 1 &&
            ap.next_arg::<u128>() == 0xfedcba98765432100123456789abcdef &&
            ap.next_arg::<f64>() == 0.75 &&
            ap.next_arg::<u64>() == 0x1122334455667788 &&
            ap.next_arg::<i32>() == -37) as u64
    }}
}}''')
            main.append(f'''    assert_eq!(send_{name}(), 1, "C to Rust {name}");
    assert_eq!(forward_{name}(), 1, "C via Rust VaList to C {name}");
    assert_eq!(read_{name}({rargs}, {extra}, 0xfedcba98765432100123456789abcdefu128,
        0.75f64, 0x1122334455667788u64, -37i32), 1, "Rust to C {name}");''')
            cases += 1
    main.append('} }')
    return '\n'.join(rust + main), '\n'.join(c), cases


def main(compiler, plugin, arch, *, musl=False):
    target = {"riscv64": "riscv64gc-unknown-linux-gnu", "aarch64": "aarch64-unknown-linux-gnu"}[arch]
    native = f"host: {target}" in subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    gcc = "gcc" if native else f"{arch}-linux-gnu-gcc"
    guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
    runner = [] if native else [f"qemu-{arch}"]
    flags = []
    cflags = []
    if musl:
        target = target.removesuffix("gnu") + "musl"
        flags = ["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"]
        # Use the compiler's freestanding stdint and stdarg definitions.
        cflags = ["-ffreestanding"]
    elif not native:
        runner += ["-L", guest_lib]
    half = "__fp16"
    if arch == "riscv64":
        macros = subprocess.check_output([gcc, "-dM", "-E", "-"], input="", text=True, timeout=30)
        half = "_Float16" if "#define __FLT16_MANT_DIG__ 11" in macros else None
        if not half:
            print("RV64 GCC lacks binary16 support, omitting the 27 half-record prefixes", flush=True)
    rust, c, count = fixture(half)
    with tempfile.TemporaryDirectory() as tmp:
        def run(*cmd):
            subprocess.run(cmd, check=True, cwd=tmp, timeout=240, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "ffi.c").write_text(c)
        Path(tmp, "main.rs").write_text(rust)
        for level in (0, 3):
            run(gcc, *cflags, "-std=c11", "-Wall", "-Wextra", "-Werror", f"-O{level}", "-fPIC", "-c", "ffi.c")
            for label, backend in (("LLVM", "llvm"), ("Rustle", plugin)):
                run(compiler, *flags, "--edition=2024", "--target", target, f"-Clinker={gcc}",
                    "-Zunstable-options", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                    f"-Zcodegen-backend={backend}", f"-Copt-level={level}", "-Ccodegen-units=1",
                    "-Clink-arg=ffi.o", "-Clink-arg=-lc", "main.rs", "-o", "probe")
                if musl and b"INTERP" in subprocess.check_output(["readelf", "-lW", "probe"], cwd=tmp, timeout=60):
                    raise SystemExit(f"Expected static executable for {target}")
                run(*runner, "./probe")
                print(f"{target} O{level} {label} and GCC passed {count} cases each for C to Rust, forwarded records and Rust to C", flush=True)


def cli(arch):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--musl", action="store_true")
    args = parser.parse_args()
    main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), arch, musl=args.musl)


if __name__ == "__main__":
    cli("riscv64")

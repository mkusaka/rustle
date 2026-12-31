"""Compare freestanding 128-bit arithmetic with exact Python values."""
import argparse
from functools import cache
import json
import os
import platform
from pathlib import Path
import runpy
import subprocess
import tempfile

BARE = runpy.run_path(str(Path(__file__).with_name("probe-bare-asm.py")))
TARGETS = (*BARE["TARGETS"], "x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu",
           "aarch64-unknown-linux-musl", "riscv64gc-unknown-linux-gnu", "riscv64gc-unknown-linux-musl")
HEADER = "#![feature(intrinsics)]\n" + BARE["BASE"] + """
impl Copy for i128 {}
impl Copy for u128 {}
"""
RUST = HEADER + """#[rustc_intrinsic] fn mul_with_overflow<T: Copy>(x: T, y: T) -> (T, bool);
#[unsafe(no_mangle)]
pub extern "C" fn wide_signed(a: i128, b: i128, out: &mut i128) -> bool {
    let (low, flag) = mul_with_overflow(a, b);
    *out = low;
    flag
}
#[unsafe(no_mangle)]
pub extern "C" fn wide_unsigned(a: u128, b: u128, out: &mut u128) -> bool {
    let (low, flag) = mul_with_overflow(a, b);
    *out = low;
    flag
}
"""

C = """
typedef unsigned __int128 U;
typedef __int128 I;
extern _Bool wide_signed(I, I, I *);
extern _Bool wide_unsigned(U, U, U *);
static const struct { U a, b, low; _Bool over_s, over_u; } rows[] = {
ROWS
};
int verify(void) {
    for (unsigned i = 0; i < sizeof rows / sizeof rows[0]; ++i) {
        I s;
        U u;
        if (wide_signed(rows[i].a, rows[i].b, &s) != rows[i].over_s) return 1;
        if ((U)s != rows[i].low) return 2;
        if (wide_unsigned(rows[i].a, rows[i].b, &u) != rows[i].over_u) return 3;
        if (u != rows[i].low) return 4;
    }
    return 0;
}
"""


def constant(x):
    x &= (1 << 128) - 1
    return f"((U)0x{x >> 64:x}ULL << 64 | 0x{x & ((1 << 64) - 1):x}ULL)"


def rows():
    limit = 1 << 127
    mask = 2 * limit - 1

    def signed(x):
        return x - 2 * limit if x >= limit else x

    cases = sorted({(sign * ((1 << k) + j)) & mask for sign in (1, -1)
                    for k in (0, 31, 63, 64, 65, 95, 126, 127) for j in (-1, 0, 1)})
    for a in cases:
        for b in cases:
            low = constant(a * b & mask)
            overflow = not -limit <= signed(a) * signed(b) < limit
            yield f"{{{constant(a)}, {constant(b)}, {low}, {int(overflow)}, {int(a * b > mask)}}},"


def division():
    rust = HEADER + """#[rustc_intrinsic] unsafe fn unchecked_div<T: Copy>(x: T, y: T) -> T;
#[rustc_intrinsic] unsafe fn unchecked_rem<T: Copy>(x: T, y: T) -> T;
"""
    c = "typedef unsigned __int128 U;\n"
    tests = []
    limit = 1 << 127
    mask = 2 * limit - 1

    shifts = (0, 1, 31, 63, 64, 65, 95, 126, 127)
    inputs = sorted({sign * ((1 << k) + j) for sign in (1, -1) for k in shifts for j in (-1, 0, 1)})
    for ty, sign in (("u128", 1), ("i128", 1), ("i128", -1)):
        for shift in shifts:
            divisor = sign << shift
            if ty == "i128" and divisor in (-1, limit):
                continue
            name = f"wide_{ty}_{'neg' if sign < 0 else 'pos'}_{shift}"
            rust += f"""
#[unsafe(no_mangle)]
pub extern "C" fn {name}(x: u128, out: &mut u128) -> u128 {{
    const D: {ty} = {divisor & mask}u128 as {ty};
    unsafe {{
        *out = unchecked_rem(x as {ty}, D) as u128;
        unchecked_div(x as {ty}, D) as u128
    }}
}}
"""
            c += f"extern U {name}(U, U *);\n"
            for x in inputs:
                if ty == "i128" and not -limit <= x < limit:
                    continue
                if ty == "u128":
                    x &= mask
                q = abs(x) // abs(divisor)
                if (x < 0) != (divisor < 0):
                    q = -q
                r = x - q * divisor
                tests.append(f"{{{name}, {constant(x)}, {constant(q)}, {constant(r)}}},")
    c += """
static const struct { U (*op)(U, U *); U x, q, r; } rows[] = {
ROWS
};
int verify(void) {
    for (unsigned i = 0; i < sizeof rows / sizeof rows[0]; ++i) {
        U rem;
        if (rows[i].op(rows[i].x, &rem) != rows[i].q) return 5;
        if (rem != rows[i].r) return 6;
    }
    return 0;
}
"""
    return rust, c, tests


@cache
def fixture(divide, combined):
    if not combined and not divide:
        tests = list(rows())
        return RUST, C.replace("ROWS", "\n".join(tests)), len(tests), "checked products"
    rust, c, tests = division()
    c = c.replace("ROWS", "\n".join(tests))
    if not combined:
        return rust, c, len(tests), "quotients and remainders"
    # Combine both fixtures so the full target sweep compiles only one
    # object per optimization level and one C driver per calling convention.
    mul_rust, mul_c, count, _ = fixture(False, False)
    rust = mul_rust + rust.removeprefix(HEADER)
    c = (mul_c.replace("rows", "products").replace("verify(", "multiply(")
         + c.replace("verify(", "divide(")
         + "int verify(void) { return multiply() || divide(); }\n")
    return rust, c, count + len(tests), "products, quotients and remainders"


def elf_targets(compiler, plugin):
    raw = subprocess.check_output([compiler, f"-Zcodegen-backend={plugin}", "-Zunstable-options",
                                   "--print=all-target-specs-json"], timeout=120,
                                  env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
    targets = [name for name, spec in json.loads(raw).items()
               if spec["arch"] in ("aarch64", "riscv64", "x86_64")
               and str(spec["target-pointer-width"]) == "64"
               and spec.get("binary-format", "elf") == "elf"
               and spec.get("target-endian", "little") == "little"]
    if not set(TARGETS).issubset(targets):
        raise AssertionError("missing baseline ELF targets")
    return sorted(targets)


def check(compiler, plugin, target, *, divide=False, combined=False, drivers=None, levels=(0, 3)):
    diagnostic = {
        "x86_64-fortanix-unknown-sgx": b"SGX LVI hardening",
        "x86_64-unknown-linux-gnumsan": b"-Zsanitizer",
    }.get(target)
    flags = []
    if target.startswith("aarch64"):
        prefix, runner = "aarch64-linux-gnu-", ["qemu-aarch64"]
        flags = ["-mgeneral-regs-only"]
        entry = "bl verify; mov x8, #93; svc #0"
    elif target.startswith("riscv64"):
        isa = "rv64gc"
        if target.startswith("riscv64im"):
            isa = target.split("-")[0].replace("riscv", "rv")
        flags = [f"-march={isa}", "-mabi=" + ("lp64d" if isa == "rv64gc" else "lp64")]
        cpu = {"rv64gc": "rv64", "rv64imac": "sifive-e51", "rv64im": "sifive-e51,a=false,c=false"}[isa]
        if target == "riscv64a23-unknown-linux-gnu":
            cpu = "rva23u64"
        prefix, runner = "riscv64-linux-gnu-", ["qemu-riscv64", "-cpu", cpu]
        entry = "call verify; li a7, 93; ecall"
    elif target.startswith("x86_64-"):
        prefix, runner = "", []
        if platform.machine() != "x86_64":
            prefix, runner = "x86_64-linux-gnu-", ["qemu-x86_64"]
        entry = "call verify; mov %eax,%edi; mov $60,%eax; syscall"
    else:
        raise SystemExit(f"unexpected target {target}")
    # Fuchsia shadow call stacks grow up from a private area above sp.
    if target == "aarch64-unknown-fuchsia":
        flags.append("-ffixed-x18")
        entry = "sub sp, sp, #4096; mov x18, sp; " + entry
    elif target == "riscv64gc-unknown-fuchsia":
        entry = "li t0, 4096; sub sp, sp, t0; mv gp, sp; " + entry
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        rust, c, count, label = fixture(divide, combined)
        (work / "mul.rs").write_text(rust)
        (work / "entry.S").write_text(f".text\n.globl _start\n_start: {entry}\n")
        opts = dict(cwd=work, env=dict(os.environ, RUSTC_BOOTSTRAP="1"), timeout=180)
        gcc = prefix + "gcc"
        key = (gcc, *flags, entry, label)
        if drivers is not None and key in drivers:
            for name, data in drivers[key].items():
                (work / name).write_bytes(data)
        else:
            (work / "verify.c").write_text(c)
            subprocess.run([gcc, *flags, "-ffreestanding", "-fno-pic", "-fno-stack-protector",
                            "-O2", "-c", "verify.c", "entry.S"], check=True, **opts)
            if drivers is not None:
                drivers[key] = {name: (work / name).read_bytes() for name in ("entry.o", "verify.o")}
        for level in levels:
            args = [compiler, f"-Zcodegen-backend={plugin}", "--edition=2024", "--crate-type=lib",
                    f"-Clinker={gcc}", f"--target={target}", f"-Copt-level={level}", "-Cpanic=abort",
                    "--emit=obj", "mul.rs"]
            if diagnostic:
                result = subprocess.run(args, capture_output=True, **opts)
                if (result.returncode <= 0 or diagnostic not in result.stderr
                        or b"panicked" in result.stderr or b"internal compiler error" in result.stderr
                        or (work / "mul.o").exists()):
                    raise AssertionError(f"{target} expected {diagnostic!r}: {result.stderr}")
                print(f"{target} O{level}: {diagnostic.decode()} rejected, arithmetic not executed", flush=True)
                continue
            subprocess.run(args, check=True, **opts)
            imports = subprocess.check_output([prefix + "nm", "-u", "mul.o"], **opts)
            if any(name in imports for name in (b"_mulo", b"divti3", b"modti3")):
                raise AssertionError(f"{target} retained a wide arithmetic helper: {imports}")
            if target in ("x86_64-unknown-linux-gnuasan", "x86_64-unknown-linux-gnutsan"):
                # These two targets instrument memory operations by default.
                # Link their system runtime through GCC before libc.
                san = "asan" if target.endswith("asan") else "tsan"
                if f"__{san}_init".encode() not in imports:
                    raise AssertionError(f"{target} missing sanitizer instrumentation")
                (work / "main.c").write_text("int verify(void); int main(void){return verify();}")
                subprocess.run([gcc, "-fuse-ld=bfd", "-no-pie", "main.c", "verify.o", "mul.o",
                                "-l" + san, "-o", "probe"], check=True, **opts)
                dynamic = subprocess.check_output([prefix + "readelf", "-d", "probe"], **opts)
                needed = [line for line in dynamic.splitlines() if b"NEEDED" in line]
                if not needed or f"lib{san}.so".encode() not in needed[0]:
                    raise AssertionError(f"expected system lib{san} before libc")
                if san == "asan":
                    opts["env"]["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
                if san == "tsan" and os.getenv("RUSTLE_TEST_SYSTEM_TSAN") != "1":
                    print(f"{target} O{level}: libtsan linked, arithmetic not executed", flush=True)
                    continue
                subprocess.run([*runner, "./probe"], check=True, **opts)
                print(f"{target} O{level}: {2*count} {label} passed with lib{san}", flush=True)
                continue
            obj = "mul.o"
            if target == "aarch64-unknown-linux-pauthtest":
                # GNU ld 2.44 cannot merge this target's property note.
                # Keep the original. Verify byte-identical executable
                # sections on the copy used solely to run arithmetic.
                pauth = runpy.run_path(str(Path(__file__).with_name("test-aarch64-pauth.py")))
                from elftools.elf.elffile import ELFFile
                with (work / obj).open("rb") as stream:
                    note = ELFFile(stream).get_section_by_name(".note.gnu.property")
                    if note is None or not (note["sh_flags"] & 2):
                        raise AssertionError("missing allocated PAuth property note")
                code = pauth["executable_sections"]
                subprocess.run([prefix + "objcopy", "-R", ".note.gnu.property",
                                obj, "exec.o"], check=True, **opts)
                if code(work / obj) != code(work / "exec.o"):
                    raise AssertionError("modified executable section")
                obj = "exec.o"
                runner = ["qemu-aarch64", "-cpu", "max"]
            subprocess.run([prefix + "ld.bfd", "--gc-sections", "--no-relax", "-o", "probe",
                            "entry.o", "verify.o", obj], check=True, **opts)
            subprocess.run([*runner, "./probe"], check=True, **opts)
            print(f"{target} O{level}: {2*count} {label} passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("targets", nargs="*")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--divide", action="store_true", help="check division by powers of two")
    mode.add_argument("--all-elf", action="store_true", help="check both operations across LP64 ELF targets")
    parser.add_argument("--level", type=int, choices=(0, 3), action="append")
    args = parser.parse_args()
    compiler, plugin = args.compiler.resolve(strict=True), args.plugin.resolve(strict=True)
    targets = elf_targets(compiler, plugin) if args.all_elf else TARGETS
    drivers = {}
    for target in args.targets or targets:
        if target not in targets:
            raise SystemExit(f"unexpected target {target}")
        check(compiler, plugin, target, divide=args.divide, combined=args.all_elf, drivers=drivers,
              levels=args.level or (0, 3))

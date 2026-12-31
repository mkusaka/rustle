"""Check bare-metal and NuttX frame sizes and compressed DWARF in native ELF."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
decode = runpy.run_path(str(HERE / "test-aarch64-stack-sizes.py"))["decode"]
TARGETS = (
    "aarch64-unknown-none", "aarch64-unknown-none-softfloat", "aarch64-unknown-nuttx",
    "aarch64v8r-unknown-none", "aarch64v8r-unknown-none-softfloat",
    "riscv64gc-unknown-none-elf", "riscv64gc-unknown-nuttx-elf",
    "riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf", "riscv64imac-unknown-nuttx-elf",
)
SOURCE = runpy.run_path(str(HERE / "target-matrix.py"))["SOURCE"].split(b"#[unsafe")[0] + b"""
impl Copy for u8 {}
unsafe extern "C" { fn sample(x: *mut [u8; 1536]) -> usize; }
#[unsafe(no_mangle)] pub extern "C" fn frame() -> usize {
    let mut local = [0u8; 1536];
    unsafe { sample(&raw mut local) }
}
"""
SOURCE += b"".join(
    f'#[unsafe(no_mangle)] pub extern "C" fn cold_{i}(x: usize) -> usize {{ x }}\n'.encode()
    for i in range(24))
ARM = """
.text
.globl _start
_start:
    mov x19, sp
    bl frame
    sub x0, x19, x0
    str x0, [sp, #-16]!
    mov x0, #1
    mov x1, sp
    mov x2, #8
    mov x8, #64
    svc #0
    mov x0, #0
    mov x8, #93
    svc #0
.globl sample
sample: mov x0, sp
    ret
.globl memset
memset:
    mov x3, x0
    cbz x2, 2f
1:  strb w1, [x3], #1
    subs x2, x2, #1
    b.ne 1b
2:  ret
"""
RV = """
.text
.globl _start
_start:
    mv s1, sp
    call frame
    sub a0, s1, a0
    addi sp, sp, -16
    sd a0, 0(sp)
    li a0, 1
    mv a1, sp
    li a2, 8
    li a7, 64
    ecall
    li a0, 0
    li a7, 93
    ecall
.globl sample
sample: mv a0, sp
    ret
.globl memset
memset:
    mv t0, a0
    beqz a2, 2f
1:  sb a1, 0(t0)
    addi t0, t0, 1
    addi a2, a2, -1
    bnez a2, 1b
2:  ret
"""


def check_pad(run, prefix, work, target, symbols, level):
    nop = bytes.fromhex("1f2003d5" if target.startswith("aarch64") else
                        "13000000" if target.startswith("riscv64im-") else "0100")
    addr = symbols[b"frame"]
    left, right = {0: (2, 5), 1: (3, 4), 3: (0, 0)}[level]
    table = "custom_records" if level == 1 else "default_records"
    sections = run(prefix + "objdump", "-h", "probe").splitlines()
    base = next(int(fields[3], 16) for line in sections
                if len(fields := line.split()) > 3 and fields[1] == b".text")
    run(prefix + "objcopy", "--dump-section", ".text=code", "probe")
    code = Path(work, "code").read_bytes()
    start = addr - left * len(nop)
    if addr % 128 or code[start - base:addr - base + right * len(nop)] != nop * (left + right):
        raise SystemExit(f"{target} unexpected patch alignment or NOPs at {addr:#x}")
    if code[addr - base + right * len(nop):][:len(nop)] == nop:
        raise SystemExit(f"{target} unexpected extra entry NOP")
    names = {fields[1].decode() for line in sections if len(fields := line.split()) > 3}
    tables = names & {"custom_records", "default_records"}
    if tables != ({table} if right else set()):
        raise SystemExit(f"{target} unexpected patch tables {tables}")
    if right:
        run(prefix + "objcopy", "--dump-section", table + "=records", "probe")
        if Path(work, "records").read_bytes() != start.to_bytes(8, "little"):
            raise SystemExit(f"{target} table does not point to first NOP")


def check(compiler, plugin, target, patchable=False):
    arm = target.startswith("aarch64")
    arch = "aarch64" if arm else "riscv64"
    prefix = arch + "-linux-gnu-"
    runner = ["qemu-" + arch]
    if target.startswith("riscv64im-"):
        runner += ["-cpu", "sifive-e51,a=false,c=false"]
    elif target.startswith("riscv64imac-"):
        runner += ["-cpu", "sifive-e51"]
    asm = [] if arm else ["-march=rv64im", "-mabi=lp64d" if target.startswith("riscv64gc") else "-mabi=lp64"]
    if target.startswith("riscv64gc"):
        asm[0] = "-march=rv64gc"
    with tempfile.TemporaryDirectory() as work:
        def run(*cmd, source=None):
            return subprocess.check_output(cmd, input=source, cwd=work, timeout=120,
                                           env=dict(os.environ, LC_ALL="C", DEBUGINFOD_URLS=""))

        run(prefix + "as", *asm, "-o", "entry.o", "-", source=(ARM if arm else RV).encode())
        for level, compression in ((0, "none"), (1, "zlib"), (3, "zstd")):
            source, flags = SOURCE, []
            if patchable:
                flags.append("-Zpatchable-function-entry=7,2,default_records")
                attrs = {
                    0: b"",
                    1: b'#[patchable_function_entry(prefix_nops = 3, entry_nops = 4, section = "custom_records")]',
                    3: b"#[patchable_function_entry(entry_nops = 0)]",
                }
                source = (b"#![feature(patchable_function_entry, rustc_attrs, fn_align)]\n#![allow(unused_features)]\n"
                          + SOURCE.replace(b'#[unsafe(no_mangle)]',
                                           b'#[rustc_align(128)]' + attrs[level] + b'#[unsafe(no_mangle)]', 1))
            Path(work, "frame.rs").write_bytes(source)
            run(compiler, f"-Zcodegen-backend={plugin}", "--target=" + target,
                "--crate-type=lib", "--edition=2024", "-Cpanic=abort", "-g",
                "-Ccodegen-units=1", f"-Copt-level={level}", "-Zemit-stack-sizes",
                "-Zdebuginfo-compression=" + compression, *flags, "--emit=obj", "frame.rs")
            sections = run(prefix + "readelf", "-tW", "frame.o").decode()
            info = sections.split("] .debug_info\n", 1)[1].splitlines()
            if (("COMPRESSED" in info[1]) != (compression != "none")
                    or (compression != "none" and not info[2].strip().startswith(compression.upper() + ","))
                    or b"cold_19" not in run(prefix + "readelf", "--debug-dump=info", "frame.o")):
                raise SystemExit(f"{target} invalid {compression} DWARF")
            run(prefix + "ld", "--gc-sections", "--no-relax", "-o", "probe", "entry.o", "frame.o")
            output = run(*runner, "./probe")
            actual = int.from_bytes(output, "little")
            symbols = {row[2]: int(row[0], 16) for line in run(prefix + "nm", "probe").splitlines()
                       if len(row := line.split()) == 3 and row[1] in (b"T", b"t")}
            run(prefix + "objcopy", "--dump-section", ".stack_sizes=sizes", "probe")
            records = decode(Path(work, "sizes").read_bytes())
            if (len(output) != 8 or actual < 1536 or b"cold_19" in symbols
                    or records != {symbols[b"frame"]: actual}):
                raise SystemExit(f"{target} stack records {records}, measured {actual}")
            if patchable:
                check_pad(run, prefix, work, target, symbols, level)
            print(f"{target} O{level} {compression} DWARF, {actual} byte frame passed", flush=True)


if __name__ == "__main__":
    compiler, plugin, *targets = sys.argv[1:]
    patchable = "--patchable" in targets
    if patchable:
        targets.remove("--patchable")
    for target in targets or TARGETS:
        check(Path(compiler).resolve(strict=True), Path(plugin).resolve(strict=True), target, patchable)

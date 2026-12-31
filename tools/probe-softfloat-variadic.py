"""Run soft-float C variadic calls and check every unnamed scalar payload."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

BASE = "#![feature(f16, f128, intrinsics, rustc_attrs, auto_traits)]\n"
BASE += runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0].decode()
BASE += """
#[lang="destruct"] pub trait Destruct {}
#[lang="freeze"] pub unsafe auto trait Freeze {}
#[lang="va_list"]
#[repr(C)] pub struct VaList<'a> {
    pub stack: *mut u8,
    #[cfg(target_arch="aarch64")] pub gr_top: *mut u8,
    #[cfg(target_arch="aarch64")] pub vr_top: *mut u8,
    #[cfg(target_arch="aarch64")] pub gr_offs: i32,
    #[cfg(target_arch="aarch64")] pub vr_offs: i32,
    pub phantom: [&'a u8; 0],
}
#[rustc_intrinsic] pub const unsafe fn va_arg<T>(ap: &mut VaList<'_>) -> T;
"""
TARGETS = ("aarch64-unknown-none-softfloat", "aarch64v8r-unknown-none-softfloat",
           "riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf",
           "riscv64imac-unknown-nuttx-elf")


def assembly_call(arm, key):
    # One fixed word, a double, a word, a skipped register, then two
    # aligned pairs. The last three arguments start at the incoming SP.
    words = (1, 0x401d000000000000, 0x45671234abcdef00, 0xcccc,
             0x001133557799bbdd, 0xabcdef0123456789, 0, 0x3fff800000000000,
             254, 0x3ff4000000000000, 0x0123456789abcdef)
    if arm:
        code = "    sub sp, sp, #32\n"
        for i, word in enumerate(words):
            code += f"    ldr x{min(i, 8)}, ={word}\n"
            if i >= 8:
                code += f"    str x8, [sp, #{(i - 8)*8}]\n"
        return code + f"    bl recv_{key}\n    add sp, sp, #32\n"
    code = "    addi sp, sp, -32\n"
    for i, word in enumerate(words):
        reg = f"a{i}" if i < 8 else "t0"
        code += f"    li {reg}, {word}\n"
        if i >= 8:
            code += f"    sd t0, {(i - 8)*8}(sp)\n"
    return code + f"    call recv_{key}\n    addi sp, sp, 32\n"


def fixture(arm, integer_reader):
    sender = receiver = BASE
    entry = ".text\n.globl _start\n_start:\n"
    data = ".data\n"
    cases = 0
    for prefix in (1, 4, 5, 6, 7, 8, 9, 11):
        names = ["u64", "f64", "f32", "f16", "f128", "u128"]
        if prefix == 1:
            names.append("assembly")
        for named in names:
            key = f"n{prefix}_{named}"
            manual = named == "assembly"
            if manual:
                named = "u64"
            types = ["u64"] * (prefix - 1) + [named]
            sig = ", ".join(f"p{i}: {t}" for i, t in enumerate(types))
            args = [f"{i+1}{t}" for i, t in enumerate(types)]
            sender += f'unsafe extern "C" {{ fn recv_{key}({sig}, ...); }}\n'
            reads = ""
            calls = ""
            for i, (ty, expr, value) in enumerate((
                ("f64", "7.25f64", 0x401d000000000000),
                ("u64", "0x45671234abcdef00u64", 0x45671234abcdef00),
                ("u128", "0xabcdef0123456789001133557799bbddu128", 0xabcdef0123456789001133557799bbdd),
                ("f128", "1.5f128", 0x3fff8000000000000000000000000000),
                ("i32", "254i32", 254),
                ("f64", "1.25f64", 0x3ff4000000000000),
                ("u64", "0x0123456789abcdefu64", 0x0123456789abcdef),
            )):
                args.append(expr)
                width = int(ty[1:]) // 8
                out = f"out_{key}_{i}"
                # The pinned LLVM AArch64 va_arg reader consults the vector
                # bank for floats even on soft-float. Use its integer reader
                # on identical bits as an independent check of our caller.
                read = ty.replace("f", "u") if integer_reader else ty
                receiver += f'unsafe extern "C" {{ static mut {out}: {read}; }}\n'
                reads += f"    unsafe {{ {out} = va_arg(&mut ap); }}\n"
                data += f".balign 16\n.globl {out}\n{out}: .zero {width}\n"
                data += f"{out}_ref: .byte " + ",".join(map(str, value.to_bytes(width, "little"))) + "\n"
                if arm:
                    calls += f"    adr x0, {out}\n    mov x1, #{width}\n    bl compare\n"
                else:
                    calls += f"    lla a0, {out}\n    li a1, {width}\n    call compare\n"
                cases += 1
            if not manual:
                sender += f'#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}() {{ unsafe {{ recv_{key}({", ".join(args)}); }} }}\n'
            receiver += f'#[unsafe(no_mangle)] pub unsafe extern "C" fn recv_{key}({sig}, mut ap: ...) {{\n{reads}}}\n'
            if manual:
                entry += assembly_call(arm, key)
            else:
                entry += ("    bl " if arm else "    call ") + f"send_{key}\n"
            entry += calls
    if arm:
        entry += """
    mov x0, #0
    b exit
compare:
    add x2, x0, x1
1:  subs x1, x1, #1
    ldrb w3, [x0, x1]
    ldrb w4, [x2, x1]
    cmp w3, w4
    b.ne fail
    cbnz x1, 1b
    ret
fail: mov x0, #1
exit: mov x8, #93
    svc #0
"""
    else:
        entry += """
    li a0, 0
    j exit
compare:
    add a2, a0, a1
1:  lbu t0, 0(a0)
    lbu t1, 0(a2)
    bne t0, t1, fail
    addi a0, a0, 1
    addi a2, a2, 1
    addi a1, a1, -1
    bnez a1, 1b
    ret
fail: li a0, 1
exit: li a7, 93
    ecall
"""
    return (entry + data).encode(), [sender.encode(), receiver.encode()], cases


def check(compiler, plugin, target, controls=False, stock_floats=False):
    arm = target.startswith("aarch64")
    asm, crates, cases = fixture(arm, False)
    if arm:
        prefix, flags, runner = "aarch64-linux-gnu-", [], ["qemu-aarch64"]
    else:
        cpu = "sifive-e51"
        if target.startswith("riscv64im-"):
            cpu += ",a=false,c=false"
        prefix = "riscv64-linux-gnu-"
        flags, runner = ["-march=rv64im", "-mabi=lp64"], ["qemu-riscv64", "-cpu", cpu]
    with tempfile.TemporaryDirectory() as tmp:
        def run(*cmd, **kwargs):
            subprocess.run(cmd, cwd=tmp, check=True, timeout=90, **kwargs)

        run(prefix + "as", *flags, "-o", "entry.o", "-", input=asm)
        backends = [plugin, "llvm"] if controls else [plugin]
        for level in (0, 3):
            for role, source in zip(("caller", "callee"), crates):
                for i, backend in enumerate(backends):
                    if arm and role == "callee" and backend == "llvm" and not stock_floats:
                        source = fixture(arm, True)[1][1]
                    run(compiler, "-Zcodegen-backend=" + backend, "--target=" + target,
                        "--crate-name=" + role, "--crate-type=lib", "-Cpanic=abort",
                        f"-Copt-level={level}", "--emit=obj", "-Awarnings",
                        "-o", f"{role}{i}.o", "-", input=source)
            for i in range(len(backends)):
                for j in range(len(backends)):
                    run(prefix + "ld", "--no-relax", "-o", "probe", "entry.o",
                        f"caller{i}.o", f"callee{j}.o")
                    run(*runner, "./probe")
            print(f"{target} O{level} {cases} scalar va_arg checks passed", flush=True)


if __name__ == "__main__":
    compiler, plugin = (str(Path(p).resolve(strict=True)) for p in sys.argv[1:3])
    for target in TARGETS:
        check(compiler, plugin, target, "--controls" in sys.argv[3:],
              "--stock-floats" in sys.argv[3:])

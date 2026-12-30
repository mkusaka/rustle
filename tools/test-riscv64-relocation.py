"""Compare RV64GC GNU/Linux static and PIC ELF address pairs with rustc."""
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

TARGET = "riscv64gc-unknown-linux-gnu"

LIB = """
#![no_std]
unsafe extern "C" {
    static mut DATA: [u64; 3];
    fn c_side(input: u64) -> u64;
}
#[unsafe(no_mangle)]
pub static mut LOCAL: u64 = 59;
#[unsafe(no_mangle)]
pub extern "C" fn probe_read(i: usize) -> u64 {
    unsafe { c_side(if i & 1 == 0 { DATA[0] } else { DATA[1] }) + LOCAL }
}
#[unsafe(no_mangle)]
pub extern "C" fn local() -> *mut u64 { &raw mut LOCAL }
#[unsafe(no_mangle)]
pub extern "C" fn ptr() -> unsafe extern "C" fn(u64) -> u64 { c_side }
#[unsafe(no_mangle)]
pub extern "C" fn slot() -> *mut u64 { unsafe { &raw mut DATA[1] } }
"""

PROVIDER = """
unsigned long DATA[] = {13, 19, 21};
unsigned long c_side(unsigned long x) { return x * 3; }
"""

CALLER = """
extern unsigned long DATA[], LOCAL;
extern unsigned long c_side(unsigned long);
extern unsigned long probe_read(unsigned long);
extern unsigned long *local(void);
extern unsigned long *slot(void);
extern unsigned long (*ptr(void))(unsigned long);
int main(void) {
    if (local() != &LOCAL || slot() != &DATA[1] || ptr() != c_side) return 1;
    if (probe_read(0) != 98 || probe_read(1) != 116) return 2;
    *local() = 31;
    *slot() = 7;
    return probe_read(1) != 52;
}
"""

STD = """
fn main() {
    let mut xs = Vec::from(std::hint::black_box([4u64, 9, 20]));
    xs.push(9);
    println!("{}", xs.into_iter().sum::<u64>());
}
"""


def main(compiler, plugin):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
        opts = dict(cwd=root, env=env, text=True, timeout=120)

        def run(*args):
            return subprocess.check_output(args, **opts)

        report = run(compiler, f"-Zcodegen-backend={plugin}", "-vV")
        if "(rustle-rv64-static-reloc-v1)" not in report.split():
            raise SystemExit("Missing RV64 static relocation support")
        prefix, runner = "", []
        if f"host: {TARGET}" not in report:
            prefix = "riscv64-linux-gnu-"
            guest_lib = os.getenv("QEMU_RISCV64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/riscv64-linux-gnu"))
            runner = ["qemu-riscv64", "-L", guest_lib]
        gcc = prefix + "gcc"
        (root / "funcs.rs").write_text(LIB)
        (root / "caller.c").write_text(CALLER)
        (root / "provider.c").write_text(PROVIDER)
        run(gcc, "-shared", "-fPIC", "provider.c", "-o", "libprovider.so")
        (root / "main.rs").write_text(STD)
        flags = [compiler, "--edition=2024", "--target=" + TARGET, "-Cpanic=abort",
                 "-O", "-Ccodegen-units=1", "-Clinker=" + gcc, "-Clink-arg=-fuse-ld=bfd"]
        for backend in ("llvm", plugin):
            cmd = [*flags, f"-Zcodegen-backend={backend}"]
            for model in ("small", "medium", None):
                extra = ["-Ccode-model=" + model] if model else []
                modes = ("pic", "pie", "static") if model else ("static",)
                for reloc in modes:
                    static = reloc == "static"
                    emit = "obj" if backend == "llvm" else "asm,obj"
                    run(*cmd, *extra, "-Crelocation-model=" + reloc, "--crate-type=lib",
                        "--emit=" + emit, "funcs.rs")
                    records = [line.split() for line in run(prefix + "readelf", "-rW", "funcs.o").splitlines()]
                    high = "R_RISCV_GOT_HI20"
                    if static:
                        high = "R_RISCV_HI20" if model == "small" else "R_RISCV_PCREL_HI20"
                    for symbol in ("DATA", "c_side"):
                        kinds = {row[2] for row in records if len(row) >= 5 and row[4] == symbol}
                        if high not in kinds or (static and "R_RISCV_GOT_HI20" in kinds):
                            raise SystemExit(f"{backend} {model} {reloc}: {symbol} expected {high}, got {kinds}")
                    objects = ["funcs.o"]
                    if backend != "llvm":
                        run(prefix + "as", "funcs.s", "-o", "replay.o")
                        objects.append("replay.o")
                    link = [gcc, "-fuse-ld=bfd", "-no-pie" if static else "-pie", "-Wl,-z,text", "caller.c"]
                    for obj in objects:
                        run(*link, obj, "provider.c", "-o", "app")
                        run(*runner, "./app")
                        if static:
                            # Static relocation also applies to non-PIE programs
                            # with a dynamic loader and external data symbols.
                            run(*link, obj, "-L.", "-lprovider", "-Wl,-rpath,$ORIGIN", "-o", "app")
                            run(*runner, "./app")
            print(f"{TARGET} {'LLVM' if backend == 'llvm' else 'Rustle'} ELF address pairs passed", flush=True)

        for name, expected in (
            ("relocation-models", ["pic", "default", "pie", "static"]),
            ("code-models", ["small", "medium"]),
            ("stack-protector-strategies", ["all", "strong", "none"]),
        ):
            report = run(*cmd, "-Zunstable-options", "--print=" + name)
            if re.findall(r"^    (\S+)$", report, re.M) != expected:
                raise SystemExit(f"Unexpected RV64 --print={name} output: {report}")
        for model in ("kernel", "large"):
            fail = subprocess.run([*cmd, "-Ccode-model=" + model, "-Crelocation-model=static",
                                   "--emit=obj", "main.rs"], capture_output=True, **opts)
            if fail.returncode != 1 or "RV64GC GNU/Linux requires" not in fail.stderr:
                raise SystemExit(f"Expected {model} diagnostic: {fail.stderr}")
        for crt in ("-", "+"):
            run(*cmd, "-Crelocation-model=static", f"-Ctarget-feature={crt}crt-static", "main.rs")
            if run(*runner, "./main").strip() != "42":
                raise SystemExit("Bad static relocation result")
        print("RV64 Rustle static relocation with dynamic and static glibc passed")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

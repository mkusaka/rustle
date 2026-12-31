"""Verify panics cross RV64 and AArch64 variadic functions between Rustle and LLVM."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

LIB = """use std::sync::atomic::{AtomicUsize, Ordering};

static SEQUENCE: AtomicUsize = AtomicUsize::new(0);
pub struct Guard(pub usize);
impl Drop for Guard {
    fn drop(&mut self) {
        let prior = SEQUENCE.load(Ordering::SeqCst);
        SEQUENCE.store(prior * 10 + self.0, Ordering::SeqCst);
    }
}
pub fn take_sequence() -> usize {
    SEQUENCE.swap(0, Ordering::SeqCst)
}

macro_rules! fixture {
    ($name:ident, $($id:ident),*) => {
        #[inline(never)]
        pub unsafe extern "C-unwind" fn $name($($id: u64,)* mut ap: ...) -> u64 {
            let _guard = Guard(1);
            let mut value = 0u64 $(+ $id)*;
            for _ in 0..9 {
                value += unsafe { ap.next_arg::<u64>() };
            }
            std::panic::panic_any(value);
        }
    }
}

// Seven, one, and zero free integer registers at the start of varargs.
fixture!(first, a);
fixture!(last, a, b, c, d, e, f, g);
fixture!(stack, a, b, c, d, e, f, g, h);
"""

MAIN = """use unwind_abi::{Guard, first, last, stack, take_sequence};

fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    macro_rules! check {
        ($callee:ident, $expected:expr, $($arg:expr),*) => {{
            let caught = std::panic::catch_unwind(|| {
                let _guard = Guard(2);
                unsafe {
                    $callee($($arg,)* 1u64, 2u64, 3u64, 4u64, 5u64, 6u64, 7u64, 8u64, 9u64)
                }
            }).unwrap_err();
            assert_eq!(caught.downcast_ref::<u64>(), Some(&$expected));
            assert_eq!(take_sequence(), 12);
        }}
    }
    check!(first, 46, 1);
    check!(last, 73, 1, 2, 3, 4, 5, 6, 7);
    check!(stack, 81, 1, 2, 3, 4, 5, 6, 7, 8);
}
"""


def main(compiler, plugin, arch, libc="gnu"):
    triple = {"riscv64": "riscv64gc-unknown-linux-gnu", "aarch64": "aarch64-unknown-linux-gnu"}[arch]
    if libc not in ("gnu", "musl"):
        raise SystemExit("expected gnu or musl")
    native = f"host: {triple}" in subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    if libc == "musl":
        triple = triple.removesuffix("gnu") + "musl"
    prefix = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
    runner = [] if native else [f"qemu-{arch}", "-L", prefix]
    gcc = "gcc" if native else f"{arch}-linux-gnu-gcc"
    flags = [compiler, "--target", triple, "--edition=2024", f"-Clinker={gcc}",
             "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1", "-Cpanic=unwind"]
    if libc == "musl":
        flags.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
        runner = [] if native else [f"qemu-{arch}"]
    backends = {"stock": "llvm", "rustle": plugin}
    with tempfile.TemporaryDirectory() as tmp:
        opts = dict(cwd=tmp, timeout=240, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        Path(tmp, "unwind_abi.rs").write_text(LIB)
        Path(tmp, "main.rs").write_text(MAIN)
        for level in (0, 3):
            for label, producer in backends.items():
                rlib = f"libunwind_abi_{label}.rlib"
                subprocess.run([*flags, f"-Zcodegen-backend={producer}", f"-Copt-level={level}",
                                "--crate-type=rlib", "unwind_abi.rs", "-o", rlib], check=True, **opts)
                for caller, backend in backends.items():
                    subprocess.run([*flags, f"-Zcodegen-backend={backend}", f"-Copt-level={level}",
                                    "--extern", f"unwind_abi={rlib}", "main.rs", "-o", "probe"], check=True, **opts)
                    if libc == "musl" and b"INTERP" in subprocess.check_output(["readelf", "-lW", "probe"], **opts):
                        raise AssertionError("expected a statically linked musl program")
                    subprocess.run([*runner, "./probe"], check=True, **opts)
                    print(f"{arch} {libc} variadic unwind O{level}: {caller} caller, {label} library passed", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve(strict=True), *sys.argv[3:])

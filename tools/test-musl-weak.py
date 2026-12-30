"""Check optional function pointers and direct calls sharing one symbol on static musl."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

IMPORT = """
#![no_std]
#![feature(linkage)]
#![cfg_attr(tls, feature(thread_local))]
unsafe extern "C" {
    #[cfg_attr(tls, thread_local)]
    #[linkage = "extern_weak"]
    static CALLBACK: Option<unsafe extern "C" fn(u32) -> u32>;
    #[cfg(direct)]
    #[link_name = "CALLBACK"]
    fn call(n: u32) -> u32;
}
#[unsafe(no_mangle)]
pub extern "C" fn indirect(n: u32) -> u32 {
    unsafe { match CALLBACK { Some(f) => f(n), None => 0 } }
}
#[cfg(direct)]
#[unsafe(no_mangle)]
pub extern "C" fn direct(n: u32) -> u32 { unsafe { call(n) } }
"""
APP = """
#[cfg(provide)]
#[unsafe(no_mangle)]
pub extern "C" fn CALLBACK(n: u32) -> u32 { n + 1 }
unsafe extern "C" {
    fn indirect(n: u32) -> u32;
    #[cfg(provide)]
    fn direct(n: u32) -> u32;
}
fn check() {
    assert_eq!(unsafe { indirect(41) }, if cfg!(provide) { 42 } else { 0 });
    #[cfg(provide)]
    assert_eq!(unsafe { direct(41) }, 42);
}
fn main() {
    check();
    std::thread::spawn(check).join().unwrap();
}
"""


def main(compiler, plugin):
    report = subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    for arch, triple in (("aarch64", "aarch64"), ("riscv64", "riscv64gc")):
        target = f"{triple}-unknown-linux-musl"
        native = f"host: {triple}-unknown-linux-" in report
        linker = "gcc" if native else f"{arch}-linux-gnu-gcc"
        runner = [] if native else [f"qemu-{arch}"]
        flags = [compiler, "--target", target, f"-Zcodegen-backend={plugin}", "--edition=2024",
                 "-Clink-self-contained=yes", "-Ctarget-feature=+crt-static", f"-Clinker={linker}",
                 "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1", "-Cpanic=abort"]
        with tempfile.TemporaryDirectory() as tmp:
            opts = dict(cwd=tmp, timeout=120, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
            Path(tmp, "callbacks.rs").write_text(IMPORT)
            Path(tmp, "main.rs").write_text(APP)
            for storage in ([], ["--cfg=tls"]):
                for direct in ([], ["--cfg=direct"]):
                    subprocess.run([*flags, "--crate-type=lib", "--emit=obj", *storage,
                                    *direct, "callbacks.rs"], check=True, **opts)
                    provide = ["--cfg=provide"] if direct else []
                    subprocess.run([*flags, *provide, "-Clink-arg=callbacks.o", "main.rs"],
                                   check=True, **opts)
                    if b"INTERP" in subprocess.check_output(["readelf", "-lW", "main"], **opts):
                        raise AssertionError("Expected static musl linkage")
                    subprocess.run([*runner, "./main"], check=True, **opts)
                    print(f"{target} tls={bool(storage)} direct={bool(direct)} passed", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))

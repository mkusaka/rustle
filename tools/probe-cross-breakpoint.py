"""Resume after both public Rust breakpoint calls on GNU/Linux."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

RUST = """
#![no_std]
#![feature(breakpoint, abort_immediate)]
#[unsafe(no_mangle)]
pub extern "C" fn resumed(x: u64) -> u64 {
    core::process::resumable_breakpoint();
    x
}
#[unsafe(no_mangle)]
pub extern "C" fn ordinary(x: u64) -> u64 {
    core::arch::breakpoint();
    x
}
"""

OBSERVE = """
#define _GNU_SOURCE
#include <signal.h>
#include <stdint.h>
#include <ucontext.h>
#include <unistd.h>

extern uint64_t ordinary(uint64_t);
extern uint64_t resumed(uint64_t);
static volatile sig_atomic_t count;

static void observe(int sig, siginfo_t *info, void *context) {
    ucontext_t *u = context;
    if (++count > 2) _exit(3);
#if defined(__aarch64__)
    u->uc_mcontext.pc += 4;
#elif defined(__riscv)
    unsigned long pc = u->uc_mcontext.__gregs[REG_PC];
    u->uc_mcontext.__gregs[REG_PC] = pc + ((*(uint16_t *)pc & 3) == 3 ? 4 : 2);
#elif !defined(__x86_64__)
#error Need the target instruction width and saved PC
#endif
    // On x86-64 the saved PC already points past INT3.
}

int main(void) {
    struct sigaction sa = {.sa_sigaction = observe, .sa_flags = SA_SIGINFO};
    sigemptyset(&sa.sa_mask);
    if (sigaction(SIGTRAP, &sa, NULL)) return 1;
    uint64_t marker = UINT64_C(0x123456789abcdef0);
    if (ordinary(marker) != marker || count != 1) return 2;
    if (resumed(~marker) != ~marker || count != EXPECTED) return 4;
    return 0;
}
"""


def check(compiler, plugin, target):
    host = subprocess.check_output([compiler, "-vV"], text=True)
    arch = target.split("-")[0].replace("riscv64gc", "riscv64")
    runner, gcc = [], "gcc"
    if f"host: {target}" not in host:
        gcc = f"{arch}-linux-gnu-gcc"
        shared = os.environ.get("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu")
        runner = [f"qemu-{arch}", "-L", os.environ.get(f"QEMU_{arch.upper()}_LD_PREFIX", shared)]
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        (work / "trap.rs").write_text(RUST)
        (work / "observe.c").write_text(OBSERVE)
        opts = dict(cwd=work, env=dict(os.environ, RUSTC_BOOTSTRAP="1"), check=True, timeout=90)
        for level, force in ((0, "no"), (3, "no"), (0, "yes")):
            subprocess.run([compiler, f"-Zcodegen-backend={plugin}", f"--target={target}",
                            f"-Clinker={gcc}", "--edition=2024", "-Cpanic=abort", "--crate-type=lib",
                            f"-Copt-level={level}", f"-Zforce-intrinsic-fallback={force}",
                            "--emit=obj", "trap.rs"], **opts)
            expected = 1 if force == "yes" else 2
            subprocess.run([gcc, "-fuse-ld=bfd", f"-DEXPECTED={expected}", "observe.c",
                            "trap.o", "-o", "observe"], **opts)
            subprocess.run([*runner, "./observe"], **opts)
            print(f"{target} O{level} fallback={force}: resumed, SIGTRAP count={expected}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) < 4:
        raise SystemExit("expected compiler, backend and at least one target triple")
    compiler, plugin = [Path(arg).resolve(strict=True) for arg in sys.argv[1:3]]
    for target in sys.argv[3:]:
        check(compiler, plugin, target)

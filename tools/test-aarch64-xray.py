"""Exercise ARM64 Linux XRay v2 sleds through a C caller, ELF map and trace decoder."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

SOURCE = """#![no_std]
#![feature(explicit_tail_calls, rust_tail_cc, instrument_fn)]
#![allow(incomplete_features)]
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "tail" fn active(x: u64, y: f64) -> f64 { x as f64 + y }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "tail" fn transfer(x: u64, y: f64) -> f64 { become active(x, y) }
#[unsafe(no_mangle)]
#[instrument_fn = "off"]
pub extern "C" fn bridge(x: u64, y: f64) -> f64 { transfer(x, y) }
#[repr(C)]
pub struct Large(u64, u64, u64);
#[unsafe(no_mangle)]
pub extern "C" fn large(a:u64,b:u64,c:u64,d:u64,e:u64,f:u64,g:u64,h:u64,i:u64) -> Large {
    Large(a + b + c, d + e + f, g + h + i)
}
#[unsafe(no_mangle)]
#[instrument_fn = "off"]
pub extern "C" fn excluded(x:u64) -> u64 { x }
"""

CALLER = """
#ifdef CHECK_MCOUNT
static volatile unsigned long calls;
static volatile unsigned long missing_pc;
void _mcount(unsigned long caller) {
    ++calls;
    if (caller == 0) ++missing_pc;
    /* The compiler must keep incoming integer and FP arguments alive. */
    __asm__ volatile ("movi v0.16b, #0; mov x0, #0; mov x1, #0; mov x8, #0" ::: "v0", "x0", "x1", "x8");
}
#endif
extern double bridge(unsigned long, double);
struct large { unsigned long a, b, c; };
extern struct large large(unsigned long, unsigned long, unsigned long, unsigned long,
                          unsigned long, unsigned long, unsigned long, unsigned long, unsigned long);
extern unsigned long excluded(unsigned long);
int main(void) {
    if (bridge(123, 0.5) != 123.5 || excluded(9) != 9) return 1;
    struct large result = large(1,2,3,4,5,6,7,8,9);
#ifdef CHECK_MCOUNT
    if (calls != 3 || missing_pc) return 2;
#endif
    return result.a != 6 || result.b != 15 || result.c != 24;
}
"""

# QEMU user mode exposes its helper threads via /proc/self/task. Supply a
# guest task directory for this one single-threaded probe, including a
# rejection test for a second task. On ARM hosts use the real procfs.
TASKS = """
#include <dirent.h>
#include <string.h>
DIR *__real_opendir(const char *);
DIR *__wrap_opendir(const char *path) {
    return __real_opendir(strcmp(path, "/proc/self/task") ? path : "tasks");
}
"""


def main(compiler, plugin, musl=False):
    tools = Path(__file__).resolve().parent
    decoder = runpy.run_path(str(tools / "xray.py"))
    arm = "aarch64-unknown-linux-musl" if musl else "aarch64-unknown-linux-gnu"
    cmd = [compiler, "-Zcodegen-backend=" + str(plugin)]
    report = subprocess.check_output([*cmd, "-vV"], text=True, timeout=60)
    if "(rustle-aarch64-xray-v1)" not in report:
        raise SystemExit("Expected a staged backend with AArch64 XRay")
    cross = f"host: {arm}" not in report and not (musl and "host: aarch64-unknown-linux-gnu" in report)
    gcc, runner, flags = "gcc", [], []
    if cross:
        gcc = "aarch64-linux-gnu-gcc"
        guest_lib = os.getenv("QEMU_AARCH64_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu"))
        runner = ["qemu-aarch64"] if musl else ["qemu-aarch64", "-L", guest_lib]
        flags = ["-Wl,--wrap=opendir"]

    with tempfile.TemporaryDirectory() as directory:
        cwd = Path(directory)
        if cross:
            (cwd / "tasks/1").mkdir(parents=True)
        (cwd / "caller.c").write_text(CALLER + (TASKS if cross else ""))
        (cwd / "probe.rs").write_text(SOURCE)
        runtime = ["-DRUSTLE_XRAY_MUSL"] if musl else []
        if musl:
            (cwd / "driver.rs").write_text("""
                unsafe extern "C" { fn run_probe() -> i32; }
                fn main() { assert_eq!(unsafe { run_probe() }, 0); }
            """)
        subprocess.run([gcc, *runtime, "-fPIC", "-Wall", "-Wextra", "-Werror", "-O2", "-c",
                        tools / "xray-entry.c", "-o", "runtime.o"], cwd=cwd, check=True, timeout=90)
        binary = cwd / "probe"
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUSTLE_XRAY_")}
        build = [*cmd, "--edition=2024", "--target=" + arm, "-Clinker=" + gcc, "--crate-type=lib",
                 "-Cpanic=abort", "-Ccodegen-units=1", "-O", "--emit=obj=probe.o", "probe.rs"]
        subprocess.run([*build, "-Zinstrument-xray=instruction-threshold=1000000,ignore-loops"],
                       cwd=cwd, check=True, timeout=120)
        sections = subprocess.check_output(["readelf", "-SW", "probe.o"], cwd=cwd, text=True, timeout=30)
        if "xray_instr_map" in sections:
            raise SystemExit("Unexpected ARM64 sled map for filtered functions")
        modes = [("always", False), ("always,skip-exit", False), ("always,skip-entry", False)]
        if "(rustle-aarch64-mcount-v1)" in report:
            modes.append(("instruction-threshold=0,ignore-loops", True))
        for mode, mcount in modes:
            hooks = ["-Zinstrument-mcount=yes"] if mcount else []
            if "(rustle-aarch64-pfe-v1)" in report:
                if mode == "always,skip-exit":
                    hooks.append("-Zpatchable-function-entry=255")
                if mcount:
                    hooks.append("-Zpatchable-function-entry=8,3")
            defines = ["-DCHECK_MCOUNT"] if mcount else []
            subprocess.run([*build, "-Zinstrument-xray=" + mode, *hooks], cwd=cwd, check=True, timeout=120)
            if musl:
                subprocess.run([gcc, "-O2", "-fPIE", "-Dmain=run_probe", *defines, "-c", "caller.c"],
                               cwd=cwd, check=True, timeout=90)
                subprocess.run([*cmd, "--edition=2024", "--target=" + arm, "-Clinker=" + gcc,
                                "-Clink-self-contained=yes", "-Ctarget-feature=+crt-static",
                                "-Clink-arg=-fuse-ld=bfd", "-Clink-arg=-Wl,--build-id=sha1",
                                *["-Clink-arg=" + arg for arg in flags],
                                "-Zpre-link-arg=caller.o", "-Zpre-link-arg=runtime.o",
                                "-Zpre-link-arg=probe.o", "driver.rs", "-o", binary],
                               cwd=cwd, check=True, timeout=180)
                headers = subprocess.check_output(["readelf", "-lWd", binary], cwd=cwd, timeout=30)
                if b"INTERP" in headers or b"NEEDED" in headers:
                    raise SystemExit("Unexpected dynamic musl binary")
            else:
                subprocess.run([gcc, "-fuse-ld=bfd", "-O2", "-fPIE", "-pie", "-Wl,--build-id=sha1",
                                "-Wl,--gc-sections", *flags, *defines, "caller.c", "runtime.o", "probe.o",
                                "-ldl", "-o", binary], cwd=cwd, check=True, timeout=90)
            subprocess.run([*runner, binary], env=env, cwd=cwd, check=True, timeout=60)
            names = decoder["entry_names"](binary)
            expected = [(name, kind) for name, result in (("transfer", "tail"), ("active", "return"),
                                                         ("large", "return"))
                        for kind in ("entry", result)
                        if ("skip-entry" not in mode if kind == "entry" else "skip-exit" not in mode)]
            if sorted(names.values()) != sorted(expected):
                raise SystemExit(f"Incorrect ARM64 XRay map for {mode}: {names}")
            for timed in ("0", "1"):
                path = cwd / f"{mode}-{timed}.bin"
                active = dict(env, RUSTLE_XRAY_FILE=str(path), RUSTLE_XRAY_TIMED=timed,
                              RUSTLE_XRAY_BUILD_ID=timed)
                if cross and mode == "always" and timed == "0":
                    second = cwd / "tasks/2"
                    second.mkdir()
                    bad = subprocess.run([*runner, binary], env=active, cwd=cwd, timeout=60,
                                         capture_output=True)
                    if bad.returncode != 125 or path.exists():
                        raise SystemExit("Activation did not reject multiple tasks")
                    second.rmdir()
                subprocess.run([*runner, binary], env=active, cwd=cwd, check=True, timeout=60)
                with path.open("rb") as stream:
                    if timed == "1" and stream.read(8) != b"RXELF001":
                        raise SystemExit("Missing ARM64 XRay build ID")
                    stream.seek(0)
                    events = list(decoder["entry_events"](stream, names, binary))
                suffix = "" if timed == "1" else " (sequence only)"
                if [(e["name"], e["cat"]) for e in events] != [(n, k + suffix) for n, k in expected]:
                    raise SystemExit(f"Unexpected ARM64 events for {mode}: {events}")
                if timed == "1":
                    times = [e["args"]["monotonic_ns"] for e in events]
                    if times != sorted(times) or not times[0] or any(e["pid"] != e["tid"] for e in events):
                        raise SystemExit("Invalid timestamps or single-threaded task IDs")
    print(f"AArch64 XRay: {len(modes)} map modes, {2 * len(modes)} traces, argument and indirect result preservation passed")


if __name__ == "__main__":
    if sys.argv[3:] not in ([], ["--musl"]):
        raise SystemExit("expected compiler plugin [--musl]")
    main(sys.argv[1], Path(sys.argv[2]).resolve(), musl="--musl" in sys.argv[3:])

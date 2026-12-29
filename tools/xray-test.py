"""Check native trace opt-in, argument preservation, tail calls and per-thread order."""
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

tools = Path(__file__).resolve().parent
compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
events = runpy.run_path(str(tools / "xray.py"))["events"]
source = """#![feature(explicit_tail_calls, instrument_fn)]
#![allow(incomplete_features)]
#[inline(never)]
#[unsafe(no_mangle)]
pub fn traced(x: u64, y: f64) -> f64 {
    std::hint::black_box(x) as f64 + y
}
#[inline(never)]
#[unsafe(no_mangle)]
pub fn tail(x: u64, y: f64) -> f64 {
    become traced(x, y)
}
#[inline(never)]
#[instrument_fn = "off"]
#[unsafe(no_mangle)]
pub fn excluded(x: u64, y: f64) -> f64 {
    tail(x, y)
}
struct Guard<'a>(&'a mut bool);
impl Drop for Guard<'_> {
    fn drop(&mut self) {
        cleanup_marker(self.0);
    }
}

#[inline(never)]
#[unsafe(no_mangle)]
pub fn cleanup_marker(dropped: &mut bool) {
    *dropped = true;
}

#[inline(never)]
#[unsafe(no_mangle)]
pub fn traced_cleanup(dropped: &mut bool, fail: bool) {
    let _guard = Guard(dropped);
    if std::hint::black_box(fail) {
        std::panic::panic_any(73u32);
    }
}

fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    let mut dropped = false;
    let caught = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        traced_cleanup(&mut dropped, true)
    })).unwrap_err();
    assert_eq!(caught.downcast_ref::<u32>(), Some(&73));
    assert!(dropped);
    dropped = false;
    traced_cleanup(&mut dropped, false);
    assert!(dropped);
    let handles: Vec<_> = (0..3).map(|i| std::thread::spawn(move || {
        assert_eq!(excluded(i, 0.25), i as f64 + 0.25);
    })).collect();
    for h in handles { h.join().unwrap(); }
}
"""
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    raw = root / "events"
    (root / "trace.rs").write_text(source)
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", RUSTLE_TRACE_FILE=str(raw))

    def run(*cmd):
        subprocess.run(cmd, cwd=root, env=env, check=True, timeout=120)

    run("gcc", "-Wall", "-Wextra", "-Werror", "-O2", "-fPIC", "-c",
        tools / "xray.c", "-o", "trace-hook.o")
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Clinker=gcc",
           "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "trace.rs"]
    # Without the opt-in cfg, linking needs no trace runtime.
    run(*cmd)
    run("./trace")
    for level in (0, 3):
        raw.write_bytes(b"")
        run(*cmd, "--cfg=rustle_native_trace", "-Clink-arg=trace-hook.o", f"-Copt-level={level}")
        run("./trace")
        threads = {}
        cleanup = []
        with raw.open("rb") as stream:
            for event in events(stream):
                name = event["name"]
                if name in ("traced_cleanup", "cleanup_marker"):
                    cleanup.append((name, event["cat"]))
                if name in ("traced", "tail", "excluded"):
                    threads.setdefault(event["tid"], []).append((name, event["cat"]))
        expected_cleanup = [
            ("traced_cleanup", "entry"), ("cleanup_marker", "entry"),
            ("cleanup_marker", "return"), ("traced_cleanup", "unwind"),
            ("traced_cleanup", "entry"), ("cleanup_marker", "entry"),
            ("cleanup_marker", "return"), ("traced_cleanup", "return"),
        ]
        if cleanup != expected_cleanup:
            raise SystemExit(f"Unexpected native trace cleanup order at O{level}")
        expected = [("tail", "entry"), ("tail", "tail"),
                    ("traced", "entry"), ("traced", "return")]
        if len(threads) != 3 or any(seq != expected for seq in threads.values()):
            raise SystemExit(f"Unexpected native trace events at O{level}")

    # An open error or full output device must fail the command, even if
    # another process has already contributed valid events to the trace.
    for bad in (root / "absent", Path("/dev/full")):
        failed = subprocess.run(["./trace"], cwd=root, timeout=30, capture_output=True,
                                env=dict(env, RUSTLE_TRACE_FILE=str(bad)))
        if failed.returncode != 125 or b"Rustle trace output failed" not in failed.stderr:
            raise SystemExit("Native trace output failure was not propagated")


# Entry-only XRay is separate from native callback tracing. Check the ELF
# ABI on disk and run with inactive sleds, without linking a trace runtime.

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")

    def output(*args):
        return subprocess.check_output(args, cwd=root, env=env, text=True, timeout=120)

    (root / "sled.rs").write_text("""
#![no_std]
#![feature(instrument_fn)]
#![allow(improper_ctypes_definitions)]
use core::arch::x86_64::__m256i;
#[unsafe(no_mangle)]
pub extern "C" fn active(x: u64) -> u64 { x ^ 1 }
#[unsafe(no_mangle)]
#[instrument_fn = "off"]
pub extern "C" fn inactive(x: u64) -> u64 { x ^ 2 }
#[unsafe(no_mangle)]
pub extern "C" fn discarded(x: u64) -> u64 { x ^ 3 }
#[unsafe(no_mangle)]
#[target_feature(enable = "avx2")]
pub unsafe extern "C" fn wide(x: __m256i) -> __m256i { x }
""")
    (root / "sled.c").write_text("""
#include <stdint.h>
typedef uint64_t Vec __attribute__((vector_size(32)));
extern uint64_t active(uint64_t), inactive(uint64_t);
extern Vec wide(Vec);
__attribute__((target("avx2"))) static int check_wide(void) {
    Vec v = wide((Vec){1, 2, 3, 4});
    return v[0] != 1 || v[1] != 2 || v[2] != 3 || v[3] != 4;
}
int main(void) {
    if (active(43) != 42 || inactive(40) != 42) return 1;
    return __builtin_cpu_supports("avx2") && check_wide();
}
""")
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=1",
           "-Cpanic=abort", "--crate-type=lib", "-Zfunction-sections=yes",
           "-Zinstrument-xray=always,skip-exit", "sled.rs"]
    for conflict in ("-Zinstrument-mcount=fentry", "-Zpatchable-function-entry=5",
                     "-Zcf-protection=branch"):
        error = subprocess.run([*cmd, "--emit=obj", conflict], cwd=root, env=env,
                               capture_output=True, timeout=60)
        if error.returncode != 1 or b"-Zinstrument-xray is not supported" not in error.stderr:
            raise SystemExit("XRay entry instrumentation did not reject conflicting options")
    for level in (0, 3):
        output(*cmd, "--emit=obj,asm", f"-Copt-level={level}")
        output("as", "--64", "--fatal-warnings", "sled.s", "-o", "reassembled.o")
        for obj in ("sled.o", "reassembled.o"):
            # Before final GC, require one separate link-ordered v2 map per
            # instrumented public entry, including the otherwise dead function.
            functions = {row[7]: row[6] for line in output("readelf", "-sW", obj).splitlines()
                         if len(row := line.split()) >= 8 and row[3] == "FUNC"}
            maps = [line.split() for line in output("readelf", "-SW", obj).splitlines()
                    if "xray_instr_map" in line.split()]
            relocations = [part for part in output("readelf", "-rW", obj).split("Relocation section ")
                           if part.startswith("'.relaxray_instr_map'")]
            expected = {functions[name] for name in ("active", "wide", "discarded")}
            if (len(maps) != 3 or len(expected) != 3 or {row[-3] for row in maps} != expected
                    or any(int(row[-6], 16) != 32 or "L" not in row[-4] for row in maps)
                    or len(relocations) != 3 or any(r.count("R_X86_64_PC64") != 2 for r in relocations)):
                raise SystemExit(f"Incorrect XRay sections or relocations in {obj} at opt-level={level}")
            output("gcc", "-fuse-ld=bfd", "-pie", "-fPIE", "-Wl,--gc-sections,-z,text",
                   "sled.c", obj, "-o", "probe")
            output("./probe")
            symbols = {line.split()[2]: int(line.split()[0], 16)
                       for line in output("gcc-nm", "probe").splitlines() if len(line.split()) == 3}
            sections = {row[1]: int(row[3], 16) for line in output("objdump", "-h", "probe").splitlines()
                        if len(row := line.split()) > 3 and row[0].isdigit()}
            output("objcopy", "--dump-section", "xray_instr_map=map.bin",
                   "--dump-section", ".text=code.bin", "probe")
            code = (root / "code.bin").read_bytes()
            targets = []
            for i, (sled, function, flags) in enumerate(struct.iter_unpack(
                    "<qq16s", (root / "map.bin").read_bytes())):
                base = sections["xray_instr_map"] + 32 * i
                pc = base + sled
                if pc % 2 or pc != base + 8 + function or flags != bytes([0, 1, 2]) + bytes(13):
                    raise SystemExit("Incorrect XRay v2 entry metadata")
                offset = pc - sections[".text"]
                if code[offset:offset + 11] != b"\xeb\x09" + b"\x90" * 9:
                    raise SystemExit("Incorrect XRay function entry")
                targets.append(pc)
            names = ("active", "wide", "inactive", "discarded")
            counts = [targets.count(symbols.get(name)) for name in names]
            if counts != [1, 1, 0, 0] or len(targets) != 2 or "discarded" in symbols:
                raise SystemExit(
                    f"Unexpected XRay entries in {obj} at opt-level={level}: "
                    f"{dict(zip(names, counts))}, other={len(targets) - sum(counts)}, "
                    f"discarded_live={'discarded' in symbols}"
                )

"""Check native trace opt-in, argument preservation, tail calls and per-thread order."""
import json
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import time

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


# XRay sleds are separate from native callback tracing. Check the ELF
# ABI on disk, then run with and without the opt-in entry runtime.

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")

    env.pop("RUSTLE_XRAY_FILE", None)
    env.pop("RUSTLE_XRAY_TIMED", None)
    env.pop("RUSTLE_XRAY_BUILD_ID", None)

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
pub extern "C" fn discarded(x: f64) -> f64 { x + 1.23456789 }
#[unsafe(no_mangle)]
#[target_feature(enable = "avx2")]
pub unsafe extern "C" fn wide(x: __m256i) -> __m256i { x }
""")
    (root / "sled.c").write_text("""
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
typedef uint64_t Vec __attribute__((vector_size(32)));
extern uint64_t active(uint64_t), inactive(uint64_t);
extern Vec wide(Vec);
__attribute__((target("avx2"))) static int check_wide(void) {
    Vec v = wide((Vec){1, 2, 3, 4});
    return v[0] != 1 || v[1] != 2 || v[2] != 3 || v[3] != 4;
}
static void *worker(void *error_marker) {
    for (uint64_t i = 0; i < 128; ++i)
        if (active(i) != (i ^ 1) || inactive(i) != (i ^ 2)) return error_marker;
    return NULL;
}
int main(void) {
    pthread_t workers[2];
    if (active(43) != 42 || inactive(40) != 42) return 1;
    if (__builtin_cpu_supports("avx2")) {
        if (check_wide()) return 2;
        puts("avx2");
    }
    for (int i = 0; i < 2; ++i)
        if (pthread_create(&workers[i], NULL, worker, &workers[i])) return 3;
    for (int i = 0; i < 2; ++i) {
        void *error;
        if (pthread_join(workers[i], &error) || error) return 4;
    }
    return 0;
}
""")
    output("gcc", "-O2", "-fPIE", "-fcf-protection=full", "-Wall", "-Wextra", "-Werror", "-c",
           tools / "xray-entry.c", "-o", "runtime.o")
    link = ["gcc", "-pthread", "-fuse-ld=bfd", "-pie", "-fPIE",
            "-Wl,--gc-sections,-z,text,-z,start-stop-gc"]
    live = dict(env, RUSTLE_XRAY_FILE="entries.bin")

    def unavailable(settings=live):
        failure = subprocess.run(["./probe"], cwd=root, env=settings, capture_output=True, timeout=30)
        if failure.returncode != 125 or b"Rustle XRay entry tracing unavailable" not in failure.stderr:
            raise SystemExit("XRay runtime did not report unavailable tracing")

    (root / "empty.c").write_text("int main(void) { return 0; }")
    output(*link, "empty.c", "runtime.o", "-o", "probe")
    output("./probe")
    unavailable()
    (root / "invalid.c").write_text("""
__attribute__((section("xray_instr_map"))) const char broken[31] = {0};
int main(void) { return broken[0]; }
""")
    output(*link, "-Wl,--no-gc-sections", "invalid.c", "runtime.o", "-o", "probe")
    output("./probe")
    unavailable()
    # An entry map may skip a run of patch NOPs, never arbitrary code.
    (root / "invalid.s").write_text("""
.text
.balign 2
.Lowner:
.byte 0x90,0xcc
.Lsled:
.byte 0xeb,9
.fill 9,1,0x90
ret
.pushsection xray_instr_map,"ao",@progbits,.Lowner
.balign 8
.quad .Lsled-.,.Lowner-.
.byte 0,1,2
.zero 13
.popsection
.section .note.GNU-stack,"",@progbits
""")
    output(*link, "-Wl,--no-gc-sections", "empty.c", "invalid.s", "runtime.o", "-o", "probe")
    unavailable()
    # A jump-over return must be followed immediately by the thunk jump.
    malformed = (root / "invalid.s").read_text().replace(".byte 0,1,2", ".byte 1,1,2")
    (root / "invalid.s").write_text(malformed.replace(".byte 0x90,0xcc", ".byte 0x90,0x90"))
    output(*link, "-Wl,--no-gc-sections", "empty.c", "invalid.s", "runtime.o", "-o", "probe")
    unavailable()
    if (root / "entries.bin").exists():
        raise SystemExit("XRay created output without a valid entry map")
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=1",
           "-Cpanic=abort", "--crate-type=lib", "-Zfunction-sections=yes", "sled.rs"]
    forced = "-Zinstrument-xray=always,skip-exit"
    for conflict in ("-Zinstrument-mcount=fentry-record", "-Zinstrument-mcount=fentry-nop-record"):
        error = subprocess.run([*cmd, forced, "--emit=obj", conflict], cwd=root, env=env,
                               capture_output=True, timeout=60)
        if error.returncode != 1 or b"fentry" not in error.stderr:
            raise SystemExit("XRay must preserve the diagnostic for unsupported fentry records")
    # A threshold larger than either tiny, loop-free function must not
    # suppress a forced sled. Exercise each modifier and reversed order.
    for level, flag in (
        (0, forced),
        (3, forced),
        (3, forced + ",ignore-loops"),
        (3, forced + ",instruction-threshold=1000000"),
        (3, "-Zinstrument-xray=instruction-threshold=1000000,ignore-loops,skip-exit,always"),
    ):
        output(*cmd, flag, "--emit=obj,asm", f"-Copt-level={level}")
        output("as", "--64", "--fatal-warnings", "sled.s", "-o", "reassembled.o")
        for obj in ("sled.o", "reassembled.o"):
            # Before final GC, require one separate link-ordered v2 map per
            # instrumented public entry, including the otherwise dead function.
            symbols = [row for line in output("readelf", "-sW", obj).splitlines()
                       if len(row := line.split()) >= 8 and row[3] == "FUNC"]
            functions = {row[7]: row[6] for row in symbols}
            # Per-function sections begin at the aligned public entry,
            # even if CLIF requires extra padding for embedded constants.
            if any(int(row[1], 16) for row in symbols if row[7] in ("active", "wide", "discarded")):
                raise SystemExit("XRay shifted a public symbol off its section alignment")
            maps = [line.split() for line in output("readelf", "-SW", obj).splitlines()
                    if "xray_instr_map" in line.split()]
            relocations = [part for part in output("readelf", "-rW", obj).split("Relocation section ")
                           if part.startswith("'.relaxray_instr_map'")]
            expected = {functions[name] for name in ("active", "wide", "discarded")}
            if (len(maps) != 3 or len(expected) != 3 or {row[-3] for row in maps} != expected
                    or any(int(row[-6], 16) != 32 or "L" not in row[-4] for row in maps)
                    or len(relocations) != 3 or any(r.count("R_X86_64_PC64") != 2 for r in relocations)):
                raise SystemExit(f"Incorrect XRay sections or relocations in {obj} at opt-level={level}")
            output(*link, "sled.c", obj, "-o", "probe")
            expected_stdout = output("./probe")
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

            output(*link, "sled.c", obj, "runtime.o", "-o", "probe")
            if output("./probe") != expected_stdout or (root / "entries.bin").exists():
                raise SystemExit("XRay runtime did not default to inactive")
            addresses = {line.split()[2]: int(line.split()[0], 16)
                         for line in output("gcc-nm", "probe").splitlines() if len(line.split()) == 3}
            if "discarded" in addresses:
                raise SystemExit("Linking the XRay runtime retained a discarded entry")
            actual = subprocess.check_output(["./probe"], cwd=root, env=live, text=True, timeout=30)
            if actual != expected_stdout:
                raise SystemExit("Active XRay changed the program output")
            trace = root / "entries.bin"
            raw = trace.read_bytes()
            threads = {}
            for tid, pc in struct.iter_unpack("<QQ", raw):
                threads.setdefault(tid, []).append(pc)
            main = [addresses["active"]]
            if actual == "avx2\n":
                main.append(addresses["wide"])
            worker = [addresses["active"]] * 128
            if not all(threads) or sorted(threads.values()) != sorted([main, worker, worker]):
                raise SystemExit(f"Incorrect live XRay trace in {obj} at opt-level={level}")
            unavailable()  # Never overwrite a previous run.
            if trace.read_bytes() != raw:
                raise SystemExit("XRay clobbered an existing trace")
            convert = [sys.executable, tools / "xray.py", "--entries", trace,
                       "-o", "entries.json", "--elf"]
            output(*convert, "probe")
            result = root / "entries.json"
            decoded = json.loads(result.read_text())["traceEvents"]
            functions = {addresses[name]: name for name in ("active", "wide")}
            records = struct.iter_unpack("<QQ", raw)
            for index, (event, (tid, pc)) in enumerate(zip(decoded, records, strict=True)):
                if (event["tid"] != tid or event["name"] != functions[pc]
                        or event["ts"] != index or event["ph"] != "i"
                        or event["args"] != {"sequence": index, "elf_pc": hex(pc)}):
                    raise SystemExit("Wrong XRay function, thread or sequence number")
            result.unlink()
            trace.unlink()

            unavailable(dict(live, RUSTLE_XRAY_TIMED="invalid"))
            before = time.monotonic_ns()
            with subprocess.Popen(["./probe"], cwd=root, env=dict(live, RUSTLE_XRAY_TIMED="1"),
                                  stdout=subprocess.PIPE, text=True) as process:
                timed_stdout, _ = process.communicate(timeout=30)
            after = time.monotonic_ns()
            if process.returncode or timed_stdout != expected_stdout:
                raise SystemExit("Timed XRay changed the program output")
            timed = trace.read_bytes()
            if not timed.startswith(b"RXTIME01"):
                raise SystemExit("Missing timed XRay header")
            output(*convert, "probe")
            decoded = json.loads(result.read_text())["traceEvents"]
            result.unlink()
            threads, last = {}, {}
            records = struct.iter_unpack("<4Q", timed[8:])
            for index, (event, (tid, pc, pid, ns)) in enumerate(zip(decoded, records, strict=True)):
                if (not last.get(tid, before) <= ns <= after or pid != process.pid
                        or event["pid"] != pid or event["tid"] != tid or event["ts"] != ns / 1000
                        or event["args"] != {"sequence": index, "elf_pc": hex(pc), "monotonic_ns": ns}
                        or event["name"] != functions[pc] or event["cat"] != "entry"):
                    raise SystemExit("Incorrect timed XRay event")
                threads.setdefault(tid, []).append(pc)
                last[tid] = ns
            if threads.pop(process.pid, None) != main or list(threads.values()) != [worker, worker]:
                raise SystemExit("Timed XRay lost or reordered thread events")
            if level == 0 and obj == "sled.o":
                output("strip", "-o", "stripped", "probe")
                for binary, data, message in (
                    ("stripped", raw, b"unstripped"),
                    ("probe", raw[:-1], b"Truncated"),
                    ("probe", timed[:-1], b"Truncated"),
                    ("probe", timed[:8], b"No XRay entry events"),
                    ("probe", timed[:24] + bytes(8) + timed[32:], b"process ID"),
                    ("probe", struct.pack("<QQ", 0, addresses["active"]), b"thread ID"),
                    ("probe", struct.pack("<QQ", 1, addresses["inactive"]), b"Unknown XRay entry"),
                    ("probe", b"", b"No XRay entry events"),
                ):
                    trace.write_bytes(data)
                    error = subprocess.run([*convert, binary], cwd=root, env=env,
                                           capture_output=True, timeout=30)
                    if error.returncode != 2 or message not in error.stderr or result.exists():
                        raise SystemExit("Missing diagnostic or partial JSON for invalid XRay input")
            trace.unlink()

    # Prescribe two same-size IDs so the symbol and sled addresses stay
    # identical. The converter must reject even a plausible stale binary.
    build_id = bytes.fromhex("0123456789abcdef" * 2)
    for name, identity in (("probe", build_id), ("stale", build_id[::-1])):
        output(*link, "sled.c", "sled.o", "runtime.o", "-Wl,--build-id=0x" + identity.hex(), "-o", name)
    unavailable(dict(live, RUSTLE_XRAY_BUILD_ID="invalid"))
    for mode in ("0", "1"):
        actual = subprocess.check_output(["./probe"], cwd=root, timeout=30, text=True,
                                         env=dict(live, RUSTLE_XRAY_BUILD_ID="1", RUSTLE_XRAY_TIMED=mode))
        identified = trace.read_bytes()
        header = b"RXELF001" + struct.pack("<Q", len(build_id)) + build_id
        if mode == "1":
            header += b"RXTIME01"
        if actual != expected_stdout or not identified.startswith(header):
            raise SystemExit("Incorrect XRay build ID header")
        output(*convert, "probe")
        if not json.loads(result.read_text())["traceEvents"]:
            raise SystemExit("Missing events in identified trace")
        result.unlink()
        for executable, data in (("stale", identified), ("probe", identified[:20]),
                                 ("probe", b"RXELF001" + struct.pack("<Q", 65))):
            trace.write_bytes(data)
            error = subprocess.run([*convert, executable], cwd=root, env=env,
                                   capture_output=True, timeout=30)
            if error.returncode != 2 or b"build ID" not in error.stderr or result.exists():
                raise SystemExit("Missing build ID diagnostic or partial JSON")
        trace.unlink()
    output(*link, "sled.c", "sled.o", "runtime.o", "-Wl,--build-id=none", "-o", "probe")
    unavailable(dict(live, RUSTLE_XRAY_BUILD_ID="1"))
    if trace.exists():
        raise SystemExit("XRay created an identified trace for an executable with no build ID")

    # A non-self become transfers control without returning to its own
    # epilogue. Require a tail sled there and a return sled on the callee.
    source = (root / "sled.rs").read_text().replace(
        "#![feature(instrument_fn)]",
        "#![feature(instrument_fn, explicit_tail_calls)]\n#![allow(incomplete_features)]",
    ).replace('pub extern "C" fn active', '#[inline(never)]\npub extern "C" fn active')
    (root / "sled.rs").write_text(source + """
#[unsafe(no_mangle)]
pub extern "C" fn transfer(x: u64) -> u64 { become active(x) }
""")
    source = (root / "sled.c").read_text().replace(
        "int main(void) {", "extern uint64_t transfer(uint64_t);\nint main(void) {\n"
        "    if (transfer(41) != 40) return 5;")
    (root / "sled.c").write_text(source)
    def check_landing(exe):
        for symbol in ("active", "transfer", "wide"):
            code = output("objdump", "-d", f"--disassemble={symbol}", exe)
            if f"<{symbol}>:" not in code or "endbr64" not in code.split(f"<{symbol}>:")[1].splitlines()[1]:
                raise SystemExit(f"Missing indirect entry at {symbol}")

    for level, skip_entry, cet in (
        (0, False, "none"), (3, False, "none"), (0, True, "none"), (3, True, "none"),
        (0, False, "branch"), (3, True, "branch"), (3, False, "full"), (0, True, "return"),
    ):
        mode = "always,skip-entry" if skip_entry else "always"
        output(*cmd, f"-Zinstrument-xray={mode}", f"-Zcf-protection={cet}", "--emit=obj,asm", f"-Copt-level={level}")
        output("as", "--64", "--fatal-warnings", "sled.s", "-o", "reassembled.o")
        for obj in ("sled.o", "reassembled.o"):
            output(*link, "sled.c", obj, "runtime.o", "-o", "probe")
            if cet in ("branch", "full"):
                check_landing("probe")
            expected_stdout = output("./probe")
            output("objcopy", "--dump-section", "xray_instr_map=map.bin", "probe")
            records = struct.iter_unpack("<qq16s", (root / "map.bin").read_bytes())
            kinds = {flags[0] for _, _, flags in records}
            if kinds != ({1, 2} if skip_entry else {0, 1, 2}):
                raise SystemExit(f"Unexpected XRay sled kinds for {mode}: {kinds}")
            active = subprocess.run(["./probe"], cwd=root, env=dict(live, RUSTLE_XRAY_TIMED="1"),
                                    capture_output=True, check=True, text=True, timeout=30)
            if active.stdout != expected_stdout:
                raise SystemExit("XRay return or tail instrumentation changed stdout")
            output(*convert, "probe")
            threads = {}
            for event in json.loads(result.read_text())["traceEvents"]:
                threads.setdefault(event["tid"], []).append((event["name"], event["cat"]))
            pair = [("active", "entry"), ("active", "return")]
            main = [("transfer", "entry"), ("transfer", "tail")] + pair * 2
            if active.stdout == "avx2\n":
                main += [("wide", "entry"), ("wide", "return")]
            if skip_entry:
                main = [item for item in main if item[1] != "entry"]
                pair = [("active", "return")]
            if sorted(threads.values()) != sorted([main, pair * 128, pair * 128]):
                raise SystemExit(f"Wrong XRay exit sequence in {obj} at opt-level={level}")
            result.unlink()
            trace.unlink()

    # Unforced selection uses the private body even for a public wide
    # wrapper. Keep a tiny forced function so every link has a live map.
    with (root / "sled.rs").open("a") as rust:
        rust.write("""
#[unsafe(no_mangle)]
#[instrument_fn = "on"]
pub extern "C" fn forced_marker(x: u64) -> u64 { x ^ 4 }
#[unsafe(no_mangle)]
pub extern "C" fn looped(mut n: u64) -> u64 {
    let mut sum = 0u64;
    while n != 0 {
        sum = sum.wrapping_add(n);
        n = n.wrapping_sub(1);
    }
    sum
}
""")
    source = (root / "sled.c").read_text().replace(
        "int main(void) {", "extern uint64_t forced_marker(uint64_t), looped(uint64_t);\n"
        "int main(void) {\n    if (forced_marker(46) != 42 || looped(8) != 36) return 6;")
    (root / "sled.c").write_text(source)
    all_functions = {"active", "wide", "transfer", "forced_marker", "looped"}
    lookup = runpy.run_path(str(tools / "xray.py"))["entry_names"]
    for flag, wanted in (
        ("-Zinstrument-xray", {"looped", "forced_marker"}),
        ("-Zinstrument-xray=instruction-threshold=1000000", {"looped", "forced_marker"}),
        ("-Zinstrument-xray=ignore-loops,instruction-threshold=1000000", {"forced_marker"}),
        ("-Zinstrument-xray=instruction-threshold=0,ignore-loops", all_functions),
        ("-Zinstrument-xray=instruction-threshold=1,ignore-loops", all_functions),
        ("-Zinstrument-xray=instruction-threshold=18446744073709551615", {"forced_marker"}),
    ):
        output(*cmd, flag, "-Zcf-protection=branch", "--emit=obj", "-Copt-level=3")
        output(*link, "sled.c", "sled.o", "runtime.o", "-o", "probe")
        check_landing("probe")
        sites = lookup(root / "probe")
        checked = all_functions | {"inactive"}
        selected = {name for name, _ in sites.values() if name in checked}
        if selected != wanted:
            raise SystemExit(f"Unexpected XRay selection for {flag}: {sorted(selected)}")
        for name in wanted:
            kinds = {kind for owner, kind in sites.values() if owner == name}
            if kinds != {"entry", "tail" if name == "transfer" else "return"}:
                raise SystemExit(f"Wrong event kinds for {name} under {flag}")
        subprocess.run(["./probe"], cwd=root, env=live, check=True, capture_output=True, timeout=30)
        traced = {sites[pc][0] for _, pc in struct.iter_unpack("<QQ", trace.read_bytes())}
        expected = wanted if expected_stdout == "avx2\n" else wanted - {"wide"}
        if traced & checked != expected:
            raise SystemExit(f"Unexpected live XRay selection for {flag}")
        trace.unlink()

    # Count calls in a register-preserving GNU hook, independent of XRay's
    # thread-local log. The two workers make 256 calls to active, and main
    # makes five eligible calls, including transfer and its tail callee.
    before, marker, after = (root / "sled.c").read_text().rpartition("return 0;")
    assert marker
    (root / "hooks.c").write_text(before + """
    extern uint64_t hook_count;
    return hook_count != 261 + !!__builtin_cpu_supports("avx2");
""" + after)
    for hook, mode, pads in (
        ("yes", "always", []),
        ("fentry", "always,skip-entry", []),
        ("fentry", "always,skip-exit", ["-Zpatchable-function-entry=8,3"]),
        ("fentry", "always", ["-Zpatchable-function-entry=8,3", "-Zcf-protection=branch"]),
        ("fentry", "ignore-loops,instruction-threshold=1000000", ["-Zpatchable-function-entry=8,3"]),
    ):
        symbol = "__fentry__" if hook == "fentry" else "mcount"
        (root / "hook.s").write_text(f"""
.comm hook_count,8,8
.text
.globl {symbol}
.type {symbol},@function
{symbol}:
    endbr64
    lock incq hook_count(%rip)
    ret
.size {symbol},.-{symbol}
.section .note.GNU-stack,"",@progbits
""")
        output(*cmd, f"-Zinstrument-xray={mode}", f"-Zinstrument-mcount={hook}", *pads,
               "--emit=obj,asm", "-Copt-level=3")
        output("as", "--64", "--fatal-warnings", "sled.s", "-o", "reassembled.o")
        wanted = all_functions if mode.startswith("always") else {"forced_marker"}
        for obj in ("sled.o", "reassembled.o"):
            output(*link, "hooks.c", "hook.s", obj, "runtime.o", "-o", "probe")
            if output("./probe") != expected_stdout:
                raise SystemExit("GNU profiling changed application output")
            sites = lookup(root / "probe")
            active = subprocess.run(["./probe"], cwd=root, env=live, check=True,
                                    capture_output=True, text=True, timeout=30)
            if active.stdout != expected_stdout:
                raise SystemExit("Combined GNU profiling and XRay changed application output")
            traced = [sites[pc] for _, pc in struct.iter_unpack("<QQ", trace.read_bytes())]
            expected = []
            for name in wanted:
                if name == "wide" and expected_stdout != "avx2\n":
                    continue
                calls = 258 if name == "active" else 1
                if "skip-entry" not in mode:
                    expected.extend([(name, "entry")] * calls)
                if "skip-exit" not in mode:
                    expected.extend([(name, "tail" if name == "transfer" else "return")] * calls)
            if sorted(t for t in traced if t[0] in checked) != sorted(expected):
                raise SystemExit(f"Wrong XRay event counts with {hook} under {mode}")
            trace.unlink()

    # Check that activating a return sled preserves the external jump.
    # The observer counts transfers and supplies a normal test-only RET.
    (root / "thunk.c").write_text(before + """
    extern uint64_t thunk_count;
    printf("%llu\\n", (unsigned long long)thunk_count);
    return 0;
""" + after)
    (root / "thunk.s").write_text("""
.comm thunk_count,8,8
.text
.globl __x86_return_thunk
.type __x86_return_thunk,@function
__x86_return_thunk:
    lock incq thunk_count(%rip)
    ret
.size __x86_return_thunk,.-__x86_return_thunk
.section .note.GNU-stack,"",@progbits
""")
    for mode, flags in (("always", []), ("always,skip-entry", ["-Zcf-protection=branch"])):
        output(*cmd, f"-Zinstrument-xray={mode}", "-Zfunction-return=thunk-extern", *flags,
               "--emit=obj,asm", "-Copt-level=3")
        output("as", "--64", "--fatal-warnings", "sled.s", "-o", "reassembled.o")
        for obj in ("sled.o", "reassembled.o"):
            output(*link, "thunk.c", "thunk.s", obj, "runtime.o", "-o", "probe")
            baseline = output("./probe")
            if int(baseline.splitlines()[-1]) < 517:
                raise SystemExit("Missing external return transfers with inactive sleds")
            sites = lookup(root / "probe")
            for name in ("active", "wide", "forced_marker"):
                if (name, "return") not in sites.values():
                    raise SystemExit(f"Missing external return map for {name}")
            active = subprocess.run(["./probe"], cwd=root, env=live, check=True,
                                    capture_output=True, text=True, timeout=30)
            if active.stdout != baseline:
                raise SystemExit("XRay activation changed the number of external returns")
            events = [sites[pc] for _, pc in struct.iter_unpack("<QQ", trace.read_bytes())]
            if (events.count(("active", "return")) != 258
                    or events.count(("transfer", "tail")) != 1
                    or events.count(("wide", "return")) != int(expected_stdout == "avx2\n")):
                raise SystemExit("Wrong return or tail events with external return thunks")
            trace.unlink()

    # Odd prefix and entry counts exercise XRay's two-byte alignment.
    # A local override with no prefix records its pad after ENDBR64.
    source = (root / "sled.rs").read_text().replace(
        'pub extern "C" fn active', '#[patchable_function_entry(entry_nops = 5, section = "own")]\n'
        'pub extern "C" fn active')
    (root / "sled.rs").write_text("#![feature(patchable_function_entry)]\n" + source)
    for mode, cet in (
        ("always", "none"), ("always", "branch"), ("always,skip-entry", "branch"),
        ("always,skip-exit", "none"), ("ignore-loops,instruction-threshold=1000000", "branch"),
    ):
        wanted = all_functions if mode.startswith("always") else {"forced_marker"}
        output(*cmd, f"-Zinstrument-xray={mode}", f"-Zcf-protection={cet}",
               "-Zpatchable-function-entry=8,3,patched", "--emit=obj,asm", "-Copt-level=3")
        output("as", "--64", "--fatal-warnings", "sled.s", "-o", "reassembled.o")
        for obj in ("sled.o", "reassembled.o"):
            output(*link, "sled.c", obj, "runtime.o", "-o", "probe")
            landing = 4 if cet == "branch" else 0
            if landing:
                check_landing("probe")
            sites = lookup(root / "probe")
            symbols = {row[2]: int(row[0], 16) for line in output("gcc-nm", "probe").splitlines()
                       if len(row := line.split()) == 3}
            base = next(int(row[3], 16) for line in output("objdump", "-h", "probe").splitlines()
                        if len(row := line.split()) > 3 and row[1] == ".text")
            output("objcopy", "--dump-section", ".text=code.bin", "--dump-section", "own=own.bin",
                   "--dump-section", "patched=patched.bin", "probe")
            code = (root / "code.bin").read_bytes()
            for name in checked:
                table, before = ("own.bin", 0) if name == "active" else ("patched.bin", 3)
                addresses = [a for a, in struct.iter_unpack("<Q", (root / table).read_bytes())]
                owner = symbols[name]
                pos = owner - base
                if (addresses.count(owner - before if before else owner + landing) != 1
                        or code[pos-before:pos] != b"\x90" * before
                        or code[pos+landing:pos+landing+5] != b"\x90" * 5):
                    raise SystemExit(f"Incorrect patch table or NOPs for {name} under {mode}")
                entry = [pc for pc, record in sites.items() if record == (name, "entry")]
                expected = [owner + landing + 6] if name in wanted and "skip-entry" not in mode else []
                if entry != expected:
                    raise SystemExit(f"Incorrect XRay entry for {name} with patchable NOPs")
            subprocess.run(["./probe"], cwd=root, env=live, check=True, capture_output=True, timeout=30)
            traced = {sites[pc] for _, pc in struct.iter_unpack("<QQ", trace.read_bytes())}
            for name in checked:
                kinds = set()
                if name in wanted and (name != "wide" or expected_stdout == "avx2\n"):
                    if "skip-entry" not in mode:
                        kinds.add("entry")
                    if "skip-exit" not in mode:
                        kinds.add("tail" if name == "transfer" else "return")
                if {kind for fn, kind in traced if fn == name} != kinds:
                    raise SystemExit(f"Wrong live XRay events for padded {name} under {mode}")
            trace.unlink()

    # A wide transfer retires the public wrapper frame instead of returning
    # through its regular epilogue. Check static ownership even on hosts
    # without AVX2, and exercise the vector registers when available.
    source = (root / "sled.rs").read_text().replace(
        'pub unsafe extern "C" fn wide(', '#[inline(never)]\npub unsafe extern "C" fn wide(')
    (root / "sled.rs").write_text(source + """
#[unsafe(no_mangle)]
#[target_feature(enable = "avx2")]
pub unsafe extern "C" fn wide_transfer(x: __m256i) -> __m256i {
    unsafe { become wide(x) }
}
""")
    (root / "vector.c").write_text((root / "sled.c").read_text().replace(" wide(", " wide_transfer("))
    for mode, thunk in (
        ("always", False), ("always,skip-entry", True), ("always,skip-exit", True),
        ("ignore-loops,instruction-threshold=0", True),
        ("ignore-loops,instruction-threshold=1000000", False),
    ):
        policy = "thunk-extern" if thunk else "keep"
        output(*cmd, f"-Zinstrument-xray={mode}", f"-Zfunction-return={policy}",
               "-Zcf-protection=branch", "-Zpatchable-function-entry=8,3",
               "--emit=obj,asm", "-Copt-level=3")
        output("as", "--64", "--fatal-warnings", "sled.s", "-o", "reassembled.o")
        for obj in ("sled.o", "reassembled.o"):
            output(*link, "vector.c", "thunk.s", obj, "runtime.o", "-o", "probe")
            sites = lookup(root / "probe")
            selected = not mode.endswith("=1000000")
            tail = selected and "skip-exit" not in mode
            if list(sites.values()).count(("wide_transfer", "tail")) != int(tail):
                raise SystemExit(f"Missing or unexpected wide tail map for {mode}")
            if output("./probe") != expected_stdout:
                raise SystemExit("Wide transfer changed application output")
            active = subprocess.run(["./probe"], cwd=root, env=live, check=True,
                                    capture_output=True, text=True, timeout=30)
            events = [sites[pc] for _, pc in struct.iter_unpack("<QQ", trace.read_bytes())]
            expected = []
            if selected and expected_stdout == "avx2\n":
                if "skip-entry" not in mode:
                    expected.append(("wide_transfer", "entry"))
                if tail:
                    expected.append(("wide_transfer", "tail"))
                if "skip-entry" not in mode:
                    expected.append(("wide", "entry"))
                if tail:
                    expected.append(("wide", "return"))
            if active.stdout != expected_stdout or [e for e in events if e[0].startswith("wide")] != expected:
                raise SystemExit(f"Incorrect wide XRay event sequence for {mode}")
            trace.unlink()

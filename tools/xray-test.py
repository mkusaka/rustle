"""Check native trace opt-in, argument preservation, tail calls and per-thread order."""
import os
from pathlib import Path
import runpy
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

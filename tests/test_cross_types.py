"""Compare scalarized aggregate arguments across crate boundaries after a leaf edit."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
LIB = Path(os.environ.get("RUSTLE_BACKEND", ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so"))
ADAPTER = os.environ.get("RUSTLE_MIR_ADAPTER") or shutil.which("rustle-mir-adapter")
MAIN = """
#![cfg_attr(not(feature="oracle"), no_std, no_main)]
#[cfg(feature="oracle")]
fn main() { std::process::exit(entry() as i32) }
#[cfg(not(feature="oracle"))]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }

// Keep the aggregate local instead of promoting a reference to a constant.
#[inline(never)]
fn input(x: u8) -> u8 { x }
pub fn entry() -> u8 {
    leaf::read(&leaf::Pair([input(40), 0, 1], true), Some(2))
}
"""
LEAF = """#![no_std]
pub struct Pair(pub [u8; 3], pub bool);
#[inline(never)]
pub fn read(p: &Pair, v: Option<u8>) -> u8 {
    if p.1 { p.0[0] ^ v.unwrap_or(0) ^ MASK } else { 0 }
}
"""


@unittest.skipUnless(LIB.is_file() and ADAPTER, "build Rustle backend and direct adapter")
class CrossTypes(unittest.TestCase):
    def test_aggregate_leaf_edit(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "src").mkdir()
        (root / "leaf/src").mkdir(parents=True)
        (root / "Cargo.toml").write_text("""[package]
name = "abi"
version = "0.0.0"
edition = "2021"
[dependencies]
leaf = { path = "leaf" }
[features]
oracle = []
[profile.dev]
panic = "abort"
""")
        (root / "leaf/Cargo.toml").write_text("""[package]
name = "leaf"
version = "0.0.0"
edition = "2021"
""")
        (root / "src/main.rs").write_text(MAIN)
        env = dict(os.environ)
        for key in ("RUSTLE_TOOLCHAIN", "RUSTLE_OHM_MIR", "RUSTLE_MIR_OUT", "RUSTC_WRAPPER",
                    "CARGO_TARGET_DIR", "RUSTC", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
            env.pop(key, None)
        env.update(PATH=str(ROOT / "bin") + os.pathsep + env["PATH"],
                   RUSTLE_EXTENDED="1", RUSTLE_MODE="daemon", RUSTLE_ENGINE="direct",
                   RUSTLE_TRACE="1", RUSTLE_SOCKET=str(root / "private/d"),
                   RUSTLE_BACKEND=str(LIB.resolve()), RUSTLE_MIR_ADAPTER=str(ADAPTER))

        def cargo(expected, *args, **options):
            proc = subprocess.run(["cargo", "+nightly-2026-11-13", *args], cwd=root,
                                  env={**env, **options}, capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, expected, "Cargo failed" if os.getenv("CI") else proc.stderr)
            return proc.stderr

        for mask in (0, 1):
            (root / "leaf/src/lib.rs").write_text(LEAF.replace("MASK", str(mask)))
            expected = 42 + mask
            cargo(expected, "run", "--features", "oracle", "--offline")
            log = cargo(expected, "rustle", "run", "--offline")
            if not mask:
                self.addCleanup(cargo, 0, "rustle", "daemon", "stop")
            cargo(expected, "rustle", "run", "--offline", RUSTLE_MODE="oneshot",
                  CARGO_TARGET_DIR=str(root / f"clean-{mask}"))
            stats = next(json.loads(s[8:]) for s in log.splitlines() if s.startswith("rustle: {"))
            if not mask:
                self.assertEqual((stats["sent"], stats["link"]), (3, "full"))
            else:
                self.assertEqual((stats["sent"], stats["reused"], stats["mir_changes"]), (1, 2, 1))
                self.assertTrue(stats["kept_patch"])
                self.assertEqual((stats["link"], stats["publish"]), ("incremental", "patch"))

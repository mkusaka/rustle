"""Exercise size and method dictionaries against ordinary monomorphization."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = Path(os.getenv("RUSTLE_BACKEND", ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so"))
HEADER = """#![no_std]
#![no_main]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }
"""
SIZE = """
#[inline(never)]
fn apply<T>(x:u8) -> u8 { x ^ const {core::mem::size_of::<T>() as u8} }
pub fn entry() -> u8 { apply::<u8>(apply::<u16>(apply::<u32>(apply::<u64>(37)))) }
"""
TRAIT = """
trait Change { fn change(x:u8) -> u8; }
impl Change for u8 { #[inline(never)] fn change(x:u8)->u8 { x ^ 1 } }
impl Change for u16 { #[inline(never)] fn change(x:u8)->u8 { x ^ 2 } }
#[inline(never)]
fn apply<T:Change>(x:u8)->u8 { T::change(x) }
pub fn entry() -> u8 { apply::<u8>(apply::<u16>(41)) }
"""


@unittest.skipUnless(BACKEND.is_file() and os.getenv("RUSTLE_MIR_ADAPTER"), "build native backend and adapter")
class Sharing(unittest.TestCase):
    def compare(self, code, counts):
        with tempfile.TemporaryDirectory() as folder:
            for mode, count in enumerate(counts):
                env = dict(os.environ, RUSTLE_SHARE_GENERICS=str(mode), RUSTLE_ENGINE="direct",
                           RUSTLE_MODE="oneshot", RUSTLE_MIR_OUT="ir.json", RUSTLE_BUILTIN_DRIVER="1")
                p = subprocess.run(["rustc", "+nightly-2026-11-13", "-Cpanic=abort",
                                    f"-Zcodegen-backend={BACKEND}", "-o", "app", "-"],
                                   input=HEADER+code, text=True, cwd=folder, env=env,
                                   capture_output=True, timeout=45)
                self.assertEqual(p.returncode, 0, p.stderr)
                graph = json.loads((Path(folder) / "ir.json").read_text())
                self.assertEqual(len(graph["functions"]), count)
                self.assertEqual(subprocess.run([Path(folder) / "app"], timeout=5).returncode, 42)

    def test_type_sizes(self):
        self.compare(SIZE, (5, 2))

    def test_trait_dispatch(self):
        self.compare(TRAIT, (5, 4))

    def test_branches_and_locals(self):
        self.compare("""
#[inline(never)]
fn branch<T>(x: u8) -> u8 {
    let mask = const {core::mem::size_of::<T>() as u8};
    if x > 9 { x ^ mask } else { x }
}
pub fn entry() -> u8 { branch::<u16>(branch::<u8>(41)) }
""", (3, 2))

    def test_distinct_abi_is_not_shared(self):
        self.compare("""
#[inline(never)]
fn id<T>(x:T)->T { x }
pub fn entry() -> u8 { if id(true) { id(42) } else { 7 } }
""", (3, 3))

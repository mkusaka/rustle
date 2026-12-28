"""Library boundaries for the opt-in Rustle MIR extensions."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from rustle.daemon import Cache
from rustle.direct import DirectIncremental
from test_direct import ADAPTER, serialized

ROOT = Path(__file__).resolve().parents[1]
BACKEND = Path(os.getenv("RUSTLE_BACKEND", ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so"))
ALLOC = """
#![no_std]
extern crate alloc;
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }

// rustc requires a global allocator even for this allocation-free Cow<u8>.
struct Null;
unsafe impl core::alloc::GlobalAlloc for Null {
    unsafe fn alloc(&self, _: core::alloc::Layout) -> *mut u8 { core::ptr::null_mut() }
    unsafe fn dealloc(&self, _: *mut u8, _: core::alloc::Layout) {}
}
#[global_allocator] static GLOBAL: Null = Null;
"""


@unittest.skipUnless(ADAPTER and BACKEND.is_file(), "build the nightly backend and direct adapter")
class Libraries(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.output = self.folder / "app"
        self.dump = self.folder / "ir.json"

    def compile(self, source, *, release=False, unsupported=False):
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUSTLE_")}
        env.update(RUSTLE_MIR_ADAPTER=ADAPTER, RUSTLE_EXTENDED="1", RUSTLE_TRACE="1",
                   RUSTLE_ENGINE="o3" if release else "direct", RUSTLE_MIR_OUT=str(self.dump))
        (self.folder / "app.rs").write_text("#![no_main]\n" + source)
        process = subprocess.run([
            "rustc", "+nightly-2026-11-13", "app.rs", "--edition=2024", "-Cpanic=abort",
            "-Copt-level=3" if release else "-Copt-level=0", "-Zmir-opt-level=4",
            "-Zcodegen-backend=" + str(BACKEND.resolve()), "-o", "app",
        ], env=env, cwd=self.folder, capture_output=True, text=True, timeout=60)
        if unsupported:
            self.assertNotEqual(process.returncode, 0)
            self.assertIn("Rustle: unsupported", process.stderr)
            self.assertFalse(self.output.exists())
            return
        self.assertEqual(process.returncode, 0, "rustc failed" if env.get("CI") else process.stderr)
        self.assertIn('"direct_mir":true', process.stderr)
        if release:
            self.assertIn('"o3":', process.stderr)
        self.assertEqual(subprocess.run([self.output], timeout=5).returncode, 42)
        return json.loads(self.dump.read_text())

    def test_alloc_without_heap(self):
        self.compile(ALLOC + """
            pub fn entry() -> u8 {
                let x = 42u8;
                let c = alloc::borrow::Cow::Borrowed(&x);
                c.into_owned()
            }
        """)

    def test_std_without_startup(self):
        self.compile("pub fn entry() -> u8 { std::option::Option::<u8>::None.unwrap_or(42) }")

    def test_owned_byte(self):
        source = """
            #[inline(never)] fn read(x: u8) -> u8 { *std::boxed::Box::new(x) }
            pub fn entry() -> u8 { read(42) }
        """
        for release in (False, True):
            graph = self.compile(source, release=release)
            self.assertIn('["box",', json.dumps(graph))
            if shutil.which("objdump"):
                asm = subprocess.check_output(["objdump", "-d", self.output], text=True)
                self.assertRegex(asm, r"call\s+\w+ <_map_pages>")
                self.assertRegex(asm, r"call\s+\w+ <_unmap_pages>")

    def test_patch_box_constant(self):
        graph = self.compile("pub fn entry() -> u8 { *Box::new(42) }")
        cache = Cache(lambda name, body: body, DirectIncremental(ADAPTER))
        self.addCleanup(cache.targets.clear)
        target = self.folder / "resident"
        for value in (42, 43):
            graph["functions"]["entry"]["blocks"][0][0] = ["const", 0, value]
            stats = cache.build("dev", serialized(graph), target)
            if value == 43:
                self.assertEqual(stats["link"], "incremental")
            self.assertEqual(subprocess.run([target], timeout=5).returncode, value)

    def test_reject_allocator_and_escapes(self):
        for source in (
            ALLOC + "pub fn entry() -> u8 { *alloc::boxed::Box::new(42) }",
            "pub fn entry() -> u8 { Box::into_raw(Box::new(42u8)).addr() as u8 }",
            "pub fn entry() -> u8 { let mut b = Box::new(42u8); *b = 1; *b }",
            'pub fn entry() -> u8 { println!("not supported"); 42 }',
        ):
            with self.subTest(source=source):
                self.compile(source, unsupported=True)

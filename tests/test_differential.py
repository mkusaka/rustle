"""Compare actual rustc MIR + Rattle against stock rustc on every u8 input."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "bin" / "rustle-driver"
PLUGIN = ROOT / "crates" / "backend" / "target" / "debug" / "librustc_codegen_rustle.so"
RUSTC = ["rustc", "+nightly-2026-11-13"]
SAMPLE = """
pub fn choose(x: u8) -> u8 {
    if x > 9 { x ^ 3 } else { x }
}
"""
PREFIX = """
#![no_std]
#![no_main]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }
"""


@unittest.skipUnless(PLUGIN.is_file() and shutil.which("rustc"), "build Rustle plugin first")
class Differential(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.src = self.dir / "input.rs"
        self.ir = self.dir / "input.json"
        self.out = self.dir / "program"
        self.env = dict(os.environ, RUSTLE_DRIVER=str(DRIVER), RUSTLE_BUILTIN_DRIVER="1", RUSTLE_MODE="oneshot",
                        RUSTLE_MIR_OUT=str(self.ir))

    def emit(self, source, *, library=False, succeeds=True):
        self.src.write_text(source)
        command = RUSTC + ["-Cpanic=abort", "-Zalways-encode-mir",
                           f"-Zcodegen-backend={PLUGIN}", str(self.src), "-o", str(self.out)]
        if library:
            command.append("--crate-type=rlib")
        proc = subprocess.run(command, cwd=self.dir, env=self.env, capture_output=True, timeout=90)
        if not succeeds:
            self.assertNotEqual(proc.returncode, 0)
            return proc.stderr.decode()
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        return json.loads(self.ir.read_text())["functions"]

    def test_mir_graph(self):
        functions = self.emit("#![no_std]\n" + SAMPLE + "pub fn entry() -> u8 { choose(41) }",
                              library=True)
        self.assertEqual(len(functions), 2)
        operations = {ins[0] for f in functions.values() for bb in f["blocks"] for ins in bb}
        self.assertTrue({"call", "gt", "xor", "branch", "return"} <= operations)

    @unittest.skipUnless(shutil.which(os.getenv("RUSTLE_RATTLE", "rattle")), "Rattle required")
    def test_two_instances(self):
        graph = self.emit(PREFIX + """
#[inline(never)]
fn identity<T>(x: T) -> T { x }
pub fn entry() -> u8 {
    if identity(true) { identity(42) } else { 0 }
}
""")
        self.assertEqual(len(graph), 3)
        self.assertEqual({f["locals"][0] for k, f in graph.items() if k != "entry"}, {"bool", "u8"})
        self.assertEqual(subprocess.run([self.out], timeout=5).returncode, 42)

    @unittest.skipUnless(shutil.which(os.getenv("RUSTLE_RATTLE", "rattle")), "Rattle required")
    def test_native_delta_no_driver_process(self):
        self.env.update(RUSTLE_MODE="daemon", RUSTLE_TRACE="1", RUSTLE_ENGINE="rattle",
                        RUSTLE_SOCKET=str(self.dir / "ipc" / "d"))
        self.env.pop("RUSTLE_MIR_OUT")
        subprocess.run([DRIVER, "daemon", "start"], env=self.env, check=True,
                       stdout=subprocess.DEVNULL, timeout=15)
        self.addCleanup(subprocess.run, [DRIVER, "daemon", "stop"], env=self.env,
                        check=True, stdout=subprocess.DEVNULL, timeout=15)
        # Make an accidental per-edit launch of the Python driver fail.
        block = self.dir / "python3"
        block.write_text("#!/bin/sh\nexit 88\n")
        block.chmod(0o700)
        env = dict(self.env, PATH=str(self.dir) + os.pathsep + self.env["PATH"])
        for mask, sent in ((3, 2), (2, 1)):
            source = PREFIX + SAMPLE.replace("x ^ 3", f"x ^ {mask}")
            self.src.write_text(source + "pub fn entry() -> u8 { choose(41) }")
            proc = subprocess.run(RUSTC + ["-Cpanic=abort", f"-Zcodegen-backend={PLUGIN}",
                                           self.src, "-o", self.out], env=env, cwd=self.dir,
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = next(json.loads(line[8:]) for line in proc.stderr.splitlines()
                          if line.startswith("rustle: {"))
            self.assertEqual(report["sent"], sent)
            for key in ("mir_ns", "manifest_ns", "connect_ns", "roundtrip_ns", "transport_ns"):
                self.assertIn(key, report)
            self.assertEqual(subprocess.run([self.out], timeout=5).returncode, 41 ^ mask)

    def test_same_named_custom_driver(self):
        driver = self.dir / "rustle-driver"
        driver.write_text("#!/bin/sh\ncp \"$1\" \"$2\"\n")
        driver.chmod(0o700)
        self.env.pop("RUSTLE_BUILTIN_DRIVER")
        self.env.update(RUSTLE_DRIVER=str(driver), RUSTLE_ENGINE="rattle")
        self.emit(PREFIX + SAMPLE + "pub fn entry() -> u8 { choose(41) }")
        self.assertEqual(self.out.read_bytes(), self.ir.read_bytes())
        self.assertFalse(list(self.dir.glob("*.rustle.json")))

    def test_no_partial_output(self):
        self.out.write_bytes(b"previous")
        for source, message in [
            ("pub fn entry() -> u8 { unsupported(42) } fn unsupported(x: u8) -> u8 { x * 2 }",
             "unsupported"),
            ("pub fn entry() -> u8 { unsafe { unknown() } } extern \"C\" { fn unknown() -> u8; }",
             "requires MIR"),
            ("pub fn entry<T>() -> u8 { 1 }", "non-generic entry"),
        ]:
            with self.subTest(source=source):
                diagnostic = self.emit(PREFIX + source, succeeds=False)
                self.assertIn(message, diagnostic)
                self.assertNotIn("internal compiler error", diagnostic)
                self.assertEqual(self.out.read_bytes(), b"previous")
                self.assertFalse(self.ir.exists())

    @unittest.skipUnless(shutil.which(os.getenv("RUSTLE_RATTLE", "rattle")), "Rattle required")
    def test_all_bytes(self):
        oracle = self.dir / "oracle"
        self.src.write_text(SAMPLE + """
fn main() {
    for x in 0..=u8::MAX { println!("{}", choose(x)); }
}
""")
        subprocess.run(RUSTC + [self.src, "-o", oracle], check=True, cwd=self.dir)
        expected = list(map(int, subprocess.check_output([oracle]).splitlines()))
        self.assertEqual(len(expected), 256)
        # Batch all checks into one executable. Return the first failing
        # group number, never aggregate via a checksum that could cancel errors.
        tests, calls = [], []
        for start in range(0, 256, 16):
            checks = [f"if choose({i}) != {expected[i]} {{ return false; }}"
                      for i in range(start, start + 16)]
            tests.append(f"fn group{start}() -> bool {{ {' '.join(checks)} true }}")
            calls.append(f"if !group{start}() {{ return {1 + start // 16}; }}")
        src = PREFIX + SAMPLE + "\n".join(tests)
        src += f"pub fn entry() -> u8 {{ {' '.join(calls)} choose(41) }}"
        functions = self.emit(src)
        self.assertEqual(len(functions), 18)
        self.assertEqual(subprocess.run([self.out], timeout=5).returncode, 42)


if __name__ == "__main__":
    unittest.main()

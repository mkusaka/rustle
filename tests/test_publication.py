"""Bound incremental work on real Cargo edits without wall-clock thresholds."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "crates/cli/target/release/cargo-rustle"
PLUGIN = ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so"


def program(seed, replacement=42):
    """Generate 99 reachable, independently editable leaves plus the entry."""
    lines = ["#![no_std]", "#![no_main]", "#[panic_handler]",
             "fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }"]
    calls = []
    expected = seed
    for i in range(99):
        value = replacement if i == 42 else i
        lines.append(f"#[inline(never)] fn leaf{i}() -> u8 {{ {value} }}")
        calls.append(f"x = x ^ leaf{i}();")
        expected ^= value
    lines.append(f"pub fn entry() -> u8 {{ let mut x: u8 = {seed};")
    return "\n".join(lines + calls + ["x }"]), expected


def machine_code(exe):
    """Read addresses and code independently of daemon counters."""
    headers = subprocess.check_output(["objdump", "-h", exe], text=True, timeout=10)
    text = next(row.split() for row in headers.splitlines() if row.split()[1:2] == [".text"])
    delta = int(text[5], 16) - int(text[3], 16)
    names = subprocess.check_output(["gcc-nm", "-S", exe], text=True, timeout=10)
    code = {}
    with exe.open("rb") as binary:
        for row in names.splitlines():
            if " app::rs_" in row:
                addr, size, _, name = row.split()
                binary.seek(int(addr, 16) + delta)
                code[name] = addr, binary.read(int(size, 16))
    return code


@unittest.skipUnless(CLI.is_file() and PLUGIN.is_file() and os.getenv("RUSTLE_RATTLE"),
                     "build the native CLI and plugin, and set RUSTLE_RATTLE")
class Publication(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "src").mkdir()
        self.src = self.root / "src/main.rs"
        (self.root / "Cargo.toml").write_text(
            '[package]\nname="publication"\nversion="0.0.0"\nedition="2021"\n')
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("RUSTLE_")}
        for key in ("CARGO_TARGET_DIR", "CARGO_BUILD_TARGET_DIR", "RUSTC", "RUSTFLAGS",
                    "CARGO_ENCODED_RUSTFLAGS", "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER"):
            self.env.pop(key, None)
        self.env.update(PATH=str(CLI.parent) + os.pathsep + self.env["PATH"],
                        RUSTLE_BACKEND=str(PLUGIN), RUSTLE_RATTLE=os.environ["RUSTLE_RATTLE"],
                        RUSTLE_MODE="daemon", RUSTLE_TRACE="1",
                        RUSTLE_SOCKET=str(self.root / "ipc" / "d"))
        self.addCleanup(subprocess.run, [ROOT / "bin/rustle-driver", "daemon", "stop"],
                        env=self.env, capture_output=True, timeout=10)

    def build(self, text, expected):
        self.src.write_text(text)
        proc = subprocess.run(["cargo", "+nightly-2026-11-13", "rustle", "run", "--offline", "--quiet"],
                              cwd=self.root, env=self.env, text=True, capture_output=True, timeout=60)
        self.assertEqual(proc.returncode, expected,
                         "unexpected Cargo exit" if os.getenv("CI") else proc.stderr)
        return [json.loads(line[8:]) for line in proc.stderr.splitlines()
                if line.startswith("rustle: {")]

    def test_hundred_function_edits_and_recovery(self):
        (cold,) = self.build(*program(10))
        self.assertEqual((cold["generation"], cold["sent"]), (1, 100))
        self.assertIn("manifest_ns", cold)  # native rustc transport
        (exe,) = (self.root / "target").glob("rustle/*/*/debug/publication")
        original = machine_code(exe)
        self.assertEqual(len(original), 100)
        old = self.root / "old"
        os.link(exe, old)

        (changed,) = self.build(*program(11))
        edited = machine_code(exe)
        self.assertEqual(original.keys(), edited.keys())
        self.assertEqual({k for k in original if original[k] != edited[k]}, {"app::rs_entry"})
        self.assertEqual(self.build("fn broken( {", 101), [])

        (repaired,) = self.build(*program(11, 44))
        final = machine_code(exe)
        self.assertEqual(edited.keys(), final.keys())
        # A leaf may also be inlined in entry by Rattle.
        different = {k for k in edited if edited[k] != final[k]}
        self.assertEqual(len(different - {"app::rs_entry"}), 1)
        self.assertEqual(machine_code(old), original)
        self.assertEqual(subprocess.run([old], timeout=5).returncode, program(10)[1])

        size = exe.stat().st_size
        for generation, trace in enumerate((changed, repaired), 2):
            self.assertEqual(trace["generation"], generation)
            self.assertEqual((trace["sent"], trace["reused"], trace["compiled"]), (1, 99, 1))
            self.assertEqual((trace["link"], trace["publish"]), ("incremental", "patch"))
            self.assertGreater(trace["patch_bytes"], 0)
            self.assertLess(trace["body_bytes"], cold["body_bytes"])
            self.assertGreater(trace["snapshot_bytes"], 0)
            self.assertLess(trace["snapshot_bytes"], size // 4)
            self.assertLess(trace["copied_bytes"], 3 * size // 4)
            self.assertEqual(trace["copied_bytes"] + trace["cloned_bytes"] + trace["sparse_bytes"],
                             size)

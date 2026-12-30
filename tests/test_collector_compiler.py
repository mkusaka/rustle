"""Check target selection before linking a native instrumentation collector."""
import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

choose = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/native_flags.py"))["collector_compiler"]
ARM = "aarch64-unknown-linux-gnu"
RV = "riscv64gc-unknown-linux-gnu"
X86 = "x86_64-unknown-linux-gnu"


class CollectorCompiler(unittest.TestCase):
    @patch("os.uname")
    def test_targets(self, uname):
        for host in ("x86_64", "aarch64"):
            uname.return_value.machine = host
            with patch.dict(os.environ, CARGO_BUILD_TARGET=""):
                self.assertEqual(choose(["cargo", "+rustle", "run", "--", "--target", RV]), "gcc")
                self.assertEqual(choose(["cargo", "test", "--target-dir", RV]), "gcc")
            with patch.dict(os.environ, CARGO_BUILD_TARGET=RV):
                self.assertEqual(choose(["cargo", "run"]), "riscv64-linux-gnu-gcc")
                self.assertEqual(choose(["cargo", "run", "--target=host-tuple"]), "gcc")
                for triple, arch in ((X86, "x86_64"), (ARM, "aarch64"), (RV, "riscv64"),
                                     ("aarch64-unknown-linux-musl", "aarch64"),
                                     ("riscv64gc-unknown-linux-musl", "riscv64")):
                    gcc = "gcc" if arch == host else f"{arch}-linux-gnu-gcc"
                    self.assertEqual(choose(["cargo", "test", "--target", triple]), gcc)
                    self.assertEqual(choose(["cargo", "run", "--target=" + triple, "--", "--target", RV]), gcc)
            with self.assertRaisesRegex(SystemExit, "separately"):
                choose(["cargo", "build", "--target", ARM, "--target=" + RV])


if __name__ == "__main__":
    unittest.main()

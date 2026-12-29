"""Test control isolation without trusting the caller's Rust environment."""
import os
from pathlib import Path
import runpy
import subprocess
import unittest
from unittest.mock import patch

tools = Path(__file__).resolve().parents[1] / "tools"
verify = runpy.run_path(str(tools / "verify-cranelift.py"))


class Comparison(unittest.TestCase):
    @patch("subprocess.run")
    def test_controls_use_independent_targets_and_explicit_llvm(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "result")
        poison = {k: "unexpected" for k in ("RUSTC", "RUSTC_WRAPPER", "RUSTDOC", "RUSTFLAGS",
                  "CARGO_ENCODED_RUSTFLAGS", "CARGO_ENCODED_RUSTDOCFLAGS", "RUSTLE_ENGINE",
                  "CARGO_BUILD_RUSTC", "CARGO_TARGET_DIR")}
        with patch.dict(os.environ, poison):
            for stock in (None, Path("stock")):
                output = verify["llvm_control"](Path("project"), ["run", "--release"],
                                                stock=stock, data="example", rustflags="-Copt-level=1")
                self.assertEqual(output, "result")
                args, kwargs = run.call_args
                self.assertEqual(args[0][-4:], ["run", "--release", "--offline", "--locked"])
                self.assertEqual(kwargs["input"], "example")
                env = kwargs["env"]
                self.assertFalse(any(env.get(k) == "unexpected" for k in poison))
                self.assertEqual(env["RUSTFLAGS"], "-Copt-level=1 -Zcodegen-backend=llvm")
                self.assertEqual(env["RUSTDOCFLAGS"], "-Zcodegen-backend=llvm")
                self.assertFalse(Path(env["CARGO_TARGET_DIR"]).exists())

    @patch("subprocess.run")
    def test_failing_reference_cannot_match(self, run):
        run.return_value = subprocess.CompletedProcess([], 1, "test example ... ok\n")
        with self.assertRaisesRegex(RuntimeError, "LLVM control failed"):
            verify["compare_tests"](Path("project"), run.return_value.stdout, False, ["test"])

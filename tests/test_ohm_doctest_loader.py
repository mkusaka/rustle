"""Doctest tracing must cover the compiler and the specific generated process."""
from pathlib import Path
import runpy
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parents[1] / "tools"
audit = runpy.run_path(str(TOOLS / "verify-cranelift.py"))["audit_loader"]


class DoctestLoader(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.logs = Path(tmp.name)
        self.docs = self.logs / "doctest"
        self.docs.mkdir()
        for pid, name in enumerate(("rustdoc", "rustc", "rust_out"), 10):
            (self.docs / f"loader.{pid}").write_text(f"{pid}: initialize program: /bin/{name}\n")
        (self.docs / "loader.13").write_text(
            "13: calling init: /lib/librustc_driver.so\n"
            "13: calling init: /lib/librustc_codegen_cranelift.so\n")

    def test_program_and_pid_must_match(self):
        self.assertFalse(audit(self.docs, strict=True, doctest_pid=12))
        with self.assertRaisesRegex(RuntimeError, "generated doctest"):
            audit(self.docs, strict=True, doctest_pid=11)
        (self.docs / "loader.12").write_text("12: calling init: /bin/rust_out\n")
        with self.assertRaisesRegex(RuntimeError, "generated doctest"):
            audit(self.docs, strict=True, doctest_pid=12)

    def test_earlier_compiler_probe_cannot_fill_gap(self):
        (self.docs / "loader.11").rename(self.logs / "loader.11")
        with self.assertRaisesRegex(RuntimeError, "doctest compiler"):
            audit(self.docs, strict=True, doctest_pid=12)

    def test_doctest_still_rejects_llvm(self):
        (self.docs / "loader.14").write_text("14: calling init: /lib/libLLVM.so\n")
        with self.assertRaisesRegex(RuntimeError, "used LLVM"):
            audit(self.docs, strict=True, doctest_pid=12)


if __name__ == "__main__":
    unittest.main()

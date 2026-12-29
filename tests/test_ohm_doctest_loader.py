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
        self.tools = tuple(self.logs / name for name in
                           ("rustc", "librustc_driver.so", "librustc_codegen_cranelift.so"))
        for path in self.tools:
            path.touch()
        self.compiler = self.docs / "loader.11"
        self.compiler.write_text(f"11: calling init: {self.tools[1]}\n"
                                 f"11: initialize program: {self.tools[0]}\n"
                                 f"11: calling init: {self.tools[2]}\n")
        (self.docs / "loader.10").write_text("10: initialize program: /bin/rustdoc\n"
                                             f"10: calling init: {self.tools[1]}\n"
                                             f"10: calling init: {self.tools[2]}\n")
        (self.docs / "loader.12").write_text("12: initialize program: /bin/rust_out\n")

    def check(self, pid=12):
        return audit(self.docs, strict=True, doctest_pid=pid, doctest_tools=self.tools)

    def test_staged_tools_must_belong_to_the_compiler_process(self):
        original = self.compiler.read_text()
        for tool in self.tools:
            with self.subTest(tool=tool.name):
                wrong = self.logs / "other" / tool.name
                self.compiler.write_text(original.replace(str(tool), str(wrong)))
                with self.assertRaisesRegex(RuntimeError, "unexpected doctest compiler"):
                    self.check()
        self.compiler.write_text(f"11: initialize program: {self.tools[0]}\n")
        with self.assertRaisesRegex(RuntimeError, "compiler libraries"):
            self.check()
        self.compiler.write_text(original.replace("11: calling init:", "10: calling init:"))
        with self.assertRaisesRegex(RuntimeError, "trace PID"):
            self.check()

    def test_program_and_pid_must_match(self):
        self.assertFalse(self.check())
        with self.assertRaisesRegex(RuntimeError, "generated doctest"):
            self.check(11)
        (self.docs / "loader.12").write_text("12: calling init: /bin/rust_out\n")
        with self.assertRaisesRegex(RuntimeError, "generated doctest"):
            self.check()

    def test_earlier_compiler_probe_cannot_fill_gap(self):
        (self.docs / "loader.11").rename(self.logs / "loader.11")
        with self.assertRaisesRegex(RuntimeError, "doctest compiler"):
            self.check()

    def test_doctest_still_rejects_llvm(self):
        (self.docs / "loader.14").write_text("14: calling init: /lib/libLLVM.so\n")
        with self.assertRaisesRegex(RuntimeError, "used LLVM"):
            self.check()


if __name__ == "__main__":
    unittest.main()

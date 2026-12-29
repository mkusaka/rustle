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

    def test_cli_stage_must_observe_its_own_compiler_and_runtime(self):
        stages = {"consumer": {"rustc": ("librustc_driver", "librustc_codegen_cranelift",
                                         "librustc_codegen_rustle")},
                  "imports": {"python3": ()}}
        probe = self.compiler.read_text() + "11: calling init: librustc_codegen_rustle.so\n"
        (self.logs / "loader.probe.11").write_text(probe)
        build = self.logs / "loader.consumer.21"
        build.write_text(self.compiler.read_text())
        (self.logs / "loader.consumer.22").write_text("22: calling init: librustc_codegen_rustle.so\n")
        with self.assertRaisesRegex(RuntimeError, "missing consumer"):
            audit(self.logs, strict=True, stages=stages)
        # A forked child can write to its parent's trace file without
        # having observed the corresponding compiler launch.
        build.write_text(self.compiler.read_text() + "22: calling init: librustc_codegen_rustle.so\n")
        with self.assertRaisesRegex(RuntimeError, "missing consumer"):
            audit(self.logs, strict=True, stages=stages)
        build.write_text(probe)
        with self.assertRaisesRegex(RuntimeError, "missing imports"):
            audit(self.logs, strict=True, stages=stages)
        child = self.logs / "loader.imports.23"
        child.write_text("23: initialize program: python3\n")
        self.assertFalse(audit(self.logs, strict=True, stages=stages))
        with child.open("a") as stream:
            stream.write("23: calling init: /lib/LLVMgold.so\n")
        with self.assertRaisesRegex(RuntimeError, "used LLVM"):
            audit(self.logs, strict=True, stages=stages)

    def test_staged_programs_reject_rustup_proxies(self):
        proxy = self.logs / "cargo"
        proxy.symlink_to("rustup")
        for name in (proxy, "rustup"):
            (self.docs / "loader.13").write_text(f"13: initialize program: {name}\n")
            with self.assertRaisesRegex(RuntimeError, "unexpected rustup"):
                self.check()

    def test_doctest_still_rejects_llvm(self):
        (self.docs / "loader.14").write_text("14: calling init: /lib/libLLVM.so\n")
        with self.assertRaisesRegex(RuntimeError, "used LLVM"):
            self.check()


if __name__ == "__main__":
    unittest.main()

"""Keep captured output out of CI diagnostics."""
import json
from pathlib import Path
import runpy
import subprocess
import unittest

audit = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/verify-cranelift.py"))


class Summary(unittest.TestCase):
    def test_failure(self):
        result = subprocess.CompletedProcess(
            [], 101,
            "running 3 tests\ntest vec::push ... FAILED\ntest secret ... FAILED\n"
            "test path/to/file ... FAILED\npanic payload",
            "private message: overflowed its stack\nSIGABRT")
        reference = [("vec::push", "ok"), ("path/to/file", "ok")]
        self.assertEqual(json.loads(audit["failure_summary"](result, reference)), {
            "exit": 101, "failed": 3, "tests": ["vec::push"],
            "stages": ["tests", "abort", "stack_overflow"],
        })

    def test_compiler(self):
        result = subprocess.CompletedProcess([], 1, "", "could not compile private crate")
        self.assertEqual(json.loads(audit["failure_summary"](result)), {
            "exit": 1, "failed": 0, "tests": [], "stages": ["compiler"],
        })


class Loader(unittest.TestCase):
    def audit(self, line, strict=True):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "loader.10").write_text(
                "calling init: stage/librustc_driver.so\n"
                "calling init: stage/librustc_codegen_cranelift.so\n"
                "calling init: stage/librustc_codegen_rustle.so\n")
            (root / "loader.11").write_text("11: " + line + "\n")
            return audit["audit_loader"](root, strict)

    def test_rebuilding(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / "loader.10"
            report = ("calling init: stage/librustc_driver.so\n"
                      "calling init: stage/librustc_codegen_cranelift.so\n"
                      "initialize program: bin/rustc\ninitialize program: bin/cargo\n")
            log.write_text(report)
            with self.assertRaisesRegex(RuntimeError, "missing staged program"):
                audit["audit_loader"](root, True, rebuilding=True)
            report += "initialize program: bin/rustdoc\n"
            log.write_text(report)
            self.assertFalse(audit["audit_loader"](root, True, rebuilding=True))
            with self.assertRaisesRegex(RuntimeError, "incomplete dynamic loader"):
                audit["audit_loader"](root, True)
            log.write_text(report + "initialize program: bin/clang\n")
            with self.assertRaisesRegex(RuntimeError, "used LLVM"):
                audit["audit_loader"](root, True, rebuilding=True)

    def test_gnu_and_unresolved_search(self):
        for line in ("initialize program: bin/ld.bfd", "trying file=stage/libLLVM.so",
                     "calling init: libLLVM-cache/libstd.so"):
            self.assertFalse(self.audit(line))

    def test_registered_routes_require_independent_evidence(self):
        import sys
        import tempfile
        runner = Path(__file__).resolve().parents[1] / "tools/audit-registered.py"
        report = ("calling init: lib/librustc_driver.so\n"
                  "calling init: lib/librustc_codegen_cranelift.so\n"
                  "calling init: lib/librustc_codegen_rustle.so\n")
        with tempfile.TemporaryDirectory() as tmp:
            explicit, auto = Path(tmp, "explicit"), Path(tmp, "auto")
            explicit.mkdir()
            auto.mkdir()
            (explicit / "loader.10").write_text(report)
            for observation, ok in ((report, True), ("", False),
                                    (report + "initialize program: bin/llvm-ar\n", False)):
                (auto / "loader.11").write_text(observation)
                proc = subprocess.run([sys.executable, runner, explicit, auto],
                                      capture_output=True, timeout=30)
                self.assertEqual(proc.returncode == 0, ok)

    def test_child_processes(self):
        for line in ("initialize program: private/bin/rust-lld", "initialize program: bin/ld.lld",
                     "initialize program: bin/clang++-19", "initialize program: bin/llvm-ar",
                     "initialize program: bin/x86_64-linux-gnu-clang++-19",
                     "initialize program: bin/llc-18", "initialize program: bin/wasm-ld",
                     "initialize program: bin/rust-objcopy", "initialize program: bin/lld-link",
                     "calling init: private/libLLVM-20.so", "calling init: lib/librustc_codegen_llvm.so",
                     "calling init: lib/liblldELF.so", "calling init: lib/LLVMgold.so",
                     "calling init: lib/LLVMgold-18.so"):
            with self.subTest(line=line):
                self.assertTrue(self.audit(line, strict=False))
                with self.assertRaisesRegex(RuntimeError, "^compiler subprocess used LLVM, Clang or LLD") as err:
                    self.audit(line)
                self.assertNotIn("/", str(err.exception))

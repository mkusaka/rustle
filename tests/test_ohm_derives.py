"""Check loader observations for the installed Ohm derive suites."""
from pathlib import Path
import runpy
import tempfile
import unittest


VERIFY = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/verify-cranelift.py"))


class DeriveAudit(unittest.TestCase):
    def check(self, *, compiler=7, script="serde_json", derive="serde_derive", llvm=False, modern=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            suffix = "/aa98/out/build_script_build" if modern else "-aa98/build-script-build"
            trace = f"""7: initialize program: rustc
7: calling init: librustc_driver.so
7: calling init: librustc_codegen_cranelift.so
7: calling init: librustc_codegen_rustle.so
{compiler}: calling init: lib{derive}-abc123.so
8: initialize program: build/{script}{suffix}
"""
            if llvm:
                trace += "8: calling init: libLLVM.so\n"
            (root / "loader.7").write_text(trace)
            return VERIFY["audit_loader"](
                root, strict=True, build_script="serde_json",
                stages={"loader": {"rustc": ("librustc_driver", "libserde_derive-")}})

    def test_script_and_derive(self):
        self.assertFalse(self.check())
        self.assertFalse(self.check(modern=True))
        with self.assertRaises(RuntimeError):
            self.check(script="serde_json_helpers", modern=True)

    def test_missing_evidence(self):
        for change in (dict(compiler=8), dict(script="serde"), dict(derive="thiserror_impl"), dict(llvm=True)):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                self.check(**change)


if __name__ == "__main__":
    unittest.main()

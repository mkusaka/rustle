"""Check the Ohm relink patch with OHM_SOURCE and a staged OHM_RUSTC."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


STAGE = Path(__file__).resolve().parents[1] / "tools/ohm-relink.py"


class OhmRelink(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("OHM_SOURCE"), "set OHM_SOURCE to the pinned source tree")
    def test_relink_guard(self):
        compiler = Path(os.environ["OHM_SOURCE"]) / "compiler"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            driver = root / "rustc_driver_impl/src/lib.rs"
            ssa = root / "rustc_codegen_ssa/src/base.rs"
            for path in (driver, ssa):
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(compiler / path.relative_to(root), path)
            cmd = [sys.executable, STAGE, root]
            original = driver.read_bytes()
            base = ssa.read_bytes()
            ssa.write_bytes(base + b"// drift")
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            self.assertEqual(driver.read_bytes(), original)
            ssa.write_bytes(base)
            subprocess.run(cmd, check=True)
            text = driver.read_text()
            self.assertIn('codegen_backend.name() == "cranelift"', text)
            self.assertIn('if t == env!("CFG_COMPILER_HOST_TRIPLE")', text)
            self.assertIn("tcx.native_libraries(LOCAL_CRATE).is_empty()", text)
            self.assertIn("inputs = tcx.ohm_relink_inputs(())", text)

    @unittest.skipUnless(os.environ.get("OHM_RUSTC"), "set OHM_RUSTC to the staged Ohm rustc")
    def test_relink_markers(self):
        rustc = Path(os.environ["OHM_RUSTC"]).resolve(strict=True)
        env = dict(os.environ, RUSTC_BOOTSTRAP="1")
        version = subprocess.check_output([rustc, "-vV"], text=True, env=env, timeout=60)
        self.assertIn("Cranelift version: 0.135.0", version)
        simple = "pub fn identity(x: u64) -> u64 { x }"
        for name, body, args, rebuild in (
            ("plain", simple, [], False),
            ("native_cpu", simple, ["-Ctarget-cpu=native"], True),
            ("explicit", simple, ["-Zcodegen-backend=cranelift"], True),
            ("native_lib", '#[link(name="c")] unsafe extern "C" { fn abs(x: i32) -> i32; }\n'
             'pub fn call(x: i32) -> i32 { unsafe { abs(x) } }', [], True),
            ("global", 'core::arch::global_asm!("nop");\n' + simple, [], True),
            ("inline", 'pub fn call() { unsafe { core::arch::asm!("nop"); } }', [], True),
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "probe.rs").write_text("#![no_std]\n" + body + "\n")
                subprocess.run([rustc, "--edition=2024", "--crate-type=rlib", "-Cpanic=abort",
                                "-Zohm-check-relink-inputs", "--emit=dep-info=probe.d,link",
                                *args, "probe.rs"], cwd=root, env=env, check=True, timeout=120)
                self.assertTrue((root / "libprobe.rlib").is_file())
                deps = (root / "probe.d").read_text()
                self.assertIn("probe.rs", deps)
                self.assertEqual("ohm-untracked-relink-inputs" in deps, rebuild)
                self.assertNotIn("ohm-recheck-dependent-links", deps)


if __name__ == "__main__":
    unittest.main()

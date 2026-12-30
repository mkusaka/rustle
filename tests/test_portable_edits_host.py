"""Check the native portable smoke environment before running build probes."""
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


class PortableEditsHost(unittest.TestCase):
    def test_host_specific_portable_edit_checks(self):
        script = Path(__file__).resolve().parents[1] / "tools/check-portable-edits.py"
        with tempfile.TemporaryDirectory() as tmp:
            host = Path(tmp) / "host"
            product = Path(tmp) / "product"
            product.mkdir()
            (product / "cargo-rustle").touch(mode=0o755)
            for arch in ("aarch64", "x86_64"):
                with self.subTest(arch=arch), patch.object(
                    os, "uname", return_value=os.uname_result(("Linux", "", "", "", arch))
                ):
                    probe = runpy.run_path(str(script))
                    env = probe["environment"](host, product, False)
                    self.assertIn(f"/rustlib/{arch}-unknown-linux-gnu/lib", env["LD_LIBRARY_PATH"])
                    self.assertEqual("RUSTLE_MIR_ADAPTER" in env, arch == "x86_64")
                    self.assertEqual(env.get("RUSTLE_CLIF_ONLY") == "1", arch == "aarch64")
                    self.assertEqual(env["RUSTLE_SYSROOT"], str(product / "sysroot"))
                    watch = runpy.run_path(str(script.with_name("test-portable-watch.py")))
                    resident = watch["watch_environment"](host, product, Path(tmp))
                    self.assertEqual(resident["RUSTLE_RESIDENT"], "1")
                    self.assertEqual(resident["RUSTLE_MODE"], "oneshot" if arch == "aarch64" else "daemon")
                    self.assertEqual("RUSTLE_LINK_TRACE" in resident, arch == "x86_64")
                    self.assertEqual("RUSTLE_SOCKET" in resident, arch == "x86_64")

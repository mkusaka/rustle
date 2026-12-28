"""A failed optimizing worker must not replace the last runnable image."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_direct import ADAPTER
from test_libraries import BACKEND, ROOT


@unittest.skipUnless(ADAPTER and BACKEND.is_file(), "build the nightly backend and direct adapter")
class AdapterFailure(unittest.TestCase):
    def test_failed_o3_preserves_image(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "app"
            env = {k: v for k, v in os.environ.items() if not k.startswith("RUSTLE_")}
            env.update(RUSTLE_ENGINE="o3", RUSTLE_MIR_ADAPTER=str(Path(ADAPTER).resolve()))
            cmd = ["rustc", "+nightly-2026-11-13", ROOT / "examples/ohm/src/main.rs",
                   "--edition=2024", "-Cpanic=abort", "-Zcodegen-backend=" + str(BACKEND.resolve()),
                   "-o", target]
            built = subprocess.run(cmd, env=env, cwd=root, capture_output=True, timeout=60)
            self.assertEqual(built.returncode, 0)
            original = target.read_bytes()
            inode = target.stat().st_ino
            self.assertEqual(subprocess.run([target], timeout=5).returncode, 42)

            worker = root / "worker"
            worker.write_text("""#!/bin/sh
set -eu
test "$1" = "--o3"
cat > /dev/null
cat candidate
cat report >&2
exit "$WORKER_STATUS"
""")
            worker.chmod(0o700)
            env["RUSTLE_MIR_ADAPTER"] = str(worker)
            report = "rustle-o3 1 1 1 0 0\n"
            for image, stats, status, error in (
                (original, "", "0", "missing or malformed Rattle O3 report"),
                (original[:-1], report, "0", "invalid or truncated Rattle ELF"),
                (original, report, "1", "direct MIR compilation failed"),
            ):
                with self.subTest(error=error):
                    (root / "candidate").write_bytes(image)
                    (root / "report").write_text(stats)
                    env["WORKER_STATUS"] = status
                    failed = subprocess.run(cmd, env=env, cwd=root, capture_output=True, timeout=60)
                    self.assertNotEqual(failed.returncode, 0)
                    self.assertTrue(error.encode() in failed.stderr, error)
                    self.assertEqual(target.stat().st_ino, inode)
                    self.assertEqual(target.read_bytes(), original)
                    self.assertEqual(subprocess.run([target], timeout=5).returncode, 42)

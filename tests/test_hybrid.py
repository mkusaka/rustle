"""Run the extended package with Ohm Cargo and the nightly Rustle plugin."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
NIGHTLY = "nightly-2026-11-13"


class Hybrid(unittest.TestCase):
    def test_extended_package(self):
        if not shutil.which("rustup") or not os.getenv("RUSTLE_MIR_ADAPTER"):
            self.skipTest("requires rustup and a direct adapter")
        for toolchain, tool in (("ohm", "cargo"), (NIGHTLY, "rustc")):
            if subprocess.run(["rustup", "which", "--toolchain", toolchain, tool],
                              capture_output=True, timeout=10).returncode:
                self.skipTest(f"missing {toolchain} {tool}")

        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_"))
               and k not in ("CARGO_TARGET_DIR", "CARGO_ENCODED_RUSTFLAGS", "RUSTFLAGS")}
        if "RUSTLE_BACKEND" in os.environ:
            env["RUSTLE_BACKEND"] = os.environ["RUSTLE_BACKEND"]
        env.update(PATH=str(ROOT / "bin") + os.pathsep + os.environ["PATH"],
                   RUSTLE_MIR_ADAPTER=os.environ["RUSTLE_MIR_ADAPTER"],
                   RUSTLE_TOOLCHAIN=NIGHTLY, RUSTLE_EXTENDED="1", RUSTLE_SHARE_GENERICS="1",
                   RUSTLE_TRACE="1", RUSTLE_ENGINE="direct", RUSTLE_MODE="oneshot")
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "p5"
            shutil.copytree(ROOT / "examples/p5", project, ignore=shutil.ignore_patterns("target"))
            for flags in (["run"], ["test", "--no-run"], ["test"],
                          ["run", "--release"], ["test", "--release"]):
                with self.subTest(flags=flags):
                    result = subprocess.run(["cargo", "+ohm", "rustle", *flags, "--offline", "--locked"],
                                            cwd=project, env=env, capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 42 if flags[0] == "run" else 0,
                                     "hybrid compilation failed" if env.get("CI") else result.stderr)
                    # Cargo can skip compilation after the --no-run invocation.
                    if flags[0] == "run":
                        stats = next(json.loads(line[8:]) for line in result.stderr.splitlines()
                                     if line.startswith("rustle: {"))
                        self.assertTrue(stats["direct_mir"])
                        self.assertEqual(stats["compiled"], 7)
                        self.assertEqual("o3" in stats, "--release" in flags)

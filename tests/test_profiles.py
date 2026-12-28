"""Exercise release and custom Cargo test profiles through actual toolchains."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "crates/cli/target/release/cargo-rustle"
NIGHTLY = "nightly-2026-11-13"


@unittest.skipUnless(CLI.is_file() and os.getenv("RUSTLE_MIR_ADAPTER"), "build CLI and direct adapter")
class Profiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_"))
                    and k not in ("CARGO_TARGET_DIR", "CARGO_ENCODED_RUSTFLAGS", "RUSTFLAGS")}
        for key in ("RUSTLE_MIR_ADAPTER", "RUSTLE_BACKEND"):
            if key in os.environ:
                self.env[key] = os.environ[key]
        self.env.update(RUSTLE_ENGINE="direct", RUSTLE_TRACE="1",
                        PATH=str(ROOT / "bin") + os.pathsep + os.environ["PATH"])
        self.source = (ROOT / "examples/ohm/src/main.rs").read_text()
        self.manifest = self.project / "Cargo.toml"
        self.manifest.write_text('[package]\nname="sample"\nversion="0.0.0"\nedition="2021"\n')

    def invoke(self, *args, expected=0, compiler=NIGHTLY, **extra):
        result = subprocess.run(["cargo", "+" + compiler, "rustle", *args, "--offline"],
                                cwd=self.project, env={**self.env, **extra},
                                text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, expected, "unexpected Cargo exit code"
                         if self.env.get("CI") else result.stderr)
        return result

    def binary(self):
        (self.project / "src").mkdir()
        (self.project / "src/main.rs").write_text(self.source)

    def assert_o3(self, result):
        trace = next(line[8:] for line in result.stderr.splitlines() if line.startswith("rustle: {"))
        stats = json.loads(trace)
        self.assertTrue(stats["direct_mir"])
        self.assertGreater(stats["o3"]["offered"], 0)
        self.assertGreater(stats["o3"]["optimized"], 0)

    def test_release_and_cache(self):
        self.binary()
        args = ["build", "--message-format=json"]

        def artifact(result):
            return next(x for x in map(json.loads, result.stdout.splitlines())
                        if x.get("executable"))

        dev = artifact(self.invoke(*args))
        for option in ("RUSTLE_EXTENDED", "RUSTLE_SHARE_GENERICS"):
            other = artifact(self.invoke(*args, **{option: "1"}))
            self.assertNotEqual(other["executable"], dev["executable"])
            self.assertFalse(other["fresh"])
        self.assertTrue(artifact(self.invoke(*args))["fresh"])
        release = self.invoke(*args, "--release")
        self.assert_o3(release)
        self.assertNotEqual(artifact(release)["executable"], dev["executable"])
        self.invoke("run", "--profile=release", expected=42)
        self.assert_o3(self.invoke("run", "-vr", RUSTLE_PYTHON="1", expected=42))
        self.assertIn("oneshot", self.invoke("build", "-qr", expected=1, RUSTLE_MODE="daemon").stderr)
        self.assertIn("oneshot", self.invoke("build", "-r", expected=1, RUSTLE_MODE="daemon").stderr)

    @unittest.skipUnless(shutil.which("rustup") and subprocess.run(
        ["rustup", "which", "--toolchain", "ohm", "rustc"], capture_output=True
    ).returncode == 0, "Ohm required")
    def test_ohm_release(self):
        self.binary()
        self.assert_o3(self.invoke("run", "--release", expected=42, compiler="ohm", RUSTLE_OHM_MIR="1"))

    def test_custom_harness(self):
        with self.manifest.open("a") as manifest:
            manifest.write('\n[[test]]\nname="custom"\nharness=false\n')
        folder = self.project / "tests"
        folder.mkdir()
        test = folder / "custom.rs"
        test.write_text(self.source)
        self.invoke("test", "--no-run")
        self.invoke("test", "--test", "custom", expected=42)
        test.write_text(self.source.replace("choose(41)", "choose(0)"))
        self.invoke("test")
        self.assert_o3(self.invoke("test", "--release", RUSTLE_PYTHON="1"))
        (folder / "ordinary.rs").write_text("#[test] fn normal() {}")
        error = self.invoke("test", "--test", "ordinary", expected=101)
        self.assertIn("libtest is unsupported", error.stderr)

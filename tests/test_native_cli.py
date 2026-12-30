"""Test the installed native entry point, including cache and ABI boundaries."""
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


@unittest.skipUnless(CLI.is_file() and os.getenv("RUSTLE_RATTLE"), "build native CLI with Rattle")
class NativeCli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.project = self.folder / "sample"
        shutil.copytree(ROOT / "examples/ohm", self.project, ignore=shutil.ignore_patterns("target"))
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_"))
                    and k not in ("CARGO_TARGET_DIR", "CARGO_ENCODED_RUSTFLAGS", "RUSTFLAGS")}
        self.env.update(RUSTUP_TOOLCHAIN=NIGHTLY, RUSTLE_RATTLE=os.environ["RUSTLE_RATTLE"])
        if "RUSTLE_BACKEND" in os.environ:
            self.env["RUSTLE_BACKEND"] = os.environ["RUSTLE_BACKEND"]

    def invoke(self, *args, expected=0, **extra):
        result = subprocess.run([CLI, *args], cwd=self.project, env={**self.env, **extra},
                                text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, expected, "unexpected native CLI status"
                         if self.env.get("CI") else result.stderr)
        return result

    def test_invalid_options(self):
        for args, env, expected in [
            (["--release"], {"RUSTLE_MODE": "daemon"}, "oneshot"),
            ([], {"RUSTC_WRAPPER": "other"}, "conflicting"),
            ([], {"RUSTLE_SYNC": "2"}, "RUSTLE_SYNC"),
            ([], {"RUSTLE_PREWRITE": "2"}, "RUSTLE_PREWRITE"),
            ([], {"RUSTLE_OHM_MIR": "1"}, "Ohm compiler"),
            ([], {"RUSTLE_MODE": "unrecognized"}, "RUSTLE_MODE"),
            ([], {"RUSTLE_TOOLCHAIN": "nonexistent-rustle-toolchain"}, "not installed"),
        ]:
            with self.subTest(args=args, env=env):
                self.assertIn(expected, self.invoke("build", *args, expected=1, **env).stderr)

        result = self.invoke("build", "--target=wasm32-unknown-unknown", expected=101)
        self.assertIn("unsupported target for Rustle", result.stderr)

    def test_doctor_and_invalid_backend(self):
        self.assertIn("ELF execution: ok (42)", self.invoke("doctor").stdout)
        invalid = self.folder / "invalid.so"
        invalid.write_bytes(b"RUSTLE_RUSTC_V1\0wrong\n\0")
        for subcommand in ("doctor", "build"):
            result = self.invoke(subcommand, RUSTLE_BACKEND=str(invalid), expected=1)
            self.assertIn("mismatch", result.stderr)

    def test_cache_separation(self):
        def artifact(**extra):
            result = self.invoke("build", "--offline", "--message-format=json", **extra)
            return next(x for x in map(json.loads, result.stdout.splitlines())
                        if x.get("executable"))

        first = artifact()
        self.assertFalse(first["fresh"])
        self.assertTrue(artifact()["fresh"])
        fresh_dir = artifact(RUSTLE_SYNC="0")
        self.assertNotEqual(first["executable"], fresh_dir["executable"])
        self.assertFalse(fresh_dir["fresh"])
        self.assertNotEqual(artifact(RUSTLE_PREWRITE="1")["executable"], first["executable"])
        self.assertEqual(artifact()["executable"], first["executable"])
        self.invoke("run", "--offline", "--", "--release", "two words", expected=42)

    def test_conflicting_user_flags(self):
        result = self.invoke("build", "--offline", RUSTFLAGS="-Cpanic=unwind", expected=101)
        self.assertIn("panic=abort", result.stderr)

    @unittest.skipUnless(os.getenv("RUSTLE_MIR_ADAPTER"), "build direct adapter")
    def test_direct_does_not_need_reference_tools(self):
        result = self.invoke("run", "--offline", RUSTLE_ENGINE="direct", RUSTLE_RATTLE="missing",
                             RUSTLE_VERIFIED="missing", RUSTLE_TRACE="1", expected=42,
                             RUSTLE_MIR_ADAPTER=os.environ["RUSTLE_MIR_ADAPTER"])
        trace = next(line[8:] for line in result.stderr.splitlines() if line.startswith("rustle: {"))
        self.assertTrue(json.loads(trace)["direct_mir"])

    def test_ir_dump_and_changed_destination(self):
        source = self.project / "src/main.rs"
        source.write_text(source.read_text().replace("x ^ 3", "x ^ 255"))
        for name in ("first.json", "second.json"):
            self.invoke("run", "--offline", RUSTLE_MIR_OUT=name, expected=214)
            graph = json.loads((self.project / name).read_text())
            self.assertEqual(len(graph["functions"]), 2)

    @unittest.skipUnless(shutil.which("rustup") and subprocess.run(
        ["rustup", "which", "--toolchain", "ohm", "rustc"], capture_output=True
    ).returncode == 0, "Ohm required")
    def test_ohm_ir_dump(self):
        source = self.project / "src/main.rs"
        source.write_text(source.read_text().replace("x ^ 3", "x ^ 255"))
        self.invoke("run", "--offline", RUSTLE_MIR_OUT="ohm.json", expected=214,
                    RUSTUP_TOOLCHAIN="ohm", RUSTLE_OHM_MIR="1")
        graph = json.loads((self.project / "ohm.json").read_text())
        self.assertEqual(set(graph["functions"]), {"entry", "choose"})

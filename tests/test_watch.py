"""End-to-end workspace watch, including a failed generation and recovery."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "crates/cli/target/release/cargo-rustle"


@unittest.skipUnless(CLI.is_file() and os.getenv("RUSTLE_RATTLE"), "build native CLI with Rattle")
class Watch(unittest.TestCase):
    def test_edit_remove_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            workspace = folder / "project"
            shutil.copytree(ROOT / "examples/workspace", workspace, ignore=shutil.ignore_patterns("target"))
            (workspace / "target").mkdir()
            leaf = workspace / "leaf/src/lib.rs"
            original = leaf.read_text().replace("#![no_std]", "")
            leaf.write_text("#![no_std]\nmod inner;\npub use inner::*;\n")
            leaf = leaf.with_name("inner.rs")
            leaf.write_text(original)
            log = folder / "events"
            env = dict(os.environ, RUSTLE_SOCKET=str(folder / "ipc" / "daemon.sock"),
                       RUSTUP_TOOLCHAIN="nightly-2026-11-13")
            for key in ("RUSTC", "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER",
                        "CARGO_TARGET_DIR", "RUSTLE_TOOLCHAIN", "RUSTLE_OHM_MIR"):
                env.pop(key, None)
            with log.open("w") as out:
                watch = subprocess.Popen(
                    [CLI, "watch", "--offline", "--message-format=json"],
                    cwd=workspace, env=env, stdout=out, stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )

                def await_build(number, expected):
                    deadline = time.monotonic() + 60
                    while time.monotonic() < deadline:
                        self.assertIsNone(watch.poll(), "watch exited unexpectedly")
                        # Read only complete JSON lines from the growing Cargo log.
                        events = [json.loads(line) for line in log.read_text().split("\n")[:-1]]
                        finished = [e["success"] for e in events if e["reason"] == "build-finished"]
                        if len(finished) >= number:
                            self.assertEqual(finished[number - 1], expected is not None)
                            if expected is not None:
                                program = next(e["executable"] for e in reversed(events)
                                               if e.get("executable") and e["target"]["name"] == "demo")
                                self.assertEqual(subprocess.run([program], timeout=5).returncode, expected)
                            return
                        time.sleep(0.05)
                    self.fail("watch did not complete a build")

                try:
                    await_build(1, 42)
                    replacement = leaf.with_suffix(".new")
                    replacement.write_text(original.replace("else { 3 }", "else { 7 }"))
                    replacement.replace(leaf)
                    await_build(2, 46)
                    leaf.unlink()
                    await_build(3, None)
                    leaf.write_text(original)
                    await_build(4, 42)
                finally:
                    if watch.poll() is None:
                        os.killpg(watch.pid, signal.SIGTERM)
                    watch.wait(timeout=10)
                    subprocess.run([ROOT / "bin/rustle-driver", "daemon", "stop"],
                                   env=env, capture_output=True, timeout=10)

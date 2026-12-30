"""Exercise cargo rustle watch --run-tests through both CLI entry points."""
import os
from pathlib import Path
import runpy
import signal
import subprocess
import tempfile
import time
import unittest

from test_hosted import ROOT, PLUGIN, CLI, NIGHTLY


def library(actual, expected):
    return f"""
#[test] fn selected() {{
    let value = {actual};
    println!("observed={{value}}");
    assert_eq!(value, {expected});
}}
#[test] fn selected_other() {{ panic!("--exact was dropped"); }}
"""


class RunnerDetection(unittest.TestCase):
    def test_only_the_guest_executable_counts(self):
        running = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["running_application"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proc, target = root / "proc", root / "target dir"
            proc.mkdir()
            target.mkdir()
            (proc / "exe").symlink_to("/usr/bin/qemu-aarch64-static")
            (proc / "cwd").symlink_to(root)
            guest = target / "app"
            guest.touch(mode=0o755)
            cmdline = proc / "cmdline"
            for args in ("qemu\0/bin/true\0target dir/app\0", "qemu\0-L\0target dir/app\0/bin/true\0",
                         "qemu\0-unknown\0target dir/app\0", "qemu\0-cpu\0target dir/app\0",
                         "qemu\0--\0/bin/true\0target dir/app\0"):
                cmdline.write_bytes(os.fsencode(args))
                self.assertFalse(running(proc, target), repr(args))
            cmdline.write_bytes(b"qemu\0-strace\0--cpu\0max\0-L\0/usr\0--\0target dir/app\0arg\0")
            self.assertTrue(running(proc, target))
            cmdline.write_bytes(os.fsencode(f"qemu\0-L\0/usr\0{guest}\0"))
            self.assertTrue(running(proc, target))
            for name in ("qemu-x86_64", "qemu-x86_64-static", "qemu-s390x", "qemu-s390x-static"):
                (proc / "exe").unlink()
                (proc / "exe").symlink_to(root / name)
                self.assertTrue(running(proc, target))
            guest.chmod(0o644)
            self.assertFalse(running(proc, target))


@unittest.skipUnless(CLI.is_file() and PLUGIN.is_file(), "build CLI and backend first")
class WatchTests(unittest.TestCase):
    def test_edits(self):
        for python in (False, True):
            with self.subTest(python=python), tempfile.TemporaryDirectory() as folder:
                self.exercise(Path(folder), python)

    def exercise(self, root, python):
        app = root / "app"
        (app / "src").mkdir(parents=True)
        (app / "Cargo.toml").write_text(
            '[package]\nname="watched"\nversion="0.1.0"\nedition="2021"\n')
        source = app / "src/lib.rs"
        source.write_text(library(41, 41))
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_", "CARGO_PROFILE_"))
               and k not in ("CARGO_TARGET_DIR", "RUSTFLAGS", "RUSTDOCFLAGS", "RUSTDOC",
                             "CARGO_ENCODED_RUSTFLAGS", "CARGO_ENCODED_RUSTDOCFLAGS")}
        resident = not python and CLI.with_name("rustle-rustc").is_file()
        env.update(PATH=str(ROOT / "bin" if python else CLI.parent) + os.pathsep + env["PATH"],
                   RUSTLE_ROOT=str(ROOT), RUSTLE_ENGINE="cranelift", RUSTLE_TRACE="1",
                   RUSTLE_BACKEND=str(PLUGIN.resolve()), RUSTLE_RESIDENT=str(int(resident)),
                   RUSTLE_PYTHON=str(int(python)), CARGO_TERM_COLOR="never", CARGO_PROFILE_DEV_DEBUG="0")
        for key in ("RUSTLE_MIR_ADAPTER", "RUSTLE_SYSROOT", "RUSTLE_CLIF_BACKEND"):
            if os.getenv(key):
                env[key] = str(Path(os.environ[key]).resolve())
        cargo = ["cargo", NIGHTLY]
        watch = [*cargo, "rustle", "watch", "--run-tests", "--offline", "--locked"]
        # Avoid a second build triggered by Cargo writing the lockfile.
        subprocess.run([*cargo, "generate-lockfile", "--offline"], cwd=app, env=env,
                       capture_output=True, check=True, timeout=30)
        conflict = subprocess.run([*watch, "--run"], cwd=app, env=env,
                                  text=True, capture_output=True, timeout=30)
        self.assertNotEqual(conflict.returncode, 0)
        self.assertTrue("choose either --run or --run-tests" in conflict.stderr)
        log = root / "events"
        with log.open("w") as stream, log.open() as events:
            proc = subprocess.Popen([*watch, "--lib", "--", "--exact", "selected", "--nocapture"],
                                    cwd=app, env=env, start_new_session=True,
                                    stdout=stream, stderr=subprocess.STDOUT)

            def generation(status, *markers):
                deadline = time.monotonic() + 100
                output = ""
                while time.monotonic() < deadline:
                    output += events.read()
                    if ", waiting for edits\n" in output:
                        self.assertTrue(output.endswith(
                            f"rustle: cargo test exit status: {status}, waiting for edits\n"))
                        for marker in markers:
                            self.assertTrue(marker in output, "missing " + marker)
                        return output
                    if proc.poll() is not None:
                        break
                    time.sleep(0.05)
                self.fail("watch stopped responding" if env.get("CI") else output[-2000:])

            try:
                first = generation(0, "observed=41", "1 passed", "1 filtered out", '"llvm":false')
                if resident:
                    self.assertTrue("resident compiler status 0" in first)
                source.write_text(library(42, 41))
                generation(101, "observed=42", "1 failed", "1 filtered out")
                source.write_text('compile_error!("rejected edit");')
                self.assertFalse("observed=" in generation(101, "rejected edit"))
                source.write_text(library(43, 43))
                generation(0, "observed=43", "1 passed", "1 filtered out")
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=10)

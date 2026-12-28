"""Preloaded compiler watch: dependencies, failed generations and recovery."""
import contextlib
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


class ResidentWatch(unittest.TestCase):
    def test_primary_package(self):
        if not CLI.with_name("rustle-rustc").is_file():
            self.skipTest("build the optional resident compiler")
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as cleanup:
            root = Path(folder)
            app = root / "app"
            for directory, name in ((app, "consumer"), (app / "dep", "producer")):
                (directory / "src").mkdir(parents=True)
                (directory / "Cargo.toml").write_text(
                    f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2021"\n')
            with (app / "Cargo.toml").open("a") as manifest:
                manifest.write('[dependencies]\nproducer={path="dep"}\n')
            (app / "build.rs").write_text('fn main(){println!("cargo:rustc-env=BUILD_TAG=ok");}')
            dep = app / "dep/src/lib.rs"
            dep.write_text('pub fn answer()->u8 { 41 }')
            source = app / "src/main.rs"
            good = ('#[inline(never)] pub fn transform(x:u8)->u8 { x ^ 3 }\n'
                    'fn main(){println!("{} {} {}", env!("CARGO_PKG_NAME"),env!("BUILD_TAG"),transform(producer::answer()));}')
            log = root / "events"
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_"))
                   and k not in ("CARGO_TARGET_DIR", "CARGO_ENCODED_RUSTFLAGS", "RUSTFLAGS")}
            env.update(RUSTLE_RESIDENT="1", RUSTLE_ENGINE="hosted", RUSTLE_TRACE="1",
                       RUSTUP_TOOLCHAIN="nightly-2026-11-13", RUSTLE_ROOT=str(ROOT),
                       RUSTLE_MIR_ADAPTER="unavailable", RUSTLE_SOCKET=str(root / "ipc/d"))
            links = root / "links"
            if "RUSTLE_MIR_ADAPTER" in os.environ:
                # Change the watched driver's identity without touching the checkout.
                (root / "bin").mkdir()
                for name in ("rustle-driver", "rustle-cli.py"):
                    shutil.copy2(ROOT / "bin" / name, root / "bin")
                shutil.copytree(ROOT / "rustle", root / "rustle", ignore=shutil.ignore_patterns("__pycache__"))
                module = root / "rustle/watch_probe.py"
                module.write_text("# initial\n")
                good += '\nconst _: &str = env!("RUSTLE_WATCH_DRIVER_ID");\n'
                env.update(RUSTLE_ROOT=str(root),
                           RUSTLE_BACKEND=str(ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so"),
                           RUSTLE_MIR_ADAPTER=str(Path(os.environ["RUSTLE_MIR_ADAPTER"]).resolve()),
                           RUSTLE_LINK_TRACE=str(links))
                cleanup.callback(subprocess.run, [ROOT / "bin/rustle-driver", "daemon", "stop"],
                                 env={**env, "RUSTLE_ENGINE": "direct"}, capture_output=True, timeout=10)
            if "RUSTLE_BACKEND" in os.environ:
                env["RUSTLE_BACKEND"] = os.environ["RUSTLE_BACKEND"]
            source.write_text(good)
            # File creation inside the workspace is a watch event. Finish
            # dependency resolution before counting source-triggered runs.
            subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=app,
                           env=env, capture_output=True, check=True, timeout=30)
            with log.open("w") as stream:
                proc = subprocess.Popen([CLI, "watch", "--run", "--offline", "--locked"], cwd=app,
                                        env=env, start_new_session=True,
                                        stdout=stream, stderr=subprocess.STDOUT)

                def wait(marker):
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        self.assertIsNone(proc.poll(), "watch exited early")
                        if marker in log.read_text():
                            return
                        time.sleep(0.025)
                    self.fail("missing " + marker if env.get("CI") else log.read_text()[-2000:])

                try:
                    wait("consumer ok 42")
                    wait("resident compiler status 0")
                    source.write_text(good.replace("x ^ 3", "x ^ 1"))
                    wait("consumer ok 40")
                    if "RUSTLE_MIR_ADAPTER" in os.environ:
                        self.assertTrue('"rattle_functions":1' in log.read_text())
                        self.assertTrue(links.is_file(), "missing daemon events" if env.get("CI") else log.read_text()[-2000:])
                        events = [json.loads(line) for line in links.read_text().splitlines()]
                        self.assertTrue(any(e["hit"] and e["changed"] == 1 for e in events))
                        # The compiler and linker must both stop reusing the old
                        # daemon. Restoring the sources permits reuse again.
                        # Cargo may replay diagnostics of the unchanged dependency.
                        def transfers_after(result):
                            return log.read_text().split(f"consumer ok {result}")[-1].count("rustle-leaves:")

                        leaves = transfers_after(42)
                        self.assertGreater(leaves, 0)
                        module.write_text("# changed\n")
                        source.write_text(good.replace("x ^ 3", "x ^ 4"))
                        wait("consumer ok 45")
                        self.assertEqual(transfers_after(40), leaves - 1)
                        self.assertEqual(len(links.read_text().splitlines()), len(events))
                        module.write_text("# initial\n")
                        source.write_text(good.replace("x ^ 3", "x ^ 5"))
                        wait("consumer ok 44")
                        self.assertEqual(transfers_after(45), leaves)
                        self.assertGreater(len(links.read_text().splitlines()), len(events))
                    runs = log.read_text().count("consumer ok ")
                    source.write_text('compile_error!("intentional bad edit");')
                    wait("intentional bad edit")
                    wait("resident compiler status 1")
                    wait("cargo run exit status: 101")
                    self.assertEqual(log.read_text().count("consumer ok "), runs)
                    dep.write_text('pub fn answer()->u8 { 40 }')
                    source.write_text(good)
                    wait("consumer ok 43")
                    self.assertGreaterEqual(log.read_text().count("resident compiler status 0"), 2)
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=10)

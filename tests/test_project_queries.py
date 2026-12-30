"""Cargo workspace queries should work before the backend is built."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "crates/cli/target/release/cargo-rustle"
TOOLCHAIN = "+nightly-2026-11-13"


@unittest.skipUnless(CLI.is_file(), "build the native launcher")
class ProjectQueries(unittest.TestCase):
    def test_native_and_python_match_cargo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Cargo.toml").write_text('[workspace]\nmembers=["app","lib"]\nresolver="2"\n')
            for name in ("app", "lib"):
                member = root / name
                (member / "src").mkdir(parents=True)
                (member / "src/lib.rs").write_text('compile_error!("query compiled a package");')
                deps = '[dependencies]\nlib={path="../lib"}\n' if name == "app" else ""
                (member / "Cargo.toml").write_text(
                    f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2021"\n{deps}')
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(("RUSTLE_", "CARGO_BUILD_", "RUSTC", "RUSTDOC"))
                   and key not in ("CARGO_TARGET_DIR", "CARGO", "RUSTFLAGS")}
            env.update(PATH=str(ROOT / "bin") + os.pathsep + env["PATH"],
                       RUSTLE_BACKEND=str(root / "absent.so"), CARGO_TERM_COLOR="never")
            cwd = root / "app/src"

            def invoke(*args):
                return subprocess.run(["cargo", TOOLCHAIN, *args, "--offline"], cwd=cwd,
                                      env=env, capture_output=True, timeout=30)

            self.assertEqual(invoke("generate-lockfile").returncode, 0)
            for args in (
                ("metadata", "--locked", "--format-version=1", "--no-deps",
                 "--config", 'build.target-dir="custom directory"'),
                ("locate-project", "--workspace", "--message-format=plain"),
                ("tree", "--locked", "--edges", "normal", "-p", "app"),
                ("pkgid", "--locked", "--manifest-path", "../Cargo.toml", "-p", "lib"),
                ("pkgid", "--locked", "-p", "missing"),
            ):
                reference = invoke(*args)
                self.assertEqual(reference.returncode == 0, args[-1] != "missing")
                for python in ("0", "1"):
                    with self.subTest(command=args[0], python=python):
                        env["RUSTLE_PYTHON"] = python
                        actual = invoke("rustle", *args)
                        self.assertEqual(actual.returncode, reference.returncode)
                        self.assertTrue(actual.stdout == reference.stdout, "Cargo query output differed")
                        if reference.returncode:
                            self.assertIn(b"missing", actual.stderr)
            self.assertFalse((root / "target/rustle").exists())

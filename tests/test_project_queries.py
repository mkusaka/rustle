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
                ("-C", "../..", "--color=never", "locate-project", "--manifest-path",
                 "app/Cargo.toml", "-Zunstable-options", "--message-format=plain"),
                ("info", "app"),
                ("config", "get", "-Zunstable-options", "--config", "build.jobs=2",
                 "--format=json", "build.jobs"),
                ("read-manifest", "--manifest-path", "../Cargo.toml"),
                ("verify-project",),
                ("package", "--list", "--no-metadata", "-p", "lib"),
                ("package", "-p", "lib", "-ql"),
                ("package", "-lv", "-p", "lib"),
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

    def test_directory_error_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            for python in ("0", "1"):
                env = dict(os.environ, PATH=str(ROOT / "bin") + os.pathsep + os.environ["PATH"],
                           RUSTLE_PYTHON=python, RUSTLE_BACKEND=str(Path(tmp) / "absent.so"))
                for code, args in (
                    (1, ["-C"]), (1, ["-C.", "-C.", "-Zunstable-options", "metadata"]),
                    (101, ["-C.", "b", "-Zunstable-options", "--help"]),
                    (101, ["-C.", "test", "--", "-Zunstable-options"]),
                    (101, ["-C", "missing", "-Zunstable-options", "locate-project"]),
                ):
                    with self.subTest(python=python, args=args):
                        result = subprocess.run(["cargo", TOOLCHAIN, "rustle", *args],
                                                cwd=tmp, env=env, capture_output=True, timeout=30)
                        self.assertEqual(result.returncode, code, result.stderr)
                        self.assertFalse(result.stdout)

    def test_workspace_build_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / ".cargo"
            config.mkdir()
            (config / "config.toml").write_text(
                '[alias]\nci="unit --locked"\nunit=["test", "--workspace"]\n'
                'start="run --frozen"\nloop-one="loop-two"\nloop-two="loop-one"\n'
                'external="other-plugin"\nedit="fix"\ntool="+nightly test"\n')
            for python in ("0", "1"):
                env = dict(os.environ, PATH=str(ROOT / "bin") + os.pathsep + os.environ["PATH"],
                           RUSTLE_PYTHON=python, RUSTLE_BACKEND=str(Path(tmp) / "absent.so"))

                def invoke(*args):
                    return subprocess.run(["cargo", TOOLCHAIN, *args], cwd=tmp, env=env,
                                          capture_output=True, timeout=30)

                for alias, command in (("ci", "test"), ("start", "run")):
                    actual = invoke("rustle", "--offline", alias, "--help")
                    self.assertEqual(actual.returncode, 0, actual.stderr)
                    self.assertEqual(actual.stdout, invoke(command, "--help").stdout)
                for alias in ("loop-one", "external", "edit", "tool", "absent"):
                    self.assertNotEqual(invoke("rustle", alias, "--help").returncode, 0)

    def test_empty_cargo_home_preserves_user_shortcuts(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "user"
            (home / ".cargo").mkdir(parents=True)
            (home / ".cargo/config.toml").write_text('[alias]\nrm="check"\n')
            env = dict(os.environ, HOME=str(home), CARGO_HOME="",
                       PATH=str(ROOT / "bin") + os.pathsep + os.environ["PATH"])
            env.setdefault("RUSTUP_HOME", str(Path.home() / ".rustup"))
            env.pop("CARGO_ALIAS_RM", None)
            for python in ("0", "1"):
                with self.subTest(python=python):
                    result = subprocess.run(["cargo", TOOLCHAIN, "rustle", "rm", "--help"],
                                            cwd=tmp, env=dict(env, RUSTLE_PYTHON=python),
                                            capture_output=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(b"Usage: cargo check", result.stdout)

    def test_project_edits_without_backend(self):
        for python in ("0", "1"):
            with self.subTest(python=python), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                env = {key: value for key, value in os.environ.items()
                       if not key.startswith(("RUSTLE_", "CARGO_BUILD_", "RUSTC", "RUSTDOC"))
                       and key not in ("CARGO_TARGET_DIR", "CARGO", "RUSTFLAGS")}
                env.update(PATH=str(ROOT / "bin") + os.pathsep + env["PATH"], RUSTLE_PYTHON=python,
                           RUSTLE_BACKEND=str(root / "absent.so"), CARGO_ALIAS_RM="build --help")

                def invoke(*args):
                    subprocess.run(["cargo", TOOLCHAIN, "rustle", *args, "--offline"],
                                   env=env, cwd=root, check=True, capture_output=True, timeout=30)

                invoke("new", "--vcs=none", "app")
                (root / "lib").mkdir()
                invoke("init", "--lib", "--vcs=none", "lib")
                manifest = root / "app/Cargo.toml"
                invoke("add", "--manifest-path", str(manifest), "--path", "lib")
                self.assertIn("lib =", manifest.read_text())
                invoke("update", "--manifest-path", str(manifest), "-p", "lib")
                self.assertIn('name = "lib"', (root / "app/Cargo.lock").read_text())
                invoke("rm", "--manifest-path", str(manifest), "lib")
                self.assertIn("lib =", manifest.read_text())
                del env["CARGO_ALIAS_RM"]
                invoke("rm", "--manifest-path", str(manifest), "lib")
                self.assertNotIn("lib =", manifest.read_text())
                self.assertFalse((root / "app/target").exists())

    def test_help_outside_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, PATH=str(ROOT / "bin") + os.pathsep + os.environ["PATH"],
                       RUSTLE_BACKEND=str(Path(tmp) / "absent.so"), CARGO_TERM_COLOR="never")

            def invoke(*args):
                return subprocess.run(["cargo", TOOLCHAIN, *args], env=env, cwd=tmp,
                                      capture_output=True, timeout=30)

            prefix = str(Path(tmp) / "private prefix")
            for python in ("0", "1"):
                env["RUSTLE_PYTHON"] = python
                result = invoke("rustle", "install", "--root", prefix, "--list", "--offline")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, b"")
            # Cargo permits an override of its r shortcut.
            env["CARGO_ALIAS_R"] = "build"
            for args in (("build", "--help"), ("build", "-vh"), ("r", "-h"), ("run", "-h"), ("install", "--help"),
                         ("report", "future-incompatibilities", "--help"),
                         ("report", "-Zbuild-analysis", "sessions", "--help"),
                         ("report", "timings", "-h"), ("report", "rebuilds", "--help")):
                expected = invoke("build", "-h") if args[0] == "r" else invoke(*args)
                self.assertEqual(expected.returncode, 0)
                for python in ("0", "1"):
                    with self.subTest(args=args, python=python):
                        env["RUSTLE_PYTHON"] = python
                        actual = invoke("rustle", *args)
                        self.assertEqual(actual.returncode, 0, actual.stderr)
                        self.assertEqual(actual.stdout, expected.stdout)
            for python in ("0", "1"):
                env["RUSTLE_PYTHON"] = python
                self.assertNotEqual(invoke("rustle", "run", "--", "--help").returncode, 0)

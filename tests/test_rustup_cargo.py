import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class RustupCargo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bundle = Path(tmp.name)
        for directory in ("bin", "repo/tools", "host/bin", "product"):
            (bundle / directory).mkdir(parents=True)
        (bundle / "repo/tools/activate-portable.sh").touch()
        self.shim = bundle / "bin/cargo"
        shutil.copy(Path(__file__).resolve().parents[1] / "tools/rustup-cargo", self.shim)
        for path in ("host/bin/cargo", "product/cargo-rustle"):
            tool = bundle / path
            tool.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "${0##*/}" "$@"\n')
            tool.chmod(0o755)

    def invoke(self, *args):
        return subprocess.check_output([self.shim, *args], text=True).splitlines()

    def test_globals_and_program_args(self):
        self.assertEqual(
            self.invoke("-vv", "--config", "profile.dev.opt-level = 1", "--color=never",
                        "r", "--offline", "--", "--config", "x"),
            ["cargo-rustle", "rustle", "r", "-vv", "--config=profile.dev.opt-level = 1",
             "--color=never", "--offline", "--", "--config", "x"])

    def test_nested_globals(self):
        self.assertEqual(self.invoke("--offline", "rustle", "--color", "never", "-q", "t", "--", "-q"),
                         ["cargo-rustle", "rustle", "t", "--offline", "--color=never", "-q", "--", "-q"])

    def test_change_directory_before_planning(self):
        project = self.shim.parents[1] / "local app"
        project.mkdir()
        tool = self.shim.parents[1] / "product/cargo-rustle"
        tool.write_text('#!/usr/bin/env bash\npwd -P\nprintf "%s\\n" "$@"\n')
        for option in (["-C", str(project)], ["-C" + str(project)], ["-C=" + str(project)]):
            self.assertEqual(self.invoke(*option, "-Z", "unstable-options", "rustle", "run", "--", "-C"),
                             [str(project.resolve()), "rustle", "run", "-Zunstable-options", "--", "-C"])
        self.assertEqual(self.invoke("-C", str(project), "build", "-Zunstable-options"),
                         [str(project.resolve()), "rustle", "build", "-Zunstable-options"])

    def test_change_directory_stops_at_implicit_app_arguments(self):
        for args in (("run", "hello", "-Zunstable-options"),
                     ("r", "-qp", "app", "-", "-Z", "unstable-options"),
                     ("run", "--bin", "tool", "input", "-Z=unstable-options"),
                     ("watch", "--run", "input", "-Zunstable-options")):
            with self.subTest(args=args):
                result = subprocess.run([self.shim, "-C", ".", *args], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn("requires -Zunstable-options", result.stderr)
        for args in (("run", "--bin", "tool", "-Z=unstable-options", "input"),
                     ("r", "-qp", "app", "-Z", "unstable-options", "input"),
                     ("test", "filter", "-Zunstable-options")):
            self.assertEqual(self.invoke("-C", ".", *args), ["cargo-rustle", "rustle", *args])

    def test_cargo_diagnostics(self):
        self.assertEqual(self.invoke("-Z", "help"), ["cargo", "-Zhelp"])
        self.assertEqual(self.invoke("-Zhelp"), ["cargo", "-Zhelp"])
        self.assertEqual(self.invoke("--explain", "E0382"), ["cargo", "--explain", "E0382"])
        self.assertEqual(self.invoke("--explain=E0382"), ["cargo", "--explain=E0382"])

    def test_script_arguments(self):
        self.assertEqual(self.invoke("-Z", "script", "--offline", "my app.rs", "--help", "--", "-Zother"),
                         ["cargo-rustle", "rustle", "run", "-Zscript", "--offline",
                          "--manifest-path=my app.rs", "--", "--help", "--", "-Zother"])
        for path in ("./tool", "/tmp/tool", "dir.with.dots/tool"):
            self.assertEqual(self.invoke("-Zscript", path, "--help"),
                             ["cargo-rustle", "rustle", "run", "-Zscript", "--manifest-path=" + path,
                              "--", "--help"])
        self.assertEqual(self.invoke("-Zscript", "test", "-m", "src.rs"),
                         ["cargo-rustle", "rustle", "test", "-Zscript", "-m", "src.rs"])

    def test_artifact_and_report_globals(self):
        self.assertEqual(self.invoke("-Z=bindeps", "build"),
                         ["cargo-rustle", "rustle", "build", "-Zbindeps"])
        self.assertEqual(self.invoke("-Z", "bindeps", "metadata"),
                         ["cargo", "-Zbindeps", "metadata"])
        self.assertEqual(self.invoke("-Z", "build-analysis", "rustle", "report", "sessions"),
                         ["cargo-rustle", "rustle", "report", "-Zbuild-analysis", "sessions"])

    def test_build_std_globals(self):
        self.assertEqual(
            self.invoke("-Z", "build-std=core,alloc", "--offline", "-Zunstable-options",
                        "-Zbuild-std-features=compiler-builtins-mem", "build", "--unit-graph"),
            ["cargo-rustle", "rustle", "build", "-Zbuild-std=core,alloc", "--offline",
             "-Zunstable-options", "-Zbuild-std-features=compiler-builtins-mem", "--unit-graph"])
        self.assertEqual(self.invoke("-Zbuild-std", "rustle", "run", "--", "-Z", "untouched"),
                         ["cargo-rustle", "rustle", "run", "-Zbuild-std", "--", "-Z", "untouched"])

    def test_nested_and_host_commands(self):
        self.assertEqual(self.invoke("--locked", "rustle", "nextest", "run"),
                         ["cargo-rustle", "rustle", "nextest", "run", "--locked"])
        self.assertEqual(self.invoke("--offline", "metadata"),
                         ["cargo", "--offline", "metadata"])
        self.assertEqual(self.invoke("-vV"), ["cargo", "-vV"])

    def test_nextest_build_flags_follow_its_action(self):
        for cmd in ("list", "run", "r"):
            self.assertEqual(self.invoke("--offline", "-q", "nextest", cmd, "--lib", "--", "--quiet"),
                             ["cargo-rustle", "rustle", "nextest", cmd, "--offline", "--cargo-quiet",
                              "--lib", "--", "--quiet"])
        self.assertEqual(self.invoke("--locked", "-vv", "rustle", "nextest", "--manifest-path", "list",
                                     "-P", "run", "list", "--message-format=json"),
                         ["cargo-rustle", "rustle", "nextest", "--manifest-path", "list", "-P", "run",
                          "list", "--locked", "--cargo-verbose", "--cargo-verbose", "--message-format=json"])
        self.assertEqual(self.invoke("--config", "build.jobs=2", "nextest", "--profile=default",
                                     "r", "--config=build.jobs=1"),
                         ["cargo-rustle", "rustle", "nextest", "--profile=default", "r",
                          "--config=build.jobs=2", "--config=build.jobs=1"])

    def test_nextest_option_values(self):
        self.assertEqual(self.invoke("--config=-v", "-q", "nextest", "--manifest-path=-q", "list"),
                         ["cargo-rustle", "rustle", "nextest", "--manifest-path=-q", "list",
                          "--config=-v", "--cargo-quiet"])
        self.assertEqual(self.invoke("--color=-q", "-v", "nextest", "--manifest-path", "-", "r"),
                         ["cargo-rustle", "rustle", "nextest", "--manifest-path", "-", "r",
                          "--color=-q", "--cargo-verbose"])
        for args in (("--config", "-v", "nextest", "list"), ("--color", "-q", "nextest", "run"),
                     ("--offline", "nextest", "--manifest-path", "--", "list"),
                     ("--offline", "nextest", "-P", "-v", "run")):
            with self.subTest(args=args):
                result = subprocess.run([self.shim, *args], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn("Missing value", result.stderr)
                self.assertFalse(result.stdout)

    def test_child_directory_and_config_flags(self):
        tail = ["--", "--target-dir", "child", "--artifact-dir=child", "--config", "build.jobs=2"]
        for command in ("test", "bench", "rustc", "nextest run", "nextest list"):
            with self.subTest(command=command):
                action = command.split()
                self.assertEqual(self.invoke("--config", "build.jobs=1", *action, *tail),
                                 ["cargo-rustle", "rustle", *action, "--config=build.jobs=1", *tail])

    def test_package_fix_and_vendor_routes(self):
        for cmd, flag in (("package", "--list"), ("fix", "--all-targets"), ("report", "future-incompatibilities")):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.invoke("--offline", cmd, flag),
                                 ["cargo-rustle", "rustle", cmd, "--offline", flag])
        self.assertEqual(self.invoke("--locked", "vendor", "offline sources"),
                         ["cargo", "--locked", "vendor", "offline sources"])
        self.assertEqual(self.invoke("--list"), ["cargo", "--list"])

    def test_nested_help(self):
        for args in ([], ["help"], ["-h"], ["--help"]):
            self.assertEqual(self.invoke("rustle", *args), ["cargo-rustle", "rustle", "--help"])
        self.assertEqual(self.invoke("--help"), ["cargo", "--help"])

    def test_install_routes(self):
        for prefix in ([], ["rustle"]):
            args = ["--path", "local project", "--root", "install prefix"]
            self.assertEqual(self.invoke("--offline", *prefix, "install", *args),
                             ["cargo-rustle", "rustle", "install", "--offline", *args])

            self.assertEqual(self.invoke(*prefix, "uninstall", "--root", "install prefix", "probe"),
                             ["cargo", "uninstall", "--root", "install prefix", "probe"])

    def test_mutations_diagnose_wrapper_before_activation(self):
        for command in (["rustle", "fix"], ["rustle", "install"], ["clippy", "--fix"],
                        ["rustle", "clippy", "--lib", "--fix"]):
            for key in ("RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER",
                        "CARGO_BUILD_RUSTC_WRAPPER", "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER"):
                with self.subTest(command=command, key=key):
                    result = subprocess.run([self.shim, "--offline", *command],
                                            env={**os.environ, key: "wrapper"}, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn(key, result.stderr)
                    self.assertFalse(result.stdout)

        result = subprocess.check_output([self.shim, "clippy", "--", "--fix"],
                                         env={**os.environ, "RUSTC_WRAPPER": "wrapper"}, text=True)
        self.assertEqual(result.splitlines(), ["cargo-rustle", "rustle", "clippy", "--", "--fix"])

    def test_nested_workspace_commands(self):
        for cmd, args in (("new", ["app"]), ("init", ["."]), ("add", ["--path", "../lib"]),
                          ("update", ["-p", "lib"]), ("remove", ["lib"]),
                          ("metadata", ["--format-version=1"]), ("locate-project", []),
                          ("info", ["app"]), ("config", ["get", "build.jobs"]),
                          ("read-manifest", []), ("verify-project", []),
                          ("tree", []), ("pkgid", []), ("generate-lockfile", []),
                          ("vendor", ["offline sources"]), ("fetch", ["--target", "aarch64-unknown-linux-gnu"])):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.invoke("--offline", "rustle", cmd, *args),
                                 ["cargo", "--offline", cmd, *args])

        self.assertEqual(self.invoke("rustle", "rm", "lib"), ["cargo", "remove", "lib"])

    def test_project_commands(self):
        for command in ("new", "init", "pkgid"):
            with self.subTest(command=command):
                self.assertEqual(self.invoke("--offline", command, "example"),
                                 ["cargo", "--offline", command, "example"])

    def test_dependency_commands(self):
        for cmd, args in (("add", ["--path", "../library"]), ("update", ["-p", "library"]),
                          ("remove", ["library"]), ("rm", ["library"])):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.invoke("--offline", cmd, *args),
                                 ["cargo", "--offline", "remove" if cmd == "rm" else cmd, *args])

    def test_no_fallback(self):
        for args in (("--config",), ("--offline", "unknown"), ("--unknown", "build"),
                     ("-Zscript", "tool"), ("-Zscript", "./Cargo.toml"),
                     ("-C.", "-Zscript", "./tool", "-Zunstable-options"),
                     ("tool.rs",), ("-C.", "-Zscript", "tool.rs", "-Zunstable-options"),
                     ("-C",), ("-C", ".", "run", "--", "-Zunstable-options"),
                     ("-Zunstable-options", "-C.", "-C=.", "run"),
                     ("-Z",), ("-Z", "unknown", "run"), ("-Zbuild-std-other", "check")):
            result = subprocess.run([self.shim, *args], capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(result.stdout)

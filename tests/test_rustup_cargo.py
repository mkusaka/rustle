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
            ["cargo-rustle", "rustle", "-vv", "--config=profile.dev.opt-level = 1",
             "--color=never", "r", "--offline", "--", "--config", "x"])

    def test_nested_globals(self):
        self.assertEqual(self.invoke("--offline", "rustle", "--color", "never", "-q", "t", "--", "-q"),
                         ["cargo-rustle", "rustle", "--offline", "--color=never", "-q", "t", "--", "-q"])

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

    def test_clustered_directory_and_unstable_options(self):
        self.assertEqual(self.invoke("-C.", "-qZunstable-options", "locate-project"),
                         ["cargo", "-q", "-Zunstable-options", "locate-project"])
        self.assertEqual(self.invoke("-vvC=.", "-Zunstable-options", "r", "--", "-qCchild"),
                         ["cargo-rustle", "rustle", "-vv", "-Zunstable-options", "r", "--", "-qCchild"])
        self.assertEqual(self.invoke("-vZ", "bindeps", "nextest", "run"),
                         ["cargo-rustle", "rustle", "nextest", "run", "--cargo-verbose", "-Zbindeps"])

    def test_change_directory_alias_order(self):
        for action in ("b", "c", "d", "r", "t", "rm"):
            with self.subTest(action=action):
                args = ["-C.", "--offline", action, "-Zunstable-options", "--help"]
                rejected = subprocess.run([self.shim, *args], capture_output=True, text=True)
                self.assertEqual(rejected.returncode, 101)
                self.assertIn("requires -Zunstable-options", rejected.stderr)
                self.assertIn("-Zunstable-options",
                              self.invoke("-C.", "-Z", "unstable-options", action, "--help"))

    def test_change_directory_stops_at_implicit_app_arguments(self):
        for args in (("run", "hello", "-Zunstable-options"),
                     ("rustc", "--test", "unit", "input", "-Zunstable-options"),
                     ("rustdoc", "--output-format", "html", "input", "-Zunstable-options"),
                     ("r", "-qp", "app", "-", "-Z", "unstable-options"),
                     ("run", "--bin", "tool", "input", "-Z=unstable-options"),
                     ("run", "--target", "--target=host-tuple", "--", "-Zunstable-options"),
                     ("run", "--target", "--target", "host-tuple", "arg", "-Zunstable-options"),
                     ("watch", "--run", "input", "-Zunstable-options")):
            with self.subTest(args=args):
                result = subprocess.run([self.shim, "-C", ".", *args], capture_output=True, text=True)
                self.assertEqual(result.returncode, 101)
                self.assertIn("requires -Zunstable-options", result.stderr)
        for args in (("run", "--bin", "tool", "-Z=unstable-options", "input"),
                     ("run", "-qp", "app", "-Z", "unstable-options", "input"),
                     ("run", "--target", "-Zunstable-options", "--target=host-tuple"),
                     ("run", "--target", "--target", "host-tuple", "-Zunstable-options"),
                     ("run", "-m", "app/Cargo.toml", "--target-dir", "out", "-Zunstable-options"),
                     ("rustc", "--print", "cfg", "-Zunstable-options"),
                     ("rustdoc", "--output-format", "html", "-Zunstable-options"),
                     ("test", "filter", "-Zunstable-options")):
            self.assertEqual(self.invoke("-C", ".", *args), ["cargo-rustle", "rustle", *args])

    def test_cargo_diagnostics(self):
        self.assertEqual(self.invoke("-Z", "root-dir=../work tree", "-Zrustc-unicode", "check"),
                         ["cargo-rustle", "rustle", "check", "-Zroot-dir=../work tree", "-Zrustc-unicode"])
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
        self.assertEqual(self.invoke("rustle", "-Zscript", "app.rs", "--help", "--"),
                         ["cargo-rustle", "rustle", "run", "-Zscript", "--manifest-path=app.rs",
                          "--", "--help", "--"])
        self.assertEqual(self.invoke("-Zscript", "test", "-m", "src.rs"),
                         ["cargo-rustle", "rustle", "test", "-Zscript", "-m", "src.rs"])

    def test_existing_script_requires_opt_in(self):
        for name in ("app.rs", "tool"):
            script = self.shim.parents[1] / name
            script.write_text("fn main() {}")
            result = subprocess.run([self.shim, str(script), "-Zscript"], capture_output=True,
                                    env=dict(os.environ, CARGO_UNSTABLE_SCRIPT="false"))
            self.assertEqual(result.returncode, 101)
            self.assertEqual(result.stderr.count(b"requires -Zscript"), 1)
            self.assertFalse(result.stdout)

    def test_script_config_after_chdir(self):
        project = self.shim.parents[1] / "local app"
        project.mkdir()
        tool = self.shim.parents[1] / "host/bin/cargo"
        tool.write_text("""#!/usr/bin/env bash
[[ $PWD == */'local app' && $1 == -Zunstable-options && $2 == --config=ci.toml &&
   $3 == -Zunstable-options && $4 == config && $5 == get && $6 == unstable.script &&
   $7 == --format=json-value && $# == 7 ]] || exit 1
echo true
""")
        for path in ("demo.rs", "./tool"):
            self.assertEqual(self.invoke("-Zunstable-options", "-C", str(project), "--config", "ci.toml",
                                         path, "--config", "other.toml", "--help"),
                             ["cargo-rustle", "rustle", "run", "-Zunstable-options", "--config=ci.toml",
                              "--manifest-path=" + path, "--", "--config", "other.toml", "--help"])

    def test_literal_alias_precedes_direct_script(self):
        host = self.shim.parents[1] / "host/bin/cargo"
        host.write_text("""#!/usr/bin/env bash
[[ $* == "config get alias -Zunstable-options --offline --format=toml" ]] || exit 1
echo 'alias."demo.rs" = "run --help"'
echo 'alias."ci.check.rs" = ["check", "--locked"]'
""")
        for name in ("demo.rs", "ci.check.rs"):
            self.assertEqual(self.invoke(name, "--offline"),
                             ["cargo-rustle", "rustle", name, "--offline"])
            self.assertEqual(self.invoke("-Zscript", name),
                             ["cargo-rustle", "rustle", "-Zscript", name])
            self.assertEqual(self.invoke("rustle", "-Zscript", name),
                             ["cargo-rustle", "rustle", "-Zscript", name])
        for path in ("./demo.rs", "other.rs", "check.rs"):
            self.assertEqual(self.invoke("-Zscript", path),
                             ["cargo-rustle", "rustle", "run", "-Zscript",
                              "--manifest-path=" + path, "--"])

    def test_profile_globals(self):
        for name in ("profile-rustflags", "codegen-backend", "panic-immediate-abort", "feature-unification",
                     "public-dependency", "profile-hint-mostly-unused", "hint-min-opt-level", "hint-msrv",
                     "minimal-versions", "direct-minimal-versions", "avoid-dev-deps", "sbom",
                     "host-config", "target-applies-to-host", "any-build-script-metadata", "dual-proc-macros",
                     "embed-metadata", "embed-metadata=no", "build-dir-new-layout", "build-dir-new-layout=no",
                     "mem-stats", "section-timings", "checksum-freshness", "fine-grain-locking", "mtime-on-use",
                     "binary-dep-depinfo", "rustdoc-depinfo",
                     "rustdoc-scrape-examples", "rustdoc-mergeable-info", "rustdoc-map"):
            self.assertEqual(self.invoke("-Z", name, "build"),
                             ["cargo-rustle", "rustle", "build", "-Z" + name])

    def test_feature_policy_globals(self):
        for name in ("allow-features", "allow-features=", "allow-features=trait_alias,bindeps",
                     "no-index-update", "msrv-policy", "prerelease"):
            with self.subTest(name=name):
                self.assertEqual(self.invoke("-Z", name, "check"),
                                 ["cargo-rustle", "rustle", "check", "-Z" + name])
                self.assertEqual(self.invoke("-Z" + name, "metadata"),
                                 ["cargo", "-Z" + name, "metadata"])


    def test_artifact_and_report_globals(self):
        self.assertEqual(self.invoke("-Z=bindeps", "build"),
                         ["cargo-rustle", "rustle", "build", "-Zbindeps"])
        self.assertEqual(self.invoke("-Z", "bindeps", "metadata"),
                         ["cargo", "-Zbindeps", "metadata"])
        self.assertEqual(self.invoke("-Z", "build-analysis", "rustle", "report", "sessions"),
                         ["cargo-rustle", "rustle", "report", "-Zbuild-analysis", "sessions"])

    def test_panic_abort_tests(self):
        args = ["test", "--lib", "--", "filter"]
        expected = ["cargo-rustle", "rustle", "test", "-Zpanic-abort-tests", *args[1:]]
        self.assertEqual(self.invoke("-Zpanic-abort-tests", *args), expected)
        self.assertEqual(self.invoke("-Z", "panic-abort-tests", "rustle", *args), expected)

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

    def test_inner_unstable_options_replace_outer_group(self):
        for inner in (["-Z", "fine-grain-locking"], ["-vZfine-grain-locking"]):
            rejected = subprocess.run([self.shim, "-Zunstable-options", "-C.", "run", *inner],
                                      capture_output=True, text=True)
            self.assertEqual(rejected.returncode, 101)
            self.assertIn("requires -Zunstable-options", rejected.stderr)
            self.assertEqual(self.invoke("-Zhint-msrv", "run", *inner),
                             ["cargo-rustle", "rustle", "-Zhint-msrv", "run", *inner])
            self.assertIn("-Zunstable-options", self.invoke("-Zunstable-options", "-C.", "run", "input", *inner))

    def test_separate_cargo_config_groups(self):
        for args in (["run", "--config", "inner.toml"], ["run", "input", "--config=child"]):
            self.assertEqual(self.invoke("--config", "outer.toml", *args),
                             ["cargo-rustle", "rustle", "--config=outer.toml", *args])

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

        self.assertEqual(self.invoke("rustle", "rm", "lib"), ["cargo-rustle", "rustle", "rm", "lib"])

    def test_project_commands(self):
        for command in ("new", "init", "pkgid"):
            with self.subTest(command=command):
                self.assertEqual(self.invoke("--offline", command, "example"),
                                 ["cargo", "--offline", command, "example"])

    def test_dependency_commands(self):
        for cmd, args in (("add", ["--path", "../library"]), ("update", ["-p", "library"]),
                          ("remove", ["library"])):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.invoke("--offline", cmd, *args),
                                 ["cargo", "--offline", cmd, *args])
        self.assertEqual(self.invoke("--offline", "rm", "library"),
                         ["cargo-rustle", "rustle", "--offline", "rm", "library"])

    def test_directory_error_status(self):
        missing = str(self.shim.parent / "absent")
        for code, args in (
            (1, ["-C"]), (1, ["-C", "--offline"]), (1, ["-C.", "-Z"]),
            (1, ["-Zunstable-options", "-C.", "-C=.", "run"]),
            (101, ["-C.", "-Zscript", "./tool", "-Zunstable-options"]),
            (101, ["-C.", "-Zscript", "tool.rs", "-Zunstable-options"]),
            (101, ["-C", ".", "run", "--", "-Zunstable-options"]),
            (101, ["-C", missing, "-Zunstable-options", "metadata"]),
            (101, ["-C", str(self.shim), "-Zunstable-options", "locate-project"]),
        ):
            with self.subTest(args=args):
                result = subprocess.run([self.shim, *args], capture_output=True, text=True)
                self.assertEqual(result.returncode, code)
                self.assertNotIn(missing, result.stderr)
                self.assertFalse(result.stdout)

    def test_unrecognized_names_go_only_to_rustle(self):
        for name in ("tool", "ci.test"):
            self.assertEqual(self.invoke("-Zscript", name, "--help"),
                             ["cargo-rustle", "rustle", "-Zscript", name, "--help"])
        self.assertEqual(self.invoke("--offline", "unknown"),
                         ["cargo-rustle", "rustle", "--offline", "unknown"])
        self.assertEqual(self.invoke("ci-run", "--locked", "--", "--frozen"),
                         ["cargo-rustle", "rustle", "ci-run", "--locked", "--", "--frozen"])

    def test_no_fallback(self):
        for args in (("--config",), ("--unknown", "build"),
                     ("ci..test",), ("ci.-test",), ("-Zscript", "./Cargo.toml"),
                     ("tool.rs",),
                     ("-Z",), ("-Z", "unknown", "run"), ("-Zbuild-std-other", "check")):
            result = subprocess.run([self.shim, *args], capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(result.stdout)

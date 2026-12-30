"""Run a real nextest process and require Rustle-generated test binaries."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest

from test_hosted import CLI, NIGHTLY, PLUGIN, ROOT


class NextestRouting(unittest.TestCase):
    def test_cargo_globals(self):
        route = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["cargo_globals"]
        for raw, expected in (
            ("--offline -q nextest list --lib -- -q", "nextest list --offline --cargo-quiet --lib -- -q"),
            ("--locked -vv nextest -P run --manifest-path list r --verbose",
             "nextest -P run --manifest-path list r --locked --cargo-verbose --cargo-verbose --verbose"),
            ("--config build.jobs=2 nextest run --config=build.jobs=1",
             "nextest run --config build.jobs=2 --config=build.jobs=1"),
            ("nextest -v run -- -q", "nextest -v run -- -q"),
            ("--config -v nextest list", "--config -v nextest list"),
            ("--color -q nextest run", "--color -q nextest run"),
            ("--config=-v -q nextest list", "nextest list --config=-v --cargo-quiet"),
            ("--color=-q -v nextest r", "nextest r --color=-q --cargo-verbose"),
            ("--offline nextest --manifest-path -- list", "--offline nextest --manifest-path -- list"),
            ("--offline nextest -P -v run", "--offline nextest -P -v run"),
            ("--locked nextest --manifest-path - list", "nextest --manifest-path - list --locked"),
            ("--offline nextest -P=-q list", "nextest -P=-q list --offline"),
            ("--offline nextest -- run", "--offline nextest -- run"),
        ):
            args = raw.split()
            route(args)
            self.assertEqual(args, expected.split())


@unittest.skipUnless(CLI.is_file() and PLUGIN.is_file(), "build CLI and backend first")
class NextestCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cwd = self.root / "workspace"
        member = self.cwd / "member"
        (member / "src").mkdir(parents=True)
        (self.cwd / "Cargo.toml").write_text(
            '[workspace]\nmembers=["member"]\nresolver="2"\n'
            '[profile.fast]\ninherits="dev"\npanic="abort"\nopt-level=1\n'
            '[profile.fast.build-override]\ndebug-assertions=false\n'
            '[profile.with-lto]\ninherits="fast"\nlto="thin"\n')
        (member / "Cargo.toml").write_text(
            '[package]\nname="runner"\nversion="0.1.0"\nedition="2021"\n')
        (member / "build.rs").write_text('''
fn main() {
    assert!(!cfg!(debug_assertions), "ignored build override");
    assert!(std::env::var_os("CARGO_BUILD_BUILD_DIR").is_none(), "leaked outer build lock");
    println!("cargo::rustc-env=TARGET_PANIC={}", std::env::var("CARGO_CFG_PANIC").unwrap());
    println!("cargo::rustc-env=TARGET_OPT={}", std::env::var("OPT_LEVEL").unwrap());
}
''')
        (member / "src/lib.rs").write_text('''
#[test] fn selected_profile() {
    assert_eq!(env!("TARGET_OPT"), "1");
    assert_eq!(env!("TARGET_PANIC") == "abort", cfg!(panic = "abort"));
}
#[test] #[should_panic] fn expected_panic() { panic!("expected"); }
#[test] fn excluded() { panic!("deliberate failure"); }
''')
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_", "CARGO_PROFILE_", "NEXTEST_"))
                    and k not in ("CARGO_TARGET_DIR", "RUSTFLAGS", "RUSTDOCFLAGS", "RUSTDOC",
                                  "CARGO_ENCODED_RUSTFLAGS", "CARGO_ENCODED_RUSTDOCFLAGS")}
        self.env.update(PATH=str(ROOT / "bin") + os.pathsep + self.env["PATH"],
                        RUSTLE_BACKEND=str(PLUGIN.resolve()), RUSTLE_ENGINE="cranelift",
                        RUSTLE_TRACE="1", CARGO_TERM_COLOR="never", CARGO_ALIAS_NEXTEST="check")
        for name in ("RUSTLE_CLIF_BACKEND", "RUSTLE_SYSROOT", "RUSTLE_MIR_ADAPTER"):
            if os.getenv(name):
                self.env[name] = str(Path(os.environ[name]).resolve())

    def invoke(self, python, *args, cargo_flags=(), **env):
        return subprocess.run(["cargo", NIGHTLY, "rustle", *cargo_flags, "nextest", *args], cwd=self.cwd,
                              env={**self.env, "RUSTLE_PYTHON": python, **env},
                              capture_output=True, text=True, timeout=90)

    def test_unsupported_subcommands_and_prebuilt_binaries(self):
        for item in ("0", "1"):
            for args, reason in (
                (("archive",), "nextest run"),
                (("--profile", "run", "archive"), "nextest run"),
                (("--config-file", "list", "archive"), "nextest run"),
                (("-vP", "r", "archive"), "nextest run"),
                (("--color=never", "r", "--archive-file=other.tar.zst"), "reuse options"),
                (("list", "--archive-file=other.tar.zst"), "reuse options"),
                (("list", "--binaries-metadata", "other.json"), "reuse options"),
                (("list", "--cargo-metadata=other.json"), "reuse options"),
                (("run", "--archive-file=other.tar.zst"), "reuse options"),
                (("run", "--target=aarch64-unknown-linux-gnu", "--archive-file=other.tar.zst"), "reuse options"),
                (("run", "--target", "riscv64gc-unknown-linux-gnu", "--binaries-metadata=other.json"),
                 "reuse options"),
                (("run", "--binaries-metadata", "other.json"), "reuse options"),
                (("run", "--cargo-metadata=other.json"), "reuse options"),
                (("run", "--target-dir-remap", "other"), "reuse options"),
                (("run", "--config", 'build.rustc-wrapper="other"'), "inline --config"),
            ):
                with self.subTest(python=item, option=args):
                    fail = self.invoke(item, *args)
                    self.assertNotEqual(fail.returncode, 0)
                    self.assertTrue(reason in fail.stderr)
            fail = self.invoke(item, "run", RUSTLE_ENGINE="direct")
            self.assertNotEqual(fail.returncode, 0)
            self.assertTrue("RUSTLE_ENGINE=cranelift" in fail.stderr)
        self.assertFalse((self.cwd / "target").exists())

    def require_clif(self):
        if not self.env.get("RUSTLE_MIR_ADAPTER") and not shutil.which("rustle-mir-adapter"):
            self.skipTest("build the MIR adapter")
        if "RUSTLE_CLIF_BACKEND" not in self.env:
            path = Path(subprocess.check_output(["rustc", NIGHTLY, "--print", "sysroot"],
                                                text=True, timeout=30).strip())
            if not list(path.glob("lib/rustlib/*/codegen-backends/librustc_codegen_cranelift*.so")):
                self.skipTest("install the matching Cranelift component")

    @unittest.skipUnless(shutil.which("cargo-nextest"), "install cargo-nextest")
    def test_release_lto_with_explicit_rustflags(self):
        self.require_clif()
        backend = self.env.get("RUSTLE_CLIF_BACKEND", "cranelift")
        version = subprocess.check_output(["rustc", NIGHTLY, f"-Zcodegen-backend={backend}", "-vV"],
                                          env=self.env, text=True)
        if "(rustle-rlib-lto-v1)" not in version.split():
            self.skipTest("stage a backend with deferred rlib LTO")
        with (self.cwd / "Cargo.toml").open("a") as cargo:
            cargo.write('[profile.release]\nopt-level=1\nlto="thin"\n')
        member = self.cwd / "member"
        with (member / "src/lib.rs").open("a") as lib:
            lib.write('pub fn answer() -> u32 { 42 }\n')
        (member / "tests").mkdir()
        (member / "tests/external.rs").write_text(
            '#[test] fn external() { assert_eq!(runner::answer(), 42); }')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke(item, "run", "--offline", "--release", "--", "--skip", "excluded",
                                     RUSTFLAGS="-Clto=thin")
                self.assertEqual(result.returncode, 0, "nextest failed" if os.getenv("CI") else result.stderr)
                self.assertIn("3 passed", result.stderr)
                self.assertIn("1 skipped", result.stderr)

    @unittest.skipUnless(shutil.which("cargo-nextest"), "install cargo-nextest")
    def test_help_and_version_without_workspace(self):
        self.cwd = self.root
        for item in ("0", "1"):
            for args in (("--version",), ("--help",), ("list", "--help"), ("run", "-h")):
                with self.subTest(python=item, args=args):
                    result = self.invoke(item, *args, RUSTLE_BACKEND="missing")
                    self.assertEqual(result.returncode, 0)
                    self.assertIn("cargo-nextest" if args[0] == "--version" else "cargo nextest", result.stdout)
        self.assertFalse((self.cwd / "target").exists())

    @unittest.skipUnless(shutil.which("cargo-nextest"), "install cargo-nextest")
    def test_list_isolated_test_binaries(self):
        self.require_clif()
        for item in ("0", "1"):
            with self.subTest(python=item):
                out = self.cwd / f"list-{item}"
                result = self.invoke(item, "list", "--offline", "--workspace", "--lib",
                                     "--target-dir", out.name, "--cargo-profile=fast", "--message-format=json")
                self.assertEqual(result.returncode, 0, "nextest list failed" if os.getenv("CI") else result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["test-count"], 3)
                self.assertEqual(set(report["rust-suites"]["runner"]["testcases"]),
                                 {"selected_profile", "expected_panic", "excluded"})
                self.assertTrue(Path(report["rust-build-meta"]["target-directory"]).is_relative_to(out / "rustle"))
                traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
                          if line.startswith("rustle: {")]
                self.assertTrue(traces and all(t["backend"] == "cranelift" and not t["llvm"] for t in traces))

                options = ["--manifest-path", "Cargo.toml", "-P", "default", "--color=never"]
                flags = ["--lib", "--target-dir", out.name, "--cargo-profile=fast"]
                listed = self.invoke(item, *options, "list", *flags, "--message-format=json",
                                     cargo_flags=("--offline", "-q"))
                self.assertEqual(listed.returncode, 0)
                self.assertEqual(json.loads(listed.stdout)["test-count"], 3)
                ran = self.invoke(item, *options, "r", *flags, "selected_profile",
                                  cargo_flags=("--offline", "--locked", "--verbose"))
                self.assertEqual(ran.returncode, 0)
                self.assertIn("1 passed", ran.stderr)

    @unittest.skipUnless(shutil.which("cargo-nextest"), "install cargo-nextest")
    def test_run_filters_profiles_and_failure(self):
        self.require_clif()
        # Resolve both relative paths from a caller outside the workspace.
        self.cwd = self.root / "caller"
        self.cwd.mkdir()
        (self.cwd / "runner.toml").write_text('[profile.default]\nretries=0\n')
        self.env["CARGO_TARGET_DIR"] = "ignored"
        for item in ("0", "1"):
            with self.subTest(python=item):
                out = self.cwd / f"out-{item}"
                args = ["run", "--offline", "--workspace", "--lib", "--target-dir", out.name,
                        "--manifest-path", "../workspace/Cargo.toml", "--config-file", "runner.toml",
                        "--config=build.jobs=1", "--profile", "default", "--cargo-profile=fast"]
                passed = self.invoke(item, *args, "--", "--skip", "excluded")
                self.assertEqual(passed.returncode, 0, "nextest failed" if os.getenv("CI") else passed.stderr)
                self.assertTrue("2 passed" in passed.stderr and "1 skipped" in passed.stderr)
                self.assertTrue((out / "rustle").is_dir())
                self.assertFalse((self.cwd / "ignored" / "rustle").exists())
                self.assertTrue("rustle-clif: host" in passed.stderr)
                traces = [json.loads(line[8:]) for line in passed.stderr.splitlines()
                          if line.startswith("rustle: {")]
                self.assertTrue(traces and all(t["backend"] == "cranelift" and not t["llvm"]
                                                for t in traces))
                self.assertTrue(any(t["cranelift_items"] for t in traces))
                failed = self.invoke(item, *args, "excluded")
                self.assertNotEqual(failed.returncode, 0)
                self.assertTrue("1 failed" in failed.stderr)
                for env, reason in (
                    ({"RUSTFLAGS": "-Zsanitizer=address"}, "Cranelift does not support"),
                    ({"CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER": "cc"}, "conflicting backend or linker"),
                ):
                    bad = self.invoke(item, *args, "--no-run", **env)
                    self.assertNotEqual(bad.returncode, 0)
                    self.assertTrue(reason in bad.stderr)
                backend = self.env.get("RUSTLE_CLIF_BACKEND", "cranelift")
                version = subprocess.check_output(["rustc", NIGHTLY, f"-Zcodegen-backend={backend}", "-vV"],
                                                  env=self.env, text=True)
                if "(rustle-lto-inc-v1)" in version.split():
                    lto = self.invoke(item, *args[:-1], "--cargo-profile=with-lto", "--", "--skip", "excluded")
                    self.assertEqual(lto.returncode, 0)
                    self.assertTrue("2 passed" in lto.stderr and "1 skipped" in lto.stderr)
                    continue
                lto = self.invoke(item, *args[:-1], "--cargo-profile=with-lto", "--no-run")
                self.assertNotEqual(lto.returncode, 0)
                self.assertTrue("Cranelift does not support" in lto.stderr or
                                "CLIF LTO does not support incremental" in lto.stderr or
                                "conflicting backend or linker" in lto.stderr)

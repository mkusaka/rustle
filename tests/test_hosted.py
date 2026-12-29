"""Cargo defaults for ordinary hosted packages, libtest and doctests."""
import json
import mmap
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "crates/cli/target/release/cargo-rustle"
PLUGIN = Path(os.getenv("RUSTLE_BACKEND", ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so"))
NIGHTLY = "+nightly-2026-11-13"
LIB = """
/// Update an existing allocation.
///
/// ```
/// assert_eq!(plain::answer(&mut vec![]), 42);
/// ```
pub fn answer(bytes: &mut Vec<u8>) -> u8 {
    bytes.extend_from_slice(&[39, 2]);
    let first = &mut bytes[0];
    *first += 1;
    let sum: u8 = bytes.iter().sum();
    *Box::new(sum)
}

#[cfg(test)]
mod tests {
    #[test]
    fn ordinary() { assert_eq!(super::answer(&mut vec![]), 42); }
    #[test]
    #[should_panic(expected = "intentional")]
    fn unwind() { panic!("intentional"); }
    #[test]
    #[ignore]
    fn ignored_failure() { panic!("ignored"); }
}
"""
BIN = """
fn main() {
    let arg = std::env::args().nth(1).unwrap_or_default();
    println!("{} {}", plain::answer(&mut Vec::new()), arg);
}
"""


def has_llvm_backend():
    if not PLUGIN.is_file() or not PLUGIN.stat().st_size:
        return False
    with PLUGIN.open("rb") as plugin, mmap.mmap(plugin.fileno(), 0, access=mmap.ACCESS_READ) as image:
        return image.find(b"RUSTLE_LLVM_V1\0\0") != -1


requires_llvm = unittest.skipUnless(has_llvm_backend(), "build the backend with --features llvm")


@unittest.skipUnless(CLI.is_file() and PLUGIN.is_file(), "build CLI and backend first")
class Hosted(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for folder in ("src", "tests", "examples"):
            (self.root / folder).mkdir()
        (self.root / "Cargo.toml").write_text('[package]\nname="plain"\nversion="0.0.0"\nedition="2021"\n')
        (self.root / "src/main.rs").write_text(BIN)
        (self.root / "src/lib.rs").write_text(LIB)
        (self.root / "examples/demo.rs").write_text('fn main() { println!("demo"); }')
        (self.root / "tests/integration.rs").write_text(
            '#[test] fn public_api() { assert_eq!(plain::answer(&mut vec![]),42); }')
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_"))
                    and k not in ("CARGO_TARGET_DIR", "CARGO_ENCODED_RUSTFLAGS", "RUSTFLAGS")}
        self.env.update(PATH=str(ROOT / "bin") + os.pathsep + os.environ["PATH"],
                        RUSTLE_BACKEND=str(PLUGIN.absolute()), RUSTLE_TRACE="1")
        if os.getenv("RUSTLE_MIR_ADAPTER"):
            self.env["RUSTLE_MIR_ADAPTER"] = os.environ["RUSTLE_MIR_ADAPTER"]

    def invoke(self, command, *args, expected=0, reference=False, stdin=None, **overrides):
        cmd = ["cargo", NIGHTLY]
        if not reference:
            cmd.append("rustle")
        result = subprocess.run([*cmd, command, "--offline", *args], cwd=self.root, input=stdin,
                                env={**self.env, **overrides}, timeout=90,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, expected, "unexpected Cargo status"
                         if os.getenv("CI") else result.stderr)
        return result

    def test_run_and_fresh(self):
        args = ["run", "--", "--release"]
        reference = self.invoke(*args, reference=True)
        result = self.invoke(*args)
        self.assertEqual(result.stdout, reference.stdout)
        self.assertEqual(result.stdout, "42 --release\n")
        self.assertIn("Cranelift target, host and doctest codegen", result.stderr)
        traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
                  if line.startswith("rustle: {")]
        self.assertTrue(any(t["hosted"] and not t["llvm"] and t["backend"] == "cranelift" for t in traces))
        self.assertIn("Cranelift target, host and doctest codegen", self.invoke(*args).stderr)
        self.assertEqual(self.invoke("run", "--release", "--example", "demo").stdout, "demo\n")

    @requires_llvm
    def test_config_overrides_reach_cargo_metadata(self):
        (self.root / ".cargo").mkdir()
        (self.root / ".cargo/config.toml").write_text(
            '[build]\ntarget-dir="configured"\nrustflags=["--cfg","discovered"]\n')
        (self.root / "extra.toml").write_text(
            '[build]\ntarget-dir="overlay"\nrustflags=["--cfg","extra"]\n')
        (self.root / "src/main.rs").write_text(
            '#[cfg(not(all(discovered, extra)))] compile_error!("missing rustflags");\n'
            'fn main(){println!("{}",std::env::args().nth(1).unwrap());}')
        result = self.invoke("r", "--config=extra.toml", "--config", 'build.target-dir="chosen dir"',
                             "--", "--config=app-argument", RUSTLE_ENGINE="hosted")
        self.assertEqual(result.stdout.strip(), "--config=app-argument")
        self.assertTrue((self.root / "chosen dir/rustle").is_dir())
        self.assertFalse((self.root / "configured/rustle").exists())

    def test_libtest(self):
        self.invoke("test", "--no-run")
        result = self.invoke("test")
        self.assertIn("tests::ordinary ... ok", result.stdout)
        self.assertIn("tests::unwind", result.stdout)
        self.assertIn("1 ignored", result.stdout)
        self.assertIn("public_api ... ok", result.stdout)
        self.assertIn("src/lib.rs - answer", result.stdout)
        self.invoke("test", "--lib", "--", "--ignored", expected=101)
        filtered = self.invoke("test", "--test", "integration", "--", "--list")
        self.assertIn("public_api: test", filtered.stdout)

    def test_member_run_and_integration_share_current_binary(self):
        workspace = self.root
        self.root = workspace / "member"
        self.root.mkdir()
        for name in ("src", "tests", "examples", "Cargo.toml"):
            (workspace / name).rename(self.root / name)
        (workspace / "Cargo.toml").write_text(
            '[workspace]\nmembers=["member"]\nresolver="2"\n[workspace.package]\nedition="2021"\n')
        (self.root / "Cargo.toml").write_text(
            '[package]\nname="plain"\nversion="0.0.0"\nedition.workspace=true\n')
        (self.root / "tests/integration.rs").write_text("""
#[test]
fn current_binary() {
    let result = std::process::Command::new(env!("CARGO_BIN_EXE_plain"))
        .arg("check").output().unwrap();
    assert!(result.status.success());
    assert_eq!(result.stdout, std::env::var("EXPECTED").unwrap().as_bytes());
}
""")

        def binary(command, *args, **env):
            result = self.invoke(command, "--message-format=json", *args, **env)
            units = [json.loads(line) for line in result.stdout.splitlines()
                     if line.startswith('{"reason":"compiler-artifact"')]
            return next(u for u in units if u["target"]["kind"] == ["bin"])

        for text in ("first", "second"):
            (self.root / "src/main.rs").write_text(BIN.replace('"{} {}"', f'"{text} {{}} {{}}"'))
            built = binary("run")
            self.assertFalse(built["fresh"])
            checked = binary("test", "--test", "integration", EXPECTED=f"{text} 42 check\n")
            self.assertTrue(checked["fresh"])
            self.assertTrue(built["executable"] == checked["executable"])
            self.assertTrue(Path(checked["executable"]).is_relative_to(workspace / "target/rustle"))

    @requires_llvm
    def test_forced_compatibility(self):
        for fallback in ("0", "1"):
            options = dict(RUSTLE_PYTHON=fallback, RUSTLE_ENGINE="hosted")
            result = self.invoke("build", "--message-format=json", **options)
            self.assertTrue(any(line.get("executable") for line in map(json.loads, result.stdout.splitlines())))
            self.invoke("test", "--lib", "--release", **options)
            self.invoke("test", "--doc", **options)

    @unittest.skipUnless(os.getenv("RUSTLE_MIR_ADAPTER"), "build the current direct adapter")
    def test_strict_isolation(self):
        for fallback in ("0", "1"):
            self.invoke("test", "--lib", RUSTLE_ENGINE="direct", RUSTLE_PYTHON=fallback,
                        expected=101)

    def mixed_example(self):
        (self.root / "Cargo.toml").unlink()
        self.root = self.root / "mixed"
        shutil.copytree(ROOT / "examples/hosted", self.root,
                        ignore=shutil.ignore_patterns("target"))

    @requires_llvm
    @unittest.skipUnless(os.getenv("RUSTLE_MIR_ADAPTER"), "build the current direct adapter")
    def test_hosted_lto(self):
        self.mixed_example()
        # A downstream LLVM LTO link needs bitcode from the library as well.
        lto = self.invoke("run", "--release", "--locked", "--", "32", stdin="Rustle\n",
                          RUSTLE_ENGINE="hosted", CARGO_PROFILE_RELEASE_LTO="true")
        self.assertEqual(lto.stdout, "rUSTLE\n")
        traces = [json.loads(line[8:]) for line in lto.stderr.splitlines()
                  if line.startswith("rustle: {")]
        self.assertTrue(traces)
        self.assertTrue(all(t["hosted"] and t["llvm"] and not t["rattle_functions"] for t in traces))

    @unittest.skipUnless(os.getenv("RUSTLE_MIR_ADAPTER"), "build the current direct adapter")
    def test_mixed_library_and_libtest(self):
        self.mixed_example()

        def quick(result):
            traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
                      if line.startswith("rustle: {")]
            self.assertTrue(all(t["hosted"] and not t["llvm"] and t["backend"] == "cranelift" for t in traces))
            return [t for t in traces if t["rattle_functions"]]

        args = ["run", "--locked", "--", "32"]
        oracle = self.invoke(*args, reference=True, stdin="Hello\n")
        mixed = self.invoke(*args, stdin="Hello\n")
        self.assertEqual(mixed.stdout, oracle.stdout)
        self.assertEqual(mixed.stdout, "hELLO\n")
        self.assertEqual(mixed.stderr.count("Cranelift target, host and doctest codegen"), 1)
        self.assertTrue(any(t["rattle_functions"] >= 2 for t in quick(mixed)))
        tests = self.invoke("test", "--locked")
        # Both the test executable for src/lib.rs and the regular rlib
        # must contain Quick code, including the byte match.
        self.assertGreaterEqual(len(quick(tests)), 2)
        self.assertIn("tests::all_values ... ok", tests.stdout)
        self.assertIn("filters_binary_input ... ok", tests.stdout)
        self.assertIn("src/lib.rs - apply", tests.stdout)
        optimized = self.invoke("run", "--release", "--locked", "--", "32", stdin="Rustle\n")
        self.assertEqual(optimized.stdout, "rUSTLE\n")
        self.assertTrue(any(t["rattle_functions"] >= 2 for t in quick(optimized)))
        # The nightly preview lacks Rustle's native LTO extension. A request
        # for LTO must fail here even if the plugin also includes LLVM.
        lto = self.invoke("run", "--release", "--locked", "--", "32", stdin="Rustle\n",
                          CARGO_PROFILE_RELEASE_LTO="true", expected=101)
        self.assertIn("Cranelift does not support `linker-plugin-lto`", lto.stderr)
        self.assertNotIn('"llvm":true', lto.stderr)
        # Hyphenated binary names require non-shell environment keys.
        python_tests = self.invoke("test", "--test", "stdio", "--locked", RUSTLE_PYTHON="1")
        self.assertIn("filters_binary_input ... ok", python_tests.stdout)
        self.invoke("run", "--locked", RUSTLE_ENGINE="direct", expected=101)
        self.assertEqual(self.invoke(*args, stdin="Rustle\n").stdout, "rUSTLE\n")
        bare = self.root.parent / "bare"
        shutil.copytree(ROOT / "examples/ohm", bare, ignore=shutil.ignore_patterns("target"))
        self.root = bare
        compiled = self.invoke("run", "--locked", expected=42, RUSTLE_ENGINE="direct")
        self.assertNotIn("hosted compatibility", compiled.stderr)
        self.assertIn('"direct_mir":true', compiled.stderr)

    def test_unqualified_default_and_explicit_toolchains(self):
        # Use a private rustup home to simulate a different default Cargo.
        # Never rewrite user settings or install a compiler from a test.
        pair = {}
        for name in (NIGHTLY[1:], "ohm"):
            try:
                found = subprocess.run(["rustup", "which", "--toolchain", name, "rustc"],
                                       capture_output=True, text=True, timeout=10)
            except FileNotFoundError:
                self.skipTest("rustup required")
            if found.returncode:
                self.skipTest("requires nightly and Ohm toolchains")
            pair[name] = Path(found.stdout.strip()).parents[1]
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "toolchains").mkdir()
            for name, path in pair.items():
                if name != "ohm":
                    name += "-x86_64-unknown-linux-gnu"
                (home / "toolchains" / name).symlink_to(path, target_is_directory=True)
            (home / "settings.toml").write_text(
                'version = "12"\ndefault_toolchain = "ohm"\nprofile = "minimal"\n[overrides]\n')
            env = dict(self.env, RUSTUP_HOME=folder)
            for key in ("RUSTUP_TOOLCHAIN", "RUSTUP_TOOLCHAIN_SOURCE"):
                env.pop(key, None)

            def rustup_cargo(*args, **options):
                return subprocess.run(["cargo", *args], cwd=self.root,
                                      env={**env, **options}, timeout=60,
                                      capture_output=True, text=True)

            check = rustup_cargo("-V")
            if "(ohm-" not in check.stdout:
                self.skipTest("requires cargo from rustup on PATH")
            # Some native probes launch tools by name. They must see the
            # selected compilers while Cargo remains the Ohm proxy.
            (self.root / "build.rs").write_text("""
use std::{env, ffi::OsStr, process::Command};
fn version(tool: impl AsRef<OsStr>) -> Vec<u8> {
    let output = Command::new(tool).arg("-V").output().unwrap();
    assert!(output.status.success());
    output.stdout
}
fn main() {
    for (name, key) in [("rustc", "RUSTC"), ("rustdoc", "RUSTDOC")] {
        assert_eq!(version(name), version(env::var_os(key).unwrap()));
    }
    assert!(String::from_utf8_lossy(&version("cargo")).contains("(ohm-"));
}
""")
            for fallback in ("0", "1"):
                with self.subTest(python=fallback):
                    options = {"RUSTLE_PYTHON": fallback}
                    result = rustup_cargo("rustle", "run", "--offline", "--", "default", **options)
                    if "backend/compiler mismatch" in result.stderr:
                        # Old rustup releases cannot distinguish explicit choices.
                        proxy = self.root / "cargo-sourcecheck"
                        proxy.write_text('#!/bin/sh\necho "$RUSTUP_TOOLCHAIN_SOURCE"\n')
                        proxy.chmod(0o700)
                        source = rustup_cargo("sourcecheck", PATH=folder + os.pathsep +
                                              str(self.root) + os.pathsep + env["PATH"])
                        if source.stdout.strip() != "default":
                            self.skipTest("requires rustup toolchain origin reporting")
                    self.assertEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, "42 default\n")
                    tests = rustup_cargo("rustle", "test", "--offline", "--lib", **options)
                    self.assertEqual(tests.returncode, 0)
                    self.assertIn("2 passed", tests.stdout)
                    forced = rustup_cargo("+ohm", "rustle", "run", "--offline", **options)
                    self.assertNotEqual(forced.returncode, 0)
                    self.assertIn("backend/compiler mismatch", forced.stderr)

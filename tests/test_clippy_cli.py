"""Check the direct Cargo Clippy launcher and the nested workspace driver."""
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

from test_hosted import CLI, NIGHTLY, PLUGIN, ROOT

SCRIPT = ROOT / "bin/rustle-cli.py"
MODULE = runpy.run_path(str(SCRIPT))


class ClippyCLI(unittest.TestCase):
    def test_clippy_query_boundaries(self):
        query = MODULE["clippy_query"]
        split = MODULE["split_arguments"]
        for args, expected in (
                (["--fix", "--help"], ["--help"]),
                (["--offline", "-V"], ["-V"]),
                (["-h"], ["-h"]),
                (["--explain", "bool_comparison"], ["--explain", "bool_comparison"]),
                (["--explain=bool_comparison"], []),
                (["--", "--version"], []),
                (["--", "--explain", "lint"], [])):
            self.assertEqual(query(split("clippy", args)[0]), expected)

    def test_require_matching_sibling_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(RUSTLE_REAL_RUSTC=str(root / "rustc"), RUSTLE_CLIF_BACKEND="cranelift")
            tools = MODULE["clippy_tools"]
            with self.assertRaisesRegex(MODULE["Error"], "does not ship"):
                tools(env, "key")
            env["RUSTLE_RUSTC_PROXY"] = "rustc"
            with self.assertRaisesRegex(MODULE["Error"], "install the clippy component"):
                tools(env, "key")
            for name in ("rustc", "cargo-clippy", "clippy-driver"):
                tool = root / name
                tool.write_text("#!/bin/sh\necho " + name + "\n")
                tool.chmod(0o755)
            with self.assertRaisesRegex(MODULE["Error"], "versions differ"):
                tools(env, "key")
            self.assertNotIn("RUSTLE_CLIPPY_DRIVER", env)

    def test_staged_driver_must_match_before_execution(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            (root / "lib/rustlib").mkdir(parents=True)
            env = dict(RUSTLE_REAL_RUSTC=str(root / "bin/rustc"), RUSTLE_CLIF_BACKEND="cranelift")
            digest = {}
            for name in ("rustc", "cargo-clippy", "clippy-driver"):
                tool = root / "bin" / name
                tool.write_text("#!/bin/sh\necho 'Cranelift version: fixture'\n")
                tool.chmod(0o755)
                digest[name] = MODULE["sha256"](tool)
            manifest = root / "lib/rustlib/rustle-clippy.json"
            manifest.write_text(json.dumps(digest))
            link = root / "bundle/bin/rustc"
            link.parent.mkdir(parents=True)
            link.symlink_to(root / "bin/rustc")
            env["RUSTLE_REAL_RUSTC"] = str(link)
            cmd, _ = MODULE["clippy_tools"](env, "key")
            self.assertEqual(cmd, str(root / "bin/cargo-clippy"))
            marker = root / "ran"
            env["MARKER"] = str(marker)
            (root / "bin/clippy-driver").write_text('#!/bin/sh\n: > "$MARKER"\n')
            with self.assertRaisesRegex(MODULE["Error"], "digest mismatch"):
                MODULE["clippy_tools"](env, "key")
            self.assertFalse(marker.exists())

    @unittest.skipUnless(CLI.is_file() and PLUGIN.is_file(), "build CLI and backend first")
    def test_clippy_checks_workspace_with_host_dependencies(self):
        toolchain = Path(subprocess.check_output(["rustc", NIGHTLY, "--print", "sysroot"], text=True).strip())
        if not (toolchain / "bin/clippy-driver").is_file():
            self.skipTest("install clippy for the pinned nightly")
        if not list(toolchain.glob("lib/rustlib/*/codegen-backends/librustc_codegen_cranelift*.so")):
            self.skipTest("install rustc-codegen-cranelift-preview")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "with spaces"
            (root / "src").mkdir(parents=True)
            (root / "maker/src").mkdir(parents=True)
            (root / "Cargo.toml").write_text(
                '[package]\nname="probe"\nversion="0.1.0"\nedition="2024"\n'
                '[dependencies]\nmaker={path="maker"}\n')
            (root / "maker/Cargo.toml").write_text(
                '[package]\nname="maker"\nversion="0.1.0"\nedition="2021"\n[lib]\nproc-macro=true\n')
            (root / "maker/src/lib.rs").write_text(
                'extern crate proc_macro;\nuse proc_macro::TokenStream;\n'
                '#[proc_macro] pub fn flag(_:TokenStream)->TokenStream { "true".parse().unwrap() }\n')
            (root / "build.rs").write_text(
                'fn main() { assert!(std::env::var_os("CARGO_BUILD_BUILD_DIR").is_none()); '
                'println!("cargo::rustc-env=PROBE=enabled"); }\n')
            source = root / "src/lib.rs"
            valid = 'pub fn flag() -> bool { maker::flag!() && env!("PROBE") == "enabled" }\n'
            env = {k: v for k, v in os.environ.items() if not k.startswith(
                ("RUSTC", "RUSTLE_", "CARGO_BUILD_", "CARGO_PROFILE_", "CARGO_ENCODED_"))
                and k not in ("CARGO_TARGET_DIR", "RUSTFLAGS")}
            env.update(RUSTLE_BACKEND=str(PLUGIN.resolve()), RUSTLE_CLIF_ONLY="1", RUSTLE_TRACE="1",
                       CARGO_ALIAS_CLIPPY="check", CARGO_TERM_COLOR="never",
                       CARGO=str(toolchain / "bin/cargo"), PATH=f"{toolchain}/bin:{env['PATH']}")
            (root / ".cargo").mkdir()
            (root / ".cargo/config.toml").write_text(
                '[alias]\nlint="clippy --offline --all-targets"\nrepair="lint --fix"\n')
            for entry in (CLI, SCRIPT):
                cmd = [entry, "rustle", "clippy", "--offline", "--all-targets", "--"]

                def run(*args):
                    return subprocess.run([*cmd, *args], cwd=root, env=env,
                                          capture_output=True, text=True, timeout=90)

                with self.subTest(entry=entry.name):
                    # The parent directory deliberately has no Cargo.toml.
                    version = subprocess.run([entry, "rustle", "clippy", "--version"], cwd=tmp,
                                             env=env, capture_output=True, text=True, timeout=90)
                    self.assertEqual(version.returncode, 0)
                    self.assertTrue(version.stdout.startswith("clippy "))
                    rejected = run("-Zcodegen-backend=llvm")
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertTrue("conflicting backend" in rejected.stderr)
                    source.write_text(valid + "pub fn lint(b: bool) -> bool { b == true }\n")
                    for args in (["repair"], ["lint", "--fix"]):
                        blocked = subprocess.run([entry, "rustle", *args, "--allow-no-vcs"], cwd=root,
                                                 env=env, capture_output=True, text=True, timeout=90)
                        self.assertNotEqual(blocked.returncode, 0)
                        self.assertIn("clippy --fix directly", blocked.stderr)
                        self.assertIn("== true", source.read_text())
                    denied = subprocess.run([entry, "rustle", "lint", "--", "-D", "clippy::bool_comparison"],
                                            cwd=root, env=env, capture_output=True, text=True, timeout=90)
                    self.assertNotEqual(denied.returncode, 0)
                    self.assertTrue("clippy::bool" in denied.stderr)
                    source.write_text(valid)
                    checked = run("-D", "clippy::bool_comparison")
                    self.assertEqual(checked.returncode, 0)
                    source.write_text(valid + "pub fn lint(b: bool) -> bool { b == true }\n")
                    logs = root / entry.name
                    logs.mkdir()
                    fixed = subprocess.run(
                        [entry, "rustle", "clippy", "--offline", "--fix", "--allow-no-vcs",
                         "--lib", "--", "-W", "clippy::bool_comparison"],
                        cwd=root, env=dict(env, LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(logs / "loader"),
                                           CARGO_TARGET_DIR=str(logs / "target")),
                        capture_output=True, text=True, timeout=240)
                    self.assertEqual(fixed.returncode, 0, fixed.stderr)
                    self.assertNotIn("== true", source.read_text())
                    # A successful edit alone can hide a stock driver invocation.
                    verify = runpy.run_path(str(ROOT / "tools/verify-cranelift.py"))
                    verify["audit_loader"](logs, strict=False, stages={"loader": {
                        "clippy-driver": ("librustc_codegen_rustle", "librustc_codegen_cranelift", "libmaker-"),
                    }}, build_script="probe")


if __name__ == "__main__":
    unittest.main()

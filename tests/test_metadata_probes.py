"""Count actual metadata subprocesses during native Cargo command selection."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

from test_hosted import CLI, NIGHTLY, ROOT


@unittest.skipUnless(CLI.is_file(), "build native cargo-rustle first")
class MetadataProbes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.member = self.root / "app"
        (self.member / "src").mkdir(parents=True)
        (self.root / "Cargo.toml").write_text('[workspace]\nresolver="2"\nmembers=["app"]\n')
        (self.member / "Cargo.toml").write_text(
            '[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n')
        (self.member / "src/main.rs").write_text("fn main() {}\n")
        self.log = self.root / "probes"
        cargo = self.root / "trace-cargo"
        cargo.write_text("""#!/bin/sh
set -eu
[ "$1" = metadata ]
printf '%s\\n' "$*" >> "$PROBES"
exec cargo "$PIN" "$@"
""")
        cargo.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("RUSTLE_", "CARGO_", "RUSTC"))}
        self.env.update(RUSTLE_ENGINE="auto", RUSTLE_ROOT=str(ROOT), PROBES=str(self.log),
                        CARGO=str(cargo), PIN=NIGHTLY, CARGO_HOME=str(self.root / "home"))

    def probes(self, action, *args):
        self.log.write_text("")
        # Stop after target selection, before backend discovery and codegen.
        result = subprocess.run([CLI, "rustle", action, *args],
                                cwd=self.member, env={**self.env, "RUSTLE_MODE": "probe"},
                                capture_output=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"unknown RUSTLE_MODE", result.stderr)
        return self.log.read_text().splitlines()

    def test_artifact_permission_stays_before_argument_boundary(self):
        for args in (["-Z", "bindeps"], ["-Zbindeps"], ["-vZ=bindeps"]):
            with self.subTest(args=args):
                probe, = self.probes("build", *args)
                self.assertIn("-Zbindeps", probe)
        probe, = self.probes("build", "-Zscript", "-Zbindeps")
        self.assertIn("-Zscript", probe)
        self.assertIn("-Zbindeps", probe)
        probe, = self.probes("run", "--", "-Zbindeps", "-Zscript")
        self.assertNotIn("-Zbindeps", probe)
        self.assertNotIn("-Zscript", probe)

    def test_inline_manifest_permissions_reach_both_probes(self):
        (self.root / "Cargo.toml").write_text(
            '[workspace]\nresolver="2"\nmembers=["app"]\n'
            '[profile.dev]\nrustflags=["--cfg=probe"]\n'
            '[profile.release]\npanic="immediate-abort"\ncodegen-backend="llvm"\n')
        permissions = ["--config=unstable." + name + "=true" for name in
                       ("profile-rustflags", "panic-immediate-abort", "codegen-backend", "bindeps")]
        permissions[0] = "--config=unstable . profile-rustflags=true"
        first, second = self.probes("run", "-p", "app", *permissions, "--config=build.jobs=1")
        for permission in permissions:
            self.assertIn(permission, first)
            self.assertIn(permission, second)
        self.assertNotIn("build.jobs", first)
        self.assertIn("build.jobs", second)

    def test_forced_target_with_binary_pattern_needs_only_metadata(self):
        manifest = self.member / "Cargo.toml"
        manifest.write_text('cargo-features=["per-package-target"]\n' + manifest.read_text()
                            + 'forced-target="aarch64-unknown-linux-gnu"\n')
        # The trace wrapper has no sibling rustc. Keep this on the native launcher.
        self.env["RUSTLE_TOOLCHAIN"] = NIGHTLY.removeprefix("+")
        probe, = self.probes("build", "-papp@0.1", "--bin=a*")
        self.assertIn("--no-deps", probe)

    def test_unsupported_target_stops_before_metadata(self):
        result = subprocess.run([CLI, "rustle", "build", "--target=unsupported"],
                                cwd=self.member, env=self.env, capture_output=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"unsupported target", result.stderr)
        self.assertFalse(self.log.exists())

    def test_nested_selection_reuses_metadata(self):
        for action in ("run", "build", "test"):
            with self.subTest(action=action):
                self.assertEqual(len(self.probes(action, "-p", "app")), 1)
        # Preserve Cargo's lexical manifest path for both discovery steps.
        probe, = self.probes("run", "-p", "app", "--manifest-path", "src/../Cargo.toml")
        self.assertIn("--manifest-path src/../Cargo.toml", probe)
        # No cache persists across calls, even after changing the manifest.
        with (self.member / "Cargo.toml").open("a") as f:
            f.write('[features]\nchanged=[]\n')
        self.assertEqual(len(self.probes("run", "--package=app")), 1)

    def test_distinct_metadata_arguments_are_not_merged(self):
        first, second = self.probes("run", "-p", "app", "--config", "build.jobs=1")
        self.assertNotIn("--config", first)
        self.assertIn("--config=build.jobs=1", second)
        # A directory override changes Cargo's resolved build directory,
        # even though the same manifest is used for target selection.
        override = 'build.build-dir="{workspace-root}/intermediate"'
        first, second = self.probes("run", "-p", "app", "--manifest-path", "src/../Cargo.toml",
                                    "--config", override)
        self.assertNotIn("--config", first)
        self.assertIn("--config=" + override, second)
        for probe in (first, second):
            self.assertIn("src/../Cargo.toml", probe)


if __name__ == "__main__":
    unittest.main()

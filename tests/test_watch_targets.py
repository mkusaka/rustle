"""Watch profile data for each selected triple with Cargo flag precedence."""
import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch


class WatchTargets(unittest.TestCase):
    def test_arm_host_and_explicit_targets(self):
        script = Path(__file__).resolve().parents[1] / "bin/rustle-cli.py"
        with patch.object(os, "uname", return_value=os.uname_result(("Linux", "", "", "", "aarch64"))):
            inputs = runpy.run_path(str(script))["profile_inputs"]
        metadata = {"packages": [{"manifest_path": "/workspace/a/Cargo.toml"}]}
        env = {"CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS": "-Cprofile-use=/x86",
               "CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS": "-C profile-use=arm",
               "CARGO_BUILD_RUSTFLAGS": "-Cprofile-sample-use=/other"}
        arm = Path("/workspace/a/arm")
        self.assertEqual(inputs(env, metadata), {arm})
        targets = ["host-tuple", "riscv64gc-unknown-linux-gnu"]
        self.assertEqual(inputs(env, metadata, targets), {arm, Path("/other")})
        env["RUSTFLAGS"] = "-Cprofile-use=/global"
        self.assertEqual(inputs(env, metadata, targets), {Path("/global")})
        env["CARGO_ENCODED_RUSTFLAGS"] = "-C\x1fprofile_use=/with space"
        self.assertEqual(inputs(env, metadata, targets), {Path("/with space")})

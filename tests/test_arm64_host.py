"""Check native ARM64 activation and Python wrapper policy on either host."""
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class ArmHost(unittest.TestCase):
    def test_native_flags_and_engine(self):
        with patch.object(os, "uname", return_value=os.uname_result(("Linux", "", "", "", "aarch64"))):
            cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        target = "aarch64-unknown-linux-gnu"
        self.assertEqual(cli["TARGET"], target)
        env = {"RUSTLE_CLIF_BACKEND": "plugin", "RUSTLE_BACKEND": "backend"}
        cli["native_defaults"](env)
        self.assertTrue(cli["clif_only"](env))
        for override in ({"RUSTLE_ENGINE": "rattle"}, {"RUSTLE_MODE": "daemon"},
                         {"RUSTLE_CLIF_ONLY": "0"}, {"RUSTLE_MIR_ADAPTER": "adapter"}):
            with self.assertRaises(cli["Error"]):
                cli["clif_only"](env | override)
        for rustdoc in (False, True):
            for explicit in (False, True):
                flags = ["--crate-name", "example"]
                if explicit:
                    flags.extend(["--target", target])
                cli["clif_flags"](flags, env.copy(), rustdoc=rustdoc)
                self.assertIn("-Clinker=gcc", flags)
                self.assertIn("-Clink-arg=-fuse-ld=bfd", flags)
                self.assertNotIn("-Clinker-features=-lld", flags)

    def test_cross_linkers_on_arm(self):
        with patch.object(os, "uname", return_value=os.uname_result(("Linux", "", "", "", "aarch64"))):
            cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        for target, gcc, disable_lld in (
                ("x86_64-unknown-linux-gnu", "x86_64-linux-gnu-gcc", True),
                ("riscv64gc-unknown-linux-gnu", "riscv64-linux-gnu-gcc", False)):
            for rustdoc in (True, False):
                env = {"RUSTLE_CLIF_BACKEND": "plugin", "RUSTLE_BACKEND": "backend"}
                cli["native_defaults"](env)
                args = ["--target=" + target]
                cli["clif_flags"](args, env, rustdoc=rustdoc)
                self.assertIn("-Clinker=" + gcc, args)
                self.assertEqual("-Clinker-features=-lld" in args, disable_lld)
                self.assertIn("-Clink-arg=-fuse-ld=bfd", args)
                self.assertTrue(cli["inline_config_allowed"](f"target.{target}.linker='{gcc}'"))
                self.assertFalse(cli["inline_config_allowed"](f"target.{target}.linker='gcc'"))

    def test_native_activation_without_adapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("host/bin/rustc", "host/bin/rustdoc", "host/bin/cargo",
                         "product/cargo-rustle", "product/librustc_codegen_rustle.so",
                         "product/sysroot/rustle-sysroot.json"):
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.touch(mode=0o755)
            script = """
set -eu
uname() { echo "Linux aarch64"; }
export RUSTLE_MIR_ADAPTER=stale
source "$1" "$2/host" "$2/product"
[[ $RUSTLE_ENGINE == cranelift && $RUSTLE_CLIF_ONLY == 1 ]]
[[ ! -v RUSTLE_MIR_ADAPTER ]]
[[ $LD_LIBRARY_PATH == "$2/host/lib:$2/host/lib/rustlib/aarch64-unknown-linux-gnu/lib" ]]
"""
            subprocess.run(["bash", "-c", script, "bash", ROOT / "tools/activate-portable.sh", root],
                           check=True, timeout=10)

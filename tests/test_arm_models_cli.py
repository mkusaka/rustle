"""Validate AArch64 static code model selection on native and cross hosts."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/rustle-cli.py"))
ARM = "aarch64-unknown-linux-gnu"
X86 = "x86_64-unknown-linux-gnu"


class ArmCodeModels(unittest.TestCase):
    def test_static_relocation_and_large_model(self):
        check = CLI["check_clif_flags"]
        old = ("Cranelift version: test (rustle-static-reloc-v1) (rustle-large-static-v1)"
               " (rustle-medium-v1) (rustle-kernel-v1)")
        small = old + " (rustle-aarch64-static-reloc-v1)"
        large = small + " (rustle-aarch64-large-static-v1)"
        for host, prefix in ((ARM, []), (X86, ["--target", ARM])):
            with patch.dict(check.__globals__, TARGET=host):
                for model in ("small", "large", "medium", "kernel"):
                    flags = [*prefix, "-Crelocation-model=static", "-Ccode-model=" + model]
                    with self.subTest(model=model, host=host):
                        for line in (old, small + "-suffix"):
                            with self.assertRaises(CLI["Error"]):
                                check(flags, {"RUSTLE_CLIF_VERSION": line})
                        for line, allowed in ((small, {"small"}), (large, {"small", "large"})):
                            env = {"RUSTLE_CLIF_VERSION": line}
                            if model in allowed:
                                check(flags, env)
                            else:
                                with self.assertRaises(CLI["Error"]):
                                    check(flags, env)
                        check([*flags, "-Ccode-model=small", "-Crelocation-model=pie"], {})

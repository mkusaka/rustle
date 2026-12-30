"""Exercise native and cross-target ARM64 instrumentation checks in the Python CLI."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/rustle-cli.py"))
ARM = "aarch64-unknown-linux-gnu"
X86 = "x86_64-unknown-linux-gnu"


class ArmInstrumentation(unittest.TestCase):
    def test_host_and_target_require_exact_arm_markers(self):
        check = CLI["check_clif_flags"]
        legacy = ("Cranelift version: test (rustle-xray-entry-v1) (rustle-xray-exit-v1)"
                  " (rustle-mcount-v1) (rustle-fentry-v1) (rustle-pfe-v1)"
                  " (rustle-ssp-v1) (rustle-sizes-v1) (rustle-dwarf-v1)")
        for feature, flag in (("xray", "-Zinstrument-xray=always"),
                              ("mcount", "-Zinstrument-mcount=yes"),
                              ("dwarf", "-Zdebuginfo-compression=zlib"),
                              ("asm", "--emit=asm,metadata"),
                              ("sizes", "-Zemit-stack-sizes"),
                              ("ssp", "-Zstack-protector=strong"),
                              ("pfe", "-Zpatchable-function-entry=8,3,custom")):
            marker = f" (rustle-aarch64-{feature}-v1)"
            for host, prefix in ((ARM, []), (X86, ["--target", ARM])):
                with patch.dict(check.__globals__, TARGET=host), self.subTest(feature=feature, host=host):
                    for version in (legacy, legacy + marker + "-suffix"):
                        with self.assertRaises(CLI["Error"]):
                            check([*prefix, flag], {"RUSTLE_CLIF_VERSION": version})
                    env = {"RUSTLE_CLIF_VERSION": legacy + marker}
                    check([*prefix, flag], env)
                    if feature == "mcount":
                        with self.assertRaisesRegex(CLI["Error"], "fentry"):
                            check([*prefix, "-Zinstrument-mcount=fentry"], env)
            with patch.dict(check.__globals__, TARGET=X86):
                check([flag], {"RUSTLE_CLIF_VERSION": legacy})

    def test_split_debug_metadata_without_arm_backend(self):
        check = CLI["check_clif_flags"]
        flags = ["--target", ARM, "-g", "-Csplit-debuginfo=unpacked"]
        old = "Cranelift version: test (rustle-dwo-v1)"
        with self.assertRaises(CLI["Error"]):
            check(flags, {"RUSTLE_CLIF_VERSION": old})
        check([*flags, "--emit=metadata"], {"RUSTLE_CLIF_VERSION": old})
        check(flags, {"RUSTLE_CLIF_VERSION": old + " (rustle-aarch64-dwo-v1)"})

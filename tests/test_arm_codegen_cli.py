"""Check AArch64 plugin capabilities in native and cross-build Cargo flags."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/rustle-cli.py"))
ARM = "aarch64-unknown-linux-gnu"
X86 = "x86_64-unknown-linux-gnu"


class ArmCodegenCli(unittest.TestCase):
    def test_arch_specific_markers(self):
        check = CLI["check_clif_flags"]
        for marker, arm_marker, args in (
            ("retag", "retag", ["-Zcodegen-emit-retag"]),
            ("autodiff-forward", "autodiff", ["-Z", "autodiff=Enable"]),
            ("offload-test", "offload", ["-Zoffload=Test"]),
            ("offload-elf", "offload", ["-Zoffload=Host=/device.elf"]),
            ("lto", "lto", ["-Clto=thin"]),
            ("lto", "lto", ["-Clto=fat"]),
            ("thin-local", "lto", ["-Zthinlto=yes"]),
            ("lto", "lto", ["--crate-type=rlib", "-Clinker-plugin-lto"]),
        ):
            old = f"Cranelift version: test (rustle-{marker}-v1)"
            current = old + f" (rustle-aarch64-{arm_marker}-v1)"
            for host, prefix in ((ARM, []), (X86, ["--target=" + ARM])):
                with patch.dict(check.__globals__, TARGET=host), self.subTest(host=host, args=args):
                    for entry in (old, current + "-suffix"):
                        with self.assertRaises(CLI["Error"]):
                            check([*prefix, *args], {"RUSTLE_CLIF_VERSION": entry})
                    check([*prefix, *args], {"RUSTLE_CLIF_VERSION": current})
            with patch.dict(check.__globals__, TARGET=X86):
                check(args, {"RUSTLE_CLIF_VERSION": old})

    def test_branch_protection(self):
        check = CLI["check_clif_flags"]
        marker = "Cranelift version: test (rustle-aarch64-branch-v1)"
        for host, prefix in ((ARM, []), (X86, ["--target=" + ARM])):
            with patch.dict(check.__globals__, TARGET=host), self.subTest(host=host):
                env = {"RUSTLE_CLIF_VERSION": marker}
                for opt in ("bti", "pac-ret", "bti,pac-ret,leaf"):
                    flags = [*prefix, "-Zbranch-protection=" + opt]
                    check(flags, env)
                    for old in ("", marker + "-suffix"):
                        with self.assertRaisesRegex(CLI["Error"], "branch-protection"):
                            check(flags, {"RUSTLE_CLIF_VERSION": old})
                for opt in ("gcs", "pac-ret,b-key", "pac-ret,pc"):
                    with self.assertRaisesRegex(CLI["Error"], "branch-protection"):
                        check([*prefix, "-Z", "branch_protection=" + opt], env)
        with patch.dict(check.__globals__, TARGET=X86):
            with self.assertRaisesRegex(CLI["Error"], "branch-protection"):
                check(["-Zbranch-protection=bti"], env)

    def test_disabled_lto(self):
        CLI["check_clif_flags"](["--target", ARM, "-Clto=off", "-Zthinlto=no"], {})


if __name__ == "__main__":
    unittest.main()

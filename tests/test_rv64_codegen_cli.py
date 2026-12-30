"""RV64 backend markers apply equally to explicit and Cargo-inherited targets."""
from pathlib import Path
import runpy
import unittest

CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/rustle-cli.py"))
RV64 = "riscv64gc-unknown-linux-gnu"


class RV64CodegenCli(unittest.TestCase):
    def test_mcount_rejects_fentry(self):
        version = "Cranelift version: test (rustle-mcount-v1) (rustle-rv64-mcount-v1) (rustle-fentry-v1)"
        with self.assertRaises(CLI["Error"]):
            CLI["check_clif_flags"](["-Zinstrument-mcount=fentry"],
                                    {"RUSTLE_CLIF_VERSION": version}, inherited_target=RV64)

    def test_code_models(self):
        old = ("Cranelift version: test (rustle-static-reloc-v1) (rustle-large-static-v1) "
               "(rustle-medium-v1) (rustle-kernel-v1)")
        new = old + " (rustle-rv64-static-reloc-v1)"
        check = CLI["check_clif_flags"]
        for prefix, target in ((["--target=" + RV64], None), ([], RV64)):
            for model in ("small", "medium", "kernel", "large"):
                args = [*prefix, "-Crelocation-model=static", "-Ccode-model=" + model]
                for version in (old, new + "-suffix", new):
                    with self.subTest(target=target, model=model, version=version):
                        env = {"RUSTLE_CLIF_VERSION": version}
                        if version == new and model in ("small", "medium"):
                            check(args, env, inherited_target=target)
                        else:
                            with self.assertRaises(CLI["Error"]):
                                check(args, env, inherited_target=target)
            check([*prefix, "-Ccode-model=large", "-Ccode-model=medium", "-Crelocation-model=pie"],
                  {"RUSTLE_CLIF_VERSION": new}, inherited_target=target)

    def test_output_markers(self):
        check = CLI["check_clif_flags"]
        for base, marker, flag in (
            ("dwarf", "dwarf", "-Zdebuginfo-compression=zstd"),
            ("dwo", "dwo", "-Csplit-debuginfo=unpacked"),
            ("sizes", "sizes", "-Zemit-stack-sizes"),
            ("pfe", "pfe", "-Zpatchable-function-entry=7,3"),
            ("gnu-as", "asm", "--emit=asm=entry.s,obj"),
            ("lto", "lto", "-Clto=thin"),
            ("lto", "lto", "-Clto=fat"),
            ("thin-local", "lto", "-Zthinlto"),
            ("dylib-lto", "lto", "-Zdylib-lto"),
            ("ssp", "ssp", "-Zstack-protector=strong"),
            ("ssp", "ssp", "-Zstack-protector=all"),
            ("mcount", "mcount", "-Zinstrument-mcount=yes"),
            ("cov", "cov", "-Cinstrument-coverage"),
            ("pgo", "pgo", "-Cprofile-generate"),
            ("pgo", "pgo", "-Cprofile-use=input.prof"),
            ("samples", "samples", "-Cprofile-sample-use=flat.prof"),
            ("retag", "retag", "-Zcodegen-emit-retag"),
            ("autodiff-forward", "autodiff", "-Zautodiff=Enable"),
            ("offload-test", "offload", "-Zoffload=Test"),
            ("offload-elf", "offload", "-Zoffload=Host=/device.elf"),
        ):
            old = f"Cranelift version: test (rustle-{base}-v1) (rustle-aarch64-{marker}-v1)"
            current = old + f" (rustle-rv64-{marker}-v1)"
            for prefix, target in ((["--target=" + RV64], None), ([], RV64)):
                with self.subTest(target=target, flag=flag):
                    args = [*prefix, "-g", flag]
                    for version in (old, current + "-suffix"):
                        with self.assertRaises(CLI["Error"]):
                            check(args, {"RUSTLE_CLIF_VERSION": version}, inherited_target=target)
                    check(args, {"RUSTLE_CLIF_VERSION": current}, inherited_target=target)


if __name__ == "__main__":
    unittest.main()

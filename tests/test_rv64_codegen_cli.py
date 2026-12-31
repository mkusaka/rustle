"""RV64 backend markers apply equally to explicit and Cargo-inherited targets."""
from pathlib import Path
import runpy
import unittest

CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/rustle-cli.py"))
RV64 = "riscv64gc-unknown-linux-gnu"


class RV64CodegenCli(unittest.TestCase):
    def test_static_musl_driver(self):
        target = "riscv64gc-unknown-linux-musl"
        env = dict(RUSTLE_CLIF_ONLY="1", RUSTLE_CLIF_BACKEND="clif", RUSTLE_BACKEND="adapter",
                   RUSTLE_CLIF_VERSION="Cranelift version: X")
        for rustdoc in (False, True):
            flags = ["--target", target]
            CLI["clif_flags"](flags, env.copy(), rustdoc=rustdoc)
            self.assertIn("-Clinker=riscv64-linux-gnu-gcc", flags)
            self.assertIn("-Ctarget-feature=+crt-static", flags)
            self.assertIn("-Clink-self-contained=yes", flags)
        allowed = CLI["inline_config_allowed"]
        self.assertTrue(allowed(f"target.{target}.linker='riscv64-linux-gnu-gcc'"))
        self.assertFalse(allowed(f"env.CC_{target}='riscv64-linux-gnu-gcc'"))
        for flag in ("-Clinker=gcc", "-Clink-self-contained=no", "-Clink-self-contained=-linker",
                     "-Ctarget-feature=-crt-static", "--codegen=target_feature=+zbb,-crt-static"):
            with self.subTest(flag=flag), self.assertRaises(CLI["Error"]):
                CLI["check_clif_flags"]([flag], env, inherited_target=target)

    def test_dynamic_musl_driver(self):
        target = "riscv64gc-unknown-linux-musl"
        env = dict(RUSTLE_CLIF_ONLY="1", RUSTLE_CLIF_BACKEND="clif", RUSTLE_BACKEND="adapter",
                   RUSTLE_CLIF_VERSION="Cranelift version: X")
        flags = ["-Clinker=riscv64-linux-musl-gcc", "-Clink-self-contained=no",
                 "--codegen=target_feature=+zbb,-crt-static"]
        check = CLI["check_clif_flags"]
        check(flags, env, inherited_target=target)
        for rustdoc in (False, True):
            args = ["--target", target, "-C", "linker=riscv64-linux-musl-gcc", *flags[1:]]
            CLI["clif_flags"](args, env.copy(), rustdoc=rustdoc)
            self.assertNotIn("-Clinker=riscv64-linux-gnu-gcc", args)
            self.assertNotIn("-Ctarget-feature=+crt-static", args)
            self.assertNotIn("-Clink-self-contained=yes", args)
        for i in range(3):
            with self.assertRaises(CLI["Error"]):
                check(flags[:i]+flags[i+1:], env, inherited_target=target)
        for bad in ("-Clinker=riscv64-linux-gnu-gcc", "-Clink-self-contained=yes",
                    "-Clink-self-contained=-linker", "-Ctarget-feature=+crt-static"):
            with self.assertRaises(CLI["Error"]):
                check([*flags, bad], env, inherited_target=target)
        for wrong in (RV64, "aarch64-unknown-linux-musl"):
            with self.assertRaises(CLI["Error"]):
                check(flags, env, inherited_target=wrong)

    def test_arm_dynamic_musl_driver(self):
        target = "aarch64-unknown-linux-musl"
        env = dict(RUSTLE_CLIF_ONLY="1", RUSTLE_CLIF_BACKEND="clif", RUSTLE_BACKEND="adapter",
                   RUSTLE_CLIF_VERSION="Cranelift version: X")
        flags = ["-Clinker=aarch64-linux-musl-gcc", "-Clink-self-contained=no",
                 "-Ctarget-feature=-crt-static"]
        for rustdoc in (False, True):
            args = ["--target", target, *flags]
            CLI["clif_flags"](args, env.copy(), rustdoc=rustdoc)
            self.assertNotIn("-Clinker=aarch64-linux-gnu-gcc", args)
        for wrong in ("aarch64-unknown-linux-gnu", "riscv64gc-unknown-linux-musl"):
            with self.assertRaises(CLI["Error"]):
                CLI["check_clif_flags"](flags, env, inherited_target=wrong)

    def test_inline_musl_driver(self):
        allow = CLI["inline_config_allowed"]
        for target, arch in ((CLI["ARM64_MUSL"], "aarch64"), (CLI["RV64_MUSL"], "riscv64")):
            driver = f"-Clinker={arch}-linux-musl-gcc"
            flags = f"['{driver}','-Ctarget-feature=-crt-static','-Clink-self-contained=no']"
            self.assertTrue(allow(f"target.{target}.rustflags={flags}"))
            self.assertTrue(allow(f"target.'{target}'.rustflags={flags}"))
            self.assertFalse(allow(f"target.{target}.rustflags=['{driver}']"))
            for key in ("build.rustflags", "host.rustflags", "profile.dev.rustflags",
                        "target.'cfg(unix)'.rustflags", "target.aarch64-unknown-linux-gnu.rustflags",
                        "target.aarch64-unknown-linux-musl.rustdocflags"):
                self.assertFalse(allow(f"{key}={flags}"))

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

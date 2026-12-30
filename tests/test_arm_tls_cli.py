"""Check ARM64 TLS choices for native and explicit Cargo targets."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/rustle-cli.py"))
ARM = "aarch64-unknown-linux-gnu"
X86 = "x86_64-unknown-linux-gnu"


class ArmTlsCli(unittest.TestCase):
    def test_arm_dynamic_models_use_descriptors(self):
        check = CLI["check_clif_flags"]
        flags = ["--target", ARM, "-Ztls-model=local-dynamic"]
        with self.assertRaisesRegex(CLI["Error"], "Unsupported TLS model"):
            check(flags, {"RUSTLE_CLIF_VERSION": "Cranelift version: test (rustle-tls-exec-v1)"})
        check(flags, {"RUSTLE_CLIF_VERSION": "Cranelift version: test (rustle-tls-ld-v1)"})
        check([*flags, "-Ztls-model=global-dynamic"], {})

    def test_exec_requires_arm_marker_and_emulated_is_x86_only(self):
        check = CLI["check_clif_flags"]
        older = "Cranelift version: test (rustle-tls-exec-v1) (rustle-emutls-v1)"
        current = older + " (rustle-aarch64-tls-exec-v1)"
        for model in ("initial-exec", "local-exec", "emulated"):
            flag = f"-Ztls-model={model}"
            for host, prefix in ((ARM, []), (X86, ["--target", ARM])):
                with patch.dict(check.__globals__, TARGET=host), self.subTest(model=model, host=host):
                    for version in (older, current + "-suffix"):
                        with self.assertRaisesRegex(CLI["Error"], "Unsupported TLS model"):
                            check([*prefix, flag], {"RUSTLE_CLIF_VERSION": version})
                    env = {"RUSTLE_CLIF_VERSION": current}
                    if model == "emulated":
                        with self.assertRaisesRegex(CLI["Error"], "Unsupported TLS model"):
                            check([*prefix, flag], env)
                    else:
                        check([*prefix, flag], env)
                    check([*prefix, flag, "-Z", "tls_model=global-dynamic"], {})
            with patch.dict(check.__globals__, TARGET=X86):
                check([flag], {"RUSTLE_CLIF_VERSION": older})


if __name__ == "__main__":
    unittest.main()

"""Check published suite selection and result accounting without compiling crates."""
from pathlib import Path
import runpy
import subprocess
import sys
import unittest


TOOL = Path(__file__).resolve().parents[1] / "tools/test-cross-crates.py"
RUNNER = runpy.run_path(str(TOOL))


class PublishedCrates(unittest.TestCase):
    def test_native_and_cross_runners(self):
        configure = RUNNER["configure_target"]
        for arch in ("aarch64", "x86_64", "riscv64"):
            env = {}
            target, linker = configure(env, arch, arch)
            self.assertEqual((linker, env), ("gcc", {}))
            host = "x86_64" if arch == "aarch64" else "aarch64"
            self.assertEqual(configure(env, arch, host), (target, f"{arch}-linux-gnu-gcc"))
            key = "CARGO_TARGET_" + target.upper().replace("-", "_") + "_RUNNER"
            self.assertEqual(env[key], f"qemu-{arch}")
            self.assertEqual(env["QEMU_LD_PREFIX"], f"/usr/{arch}-linux-gnu")

    def test_runner_overrides(self):
        configure = RUNNER["configure_target"]
        key = "CARGO_TARGET_RISCV64GC_UNKNOWN_LINUX_GNU_RUNNER"
        env = {"QEMU_LD_PREFIX": "/shared", "QEMU_RISCV64_LD_PREFIX": "/rv libs"}
        configure(env, "riscv64", "aarch64")
        self.assertEqual((env[key], env["QEMU_LD_PREFIX"]), ("qemu-riscv64", "/rv libs"))
        env = {"QEMU_LD_PREFIX": "/shared"}
        configure(env, "aarch64", "x86_64")
        self.assertEqual(env["QEMU_LD_PREFIX"], "/shared")
        env = {key: "custom --run", "QEMU_LD_PREFIX": "/shared"}
        configure(env, "riscv64", "aarch64")
        self.assertEqual(env, {key: "custom --run", "QEMU_LD_PREFIX": "/shared"})

    def test_host_totals(self):
        cases = [RUNNER["CASES"][name] for name in RUNNER["HOST_SUITE"]]
        self.assertEqual(sum(count for _, count, _ in cases), 142)
        self.assertEqual(sum(count for _, _, count in cases), 13)
        self.assertTrue(set(RUNNER["OPTIONAL"]).isdisjoint(RUNNER["HOST_SUITE"]))

    def test_ignore_count_is_checked(self):
        rows = [("pass", "ok")] * 2 + [("skipped", "ignored")] * 8
        validate = RUNNER["validate"]
        validate("ppv-lite86-0.2.21", rows)
        for status in ("ok", "FAILED"):
            with self.assertRaises(RuntimeError):
                validate("ppv-lite86-0.2.21", [*rows[:-1], ("skipped", status)])

    def test_non_x86_counts(self):
        validate = RUNNER["validate"]
        rows = [("pass", "ok")] * 2
        with self.assertRaises(RuntimeError):
            validate("ppv-lite86-0.2.21", rows)
        for arch in ("aarch64", "s390x", "riscv64"):
            with self.subTest(arch=arch):
                validate("ppv-lite86-0.2.21", rows, arch)
                with self.assertRaises(RuntimeError):
                    validate("ppv-lite86-0.2.21", rows + [("simd", "ignored")] * 8, arch)
                self.assertEqual(RUNNER["counts"]("libc-0.2.192", arch), (17, 5))

    def test_optional_cross_and_host_suites(self):
        for name, count in (("num-traits-0.2.19", 67), ("strsim-0.11.1", 107),
                            ("cranelift-isle-0.137.0", 76), ("regex-syntax-0.8.8", 195),
                            ("leb128fmt-0.1.0", 34), ("dissimilar-1.0.10", 12),
                            ("scoped-tls-1.0.1", 8), ("shlex-2.0.1", 8), ("rustc-demangle-0.1.28", 62)):
            rows = [(f"case_{n}", "ok") for n in range(count)]
            for arch in ("x86_64", "aarch64", "riscv64"):
                RUNNER["validate"](name, rows, arch)
                with self.assertRaises(RuntimeError):
                    RUNNER["validate"](name, rows[:-1], arch)
            with self.assertRaises(ValueError):
                RUNNER["counts"](name, "s390x")

    def test_wasmtime_ignored_cases(self):
        name = "wasmtime-internal-core-50.0.0"
        rows = [(f"case_{n}", "ok") for n in range(104)] + [("first", "ignored"), ("second", "ignored")]
        for arch in ("x86_64", "aarch64", "riscv64"):
            RUNNER["validate"](name, rows, arch)
            with self.assertRaises(RuntimeError):
                RUNNER["validate"](name, rows[:-1], arch)
        with self.assertRaises(ValueError):
            RUNNER["counts"](name, "s390x")

    def test_bad_suite_selection_before_build(self):
        for args in (["aarch64", "--host-suite"],
                     ["aarch64", "--package", "libc-0.2.192", "--package", "walkdir-2.5.0"],
                     ["s390x", "--package", "walkdir-2.5.0"],
                     ["x86_64", "--host-suite", "--package", "cfg-if-1.0.5"]):
            result = subprocess.run([sys.executable, TOOL, "missing", *args],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("Traceback", result.stderr)

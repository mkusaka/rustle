"""Check dynamic loader selection without requiring a cross toolchain."""
import contextlib
import io
import os
from pathlib import Path
import runpy
import subprocess
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "tools"


class QemuPrefix(unittest.TestCase):
    def commands(self, arch, env, host="x86_64-unknown-linux-gnu", musl=False):
        probe = runpy.run_path(str(TOOLS / "test-riscv64-varargs-ffi.py"))["main"]
        queries = [f"host: {host}"]
        if arch == "riscv64":
            queries.append("#define __FLT16_MANT_DIG__ 11")
        if musl:
            queries.extend([b"LOAD"] * 4)
        with (patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()),
              patch.object(subprocess, "check_output", side_effect=queries),
              patch.object(subprocess, "run") as run):
            probe("rustc", "plugin", arch, musl=musl)
        return [call.args[0] for call in run.call_args_list if call.args[0][-1] == "./probe"]

    def test_default_shared_and_target_specific_prefixes(self):
        for arch in ("aarch64", "riscv64"):
            shared = {"QEMU_LD_PREFIX": "/shared"}
            multiple = dict(shared, QEMU_AARCH64_LD_PREFIX="/arm libs", QEMU_RISCV64_LD_PREFIX="/rv libs")
            for env, prefix in (({}, f"/usr/{arch}-linux-gnu"), (shared, "/shared"),
                                (multiple, multiple[f"QEMU_{arch.upper()}_LD_PREFIX"])):
                with self.subTest(arch=arch, prefix=prefix):
                    expected = (f"qemu-{arch}", "-L", prefix, "./probe")
                    self.assertEqual(self.commands(arch, env), [expected] * 4)

    def test_static_musl_omits_gnu_prefix(self):
        for arch in ("aarch64", "riscv64"):
            env = {"QEMU_LD_PREFIX": "/shared"}
            self.assertEqual(self.commands(arch, env, musl=True), [(f"qemu-{arch}", "./probe")] * 4)

    def test_native_keeps_direct_execution(self):
        env = {"QEMU_AARCH64_LD_PREFIX": "/arm libs"}
        self.assertEqual(self.commands("aarch64", env, "aarch64-unknown-linux-gnu"), [("./probe",)] * 4)

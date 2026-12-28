"""Check the packed-pair measurement protocol without building either toolchain."""
from pathlib import Path
import runpy
import subprocess
import unittest
from unittest.mock import patch


class PackedPair(unittest.TestCase):
    def setUp(self):
        self.bench = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/bench-packedpair.py"))
        self.binaries = {"llvm": "stock", "rustle": "candidate"}
        self.output = "600000 26951085 600000 11990125 true\n"
        self.success = subprocess.CompletedProcess([], 0, self.output)

    def test_balanced_order(self):
        with patch("subprocess.run", return_value=self.success) as run:
            report = self.bench["measure"](self.binaries, 4)
        self.assertEqual([call.args[0][0] for call in run.call_args_list],
                         ["stock", "candidate", "candidate", "stock"] * 2)
        self.assertEqual(report["checked"], 600000)
        for mode in self.binaries:
            self.assertEqual(len(report["samples"][mode]), 4)

    def test_mismatch(self):
        for changed in (self.output.replace("true", "false"),
                        self.output.replace("11990125", "1"), ""):
            with self.subTest(changed=changed), patch(
                "subprocess.run", side_effect=[self.success, subprocess.CompletedProcess([], 0, changed)]
            ), self.assertRaises(SystemExit):
                self.bench["measure"](self.binaries, 2)

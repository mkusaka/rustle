"""Guard source-only inventory and separation of the two gate probes."""
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

inventory = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/compiler-inventory.py"))


class CompilerInventory(unittest.TestCase):
    def test_merge_distinguishes_changes_from_absence(self):
        rows = inventory["combine"](
            {"language_gates": {"a": "accepted", "b": "unstable"}},
            {"language_gates": {"a": "unstable", "c": "internal"}},
        )["language_gates"]
        self.assertEqual(rows["a"], {"rustc": "accepted", "ohm": "unstable"})
        self.assertIsNone(rows["b"]["ohm"])
        self.assertIsNone(rows["c"]["rustc"])

    def test_candidate_does_not_run_control(self):
        def invoke(cmd, cwd, input, **kwargs):
            self.assertIn("-Zcodegen-backend=candidate.so", cmd)
            self.assertIn("-Znext-solver=globally", cmd)
            self.assertIn(b"gca_min_const_items", input)
            Path(cwd, "probe.o").write_bytes(b"rustle_identity")
            return SimpleNamespace(returncode=0, stderr=b"")

        with patch("subprocess.run", side_effect=invoke) as calls:
            result = inventory["probe"]("compiler", "candidate.so", ["gca_const_items"], 1, "candidate", "ohm")
        self.assertEqual(result, {"gca_const_items": {"candidate": "emitted"}})
        self.assertEqual(calls.call_count, 1)

    def test_failures_are_not_successes(self):
        responses = [SimpleNamespace(returncode=1, stderr=b"private"),
                     SimpleNamespace(returncode=101, stderr=b"private")]
        with patch("subprocess.run", side_effect=responses):
            result = inventory["probe"]("compiler", "candidate.so", ["test"], 1, "both", "rustc")
        self.assertEqual(result["test"], {"control": "rejected", "candidate": "crash"})

"""Private seed build logs can contain compiler arguments and local paths."""
from pathlib import Path
import runpy
import unittest

classify = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/ohm-diagnostics.py"))["classify"]


class Diagnostics(unittest.TestCase):
    def test_embedded_text_and_spoofed_prefixes_stay_private(self):
        lines = [b"error[E0425]: reference to confidential\xff\n",
                 b"compiler error E1234 confidential\n",
                 b"Ohm check: frontend compile\n",
                 b"Ohm check: frontend version confidential\n",
                 b"Ohm check: package arbitrary\n",
                 b"error: could not compile `cargo` (bin) due to confidential\n",
                 b"error: could not compile `cargo-secret`\n",
                 b"error: linking with confidential failed\n",
                 b"stderr: undefined reference to confidential\n"]
        expected = {"compiler error E0425", "Ohm check: frontend compile",
                    "Ohm check: package cargo", "Ohm check: native-link"}
        first = classify(lines)
        self.assertEqual(first, sorted(expected))
        self.assertEqual(classify(s.encode() for s in first), first)

    def test_instrumentation_steps_survive_both_filters(self):
        labels = ["Ohm check: instrumentation " + step for step in (
            "coverage", "layout-negative", "trace", "train-positive", "use-negative")]
        supplied = [line.encode() for line in labels]
        supplied.extend([b"Ohm check: instrumentation trace confidential",
                         b"Ohm check: instrumentation unknown"])
        first = classify(supplied)
        self.assertEqual(first, labels)
        self.assertEqual(classify(line.encode() for line in first), labels)

    def test_seed_probes_and_resource_failures(self):
        result = classify([b"Ohm probe failed [resident]\n",
                           b"Ohm probe failed [cargo] confidential\n",
                           b"confidential: No space left on device\n",
                           b"compiler subprocess used LLVM, Clang or LLD (private)\n",
                           b"error: failed to download confidential\n"])
        self.assertEqual(result, sorted(["failed Ohm check resident", "Ohm check: disk",
                                         "Ohm check: loader-llvm", "Ohm check: registry"]))


if __name__ == "__main__":
    unittest.main()

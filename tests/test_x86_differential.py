"""Test the optional x86 differential runner's result protocol without a toolchain."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import struct
import unittest


tool = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/check-x86-differential.py"))
Probe = tool["Probe"]
compare = tool["compare"]
STRIDE = tool["STRIDE"]


def vector(*bits):
    return struct.pack("<4I", *bits)


class Differential(unittest.TestCase):
    def test_deterministic_cases(self):
        samples = tool["cases"]
        self.assertEqual(samples(8, 4), samples(8, 4))
        self.assertNotEqual(samples(8, 4), samples(9, 4))
        self.assertTrue(samples(8, 4).startswith(samples(8, 2)))
        self.assertEqual(len(samples(8, 4)), STRIDE * 13)

    def test_float_comparison_features_and_immediates(self):
        probes = list(tool["probes"]())
        for name in ("sse.cmp.ss", "sse.cmp.ps", "sse2.cmp.sd", "sse2.cmp.pd",
                     "avx.cmp.ps.256", "avx.cmp.pd.256"):
            rows = [op for op in probes if op.name == name]
            self.assertEqual([op.mode for op in rows], list(range(32)))
            for op in rows:
                prefix = name.split(".")[0]
                self.assertEqual(op.feature, "avx" if op.mode >= 8 else prefix)
                self.assertEqual(op.control_type, "u8" if prefix == "avx" else "i8")

    def test_minimum_and_mask_require_exact_nan_bits(self):
        x, y = 0x7fc00001, 0xffc00002
        data = vector(x, 0, 0, 0) + bytes(16) + vector(y, 0, 0, 0) + bytes(48)
        for name in ("sse.min.ps", "sse.max.ss", "sse.cmp.ps"):
            groups = {"sse": [Probe(name, "F", ("F", "F"))]}
            with self.assertRaisesRegex(SystemExit, "case=0 lane=0"):
                compare(groups, data, b"\x01" + vector(x, 0, 0, 0),
                        b"\x01" + vector(y, 0, 0, 0), "test", True)

    def test_mismatch_identifies_control_and_lane(self):
        groups = {"sse41": [Probe("sse41.round.ps", "F", ("F",), 9)]}
        reference = b"\x01" + bytes(32)
        actual = b"\x01" + bytes(16) + vector(0, 0, 0x80000000, 0)
        with self.assertRaisesRegex(SystemExit, r"control=9 case=1 lane=2 .*LLVM=0x00000000 Rustle=0x80000000"):
            compare(groups, bytes(2 * STRIDE), reference, actual, "O3 seed=42", True)

    def test_quiet_nan_choices_only_for_arithmetic_inputs(self):
        op = Probe("sse.add.ss", "F", ("F", "F"))
        groups = {"sse": [op]}
        x, y = 0x7fc00001, 0xffc00002
        data = vector(x, x, 0, 0) + bytes(16) + vector(y, y, 0, 0) + bytes(48)
        expected = b"\x01" + vector(x, x, 0, 0)
        other = b"\x01" + vector(y, x, 0, 0)
        output = StringIO()
        with redirect_stdout(output):
            compare(groups, data, expected, other, "test", True)
        self.assertIn("NaN choices=1", output.getvalue())
        with self.assertRaises(SystemExit):
            compare(groups, data, expected, other, "test", True, strict_nans=True)
        for low, high in ((0x7f800002, x), (0x7fc00004, x), (0, x), (x, y)):
            with self.assertRaises(SystemExit):
                compare(groups, data, expected, b"\x01" + vector(low, high, 0, 0), "test", True)

    def test_feature_and_length_checks(self):
        groups = {"avx": [Probe("avx.sqrt.ps.256", "F8", ("F8",))]}
        good = b"\x01" + bytes(32)
        for left, right in ((good, good[:-1]), (good, good + b"x"), (good, b"\x00"),
                            (b"\x00", b"\x00"), (b"\x02", b"\x02")):
            with self.assertRaises(SystemExit):
                compare(groups, bytes(STRIDE), left, right, "test", True)

    def test_no_subprocess_paths_in_error(self):
        with self.assertRaises(SystemExit) as error:
            tool["invoke"](["/nonexistent/x86-test-compiler"], "LLVM build", ".")
        self.assertNotIn("/", str(error.exception))


if __name__ == "__main__":
    unittest.main()

"""Verify which upstream cases each cross-target mode selects."""
import json
from pathlib import Path
import re
import runpy
import tempfile
import unittest


RUNNER = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/test-cross-library.py"))
filters = RUNNER["filters"]


class CrossLibrary(unittest.TestCase):
    def test_staged_stress_keeps_every_case(self):
        for suite in RUNNER["MODULES"]:
            self.assertEqual(filters(suite, True, True, True), ([], 0))

    def test_prebuilt_core_uses_exact_names(self):
        names = RUNNER["MAX_UNIT_CASES"]
        self.assertEqual(len(set(names)), 6)
        for stress in (True, False):
            args, skipped = filters("coretests", True, stress, False)
            self.assertEqual(args[0], "--exact")
            self.assertEqual(args[1::2], ["--skip"] * skipped)
            self.assertEqual(args[2::2], names + ([] if stress else ["slice::select_nth_unstable"]))
        self.assertEqual(filters("coretests", True, False, True),
                         (["--exact", "--skip", "slice::select_nth_unstable"], 1))

    def test_alloc_stress_includes_both_sorts(self):
        self.assertEqual(filters("alloctests", True, False, False), (["--skip", "sort::"], 438))
        self.assertEqual(filters("alloctests", True, True, False), ([], 0))

    def test_core_groups_keep_each_module_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "coretests/tests/lib.rs"
            lib.parent.mkdir(parents=True)
            modules = ["slice", "aa", "bb", "iter", "cc", "num", "dd"]
            src = "#![feature(test)]\n" + "".join(f"mod {name};\n" for name in modules)
            lib.write_text(src)
            self.assertEqual(list(RUNNER["batches"](root, False)), [None])
            self.assertEqual(lib.read_text(), src)
            seen = []
            for _ in RUNNER["batches"](root, True):
                self.assertTrue(lib.read_text().startswith("#![feature(test)]"))
                seen.append(re.findall(r"^mod (\w+);$", lib.read_text(), re.M))
            self.assertEqual(seen, [["num"], ["iter"], ["slice"], ["aa", "cc"], ["bb", "dd"]])
            self.assertCountEqual(sum(seen, []), modules)
            self.assertEqual(lib.read_text(), src)

    def test_every_codegen_record_must_be_clif_only(self):
        audit = RUNNER["audit_trace"]

        def trace(**changes):
            row = dict(backend="cranelift", llvm=False, llvm_items=0, cranelift_items=12, rattle_functions=0)
            return "rustle: " + json.dumps({**row, **changes})

        self.assertEqual(audit(["rustle: build", trace(cranelift_items=0), trace()]), 12)
        for bad in (trace(backend="llvm"), trace(llvm=True), trace(llvm_items=1),
                    trace(llvm_items=False), trace(rattle_functions=0.0),
                    "  " + trace(llvm=True).replace("rustle: ", "rustle:  "),
                    trace(rattle_functions=1), trace(cranelift_items=-1), trace(cranelift_items=True)):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                audit([trace(), bad, trace()])
        for missing in ([], ["rustle: host"], [trace(cranelift_items=0)]):
            with self.assertRaises(RuntimeError):
                audit(missing)

    def test_core_group_totals_include_only_selected_filters(self):
        counts = RUNNER["group_counts"]
        for skipped in (0, 1, 6, 7):
            self.assertEqual(counts({1, 2, 3, 4, 5}, skipped), (3045, skipped))
            self.assertEqual(counts({3}, skipped), (226, skipped))
            self.assertEqual(counts({4, 5}, skipped), (779, 0))

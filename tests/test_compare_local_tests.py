"""Checks for the opt-in local Cargo differential runner."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch


runner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/compare-local-tests.py"))


def output(tests):
    rows = [{"type": "suite", "event": "started", "test_count": len(tests)}]
    for name, status in tests:
        rows.append({"type": "test", "event": "started", "name": name})
        rows.append({"type": "test", "event": status, "name": name})
    outcomes = [status for _, status in tests]
    rows.append({"type": "suite", "event": "failed" if "failed" in outcomes else "ok",
                 "passed": outcomes.count("ok"), "failed": outcomes.count("failed"),
                 "ignored": outcomes.count("ignored"), "filtered_out": 1})
    return b"".join(json.dumps(row).encode() + b"\n" for row in rows)


class LocalComparison(unittest.TestCase):
    def test_equivalent_suite_order_and_duplicate_names(self):
        cases = [("one", "ok"), ("one", "ok"), ("two", "ignored")]
        results = runner["results"]
        self.assertEqual(results(output(cases)), results(output(cases[::-1])))
        self.assertNotEqual(results(output(cases)), results(output(
            [("one", "ignored"), ("one", "ok"), ("two", "ok")])))
        self.assertNotEqual(results(output(cases)), results(output(cases[:1]) + output(cases[1:])))

    def test_incomplete_or_inconsistent_output(self):
        data = output([("one", "ok")])
        for invalid in (b"", data.splitlines()[0], data.replace(b'"passed": 1', b'"passed": 0'),
                        data.replace(b'"test_count": 1', b'"test_count": 2')):
            with self.assertRaises(ValueError):
                runner["results"](invalid)

    def test_trace_requires_cranelift_and_no_llvm(self):
        check = runner["check_trace"]
        data = b'rustle: {"backend":"cranelift","llvm":false}\n'
        self.assertTrue(check(data))
        self.assertFalse(check(b""))
        self.assertFalse(check(data + data.replace(b"false", b"true")))

    def test_no_paths_or_names_and_matching_failures_still_fail(self):
        main = runner["main"]
        for status in ("ok", "failed", "ignored"):
            reply = runner["results"](output([("private-name", status)]))
            stream = io.StringIO()
            with patch("sys.argv", ["tool", "private-directory"]), redirect_stdout(stream), \
                    patch.dict(main.__globals__, run=lambda *_: reply):
                if status == "ok":
                    main()
                else:
                    with self.assertRaises(SystemExit):
                        main()
            self.assertTrue(json.loads(stream.getvalue())["matched"])
            self.assertNotIn("private", stream.getvalue())

import json
from pathlib import Path
import runpy
import tempfile
import unittest

tool = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/compare-library-guides.py"))


class Guides(unittest.TestCase):
    def test_only_leading_module_docs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("core", "alloc", "std"):
                (root / name / "src").mkdir(parents=True)
            (root / "std/src/file.rs").write_text(
                '// header\n//! ```\n//! example();\n//! ```\nfn f() {}\n//! unrelated\n')
            (root / "core/src/file.rs").write_text('const S: &str = "\n//! ```\n";')
            self.assertEqual(list(tool["guides"](root)), [
                'pub mod std_file {\n//! ```\n//! example();\n//! ```\n}\n'])

    def test_coroutine_examples_keep_runnable_fences(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sample = "/// ```rust\n/// #![feature(coroutines)]\n/// # let setup = ();\n/// ```\n"
            for filename in tool["COROUTINES"]:
                path = root / "core/src" / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(sample.replace("```rust", "```no_run") + sample)
            self.assertEqual(list(tool["coroutine_examples"](root)), [
                sample + f"pub mod {name} {{}}\n" for name in tool["COROUTINES"].values()])
            for bad in (sample * 2, sample.replace("```rust", "```ignore"),
                        sample.replace("```rust", "```compile_fail"), sample[:-5]):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    list(tool["coroutine_examples"](root))

    def test_multiple_suites(self):
        def report(name):
            return "\n".join(map(json.dumps, [
                dict(type="suite", event="started", test_count=1),
                dict(type="test", event="ok", name=name),
                dict(type="suite", event="ok", passed=1, ignored=0)
            ])) + "\n"
        parse = tool["results"]
        self.assertEqual(parse(report("a") + report("b")), {"a": "ok", "b": "ok"})
        for bad in ("", report("a") * 2, report("a").replace('"ok"', '"failed"'),
                    report("a").replace('"test_count": 1', '"test_count": 2')):
            with self.assertRaises(ValueError):
                parse(bad)

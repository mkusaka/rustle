from pathlib import Path
import runpy
import tempfile
import unittest

inventory = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/library-inventory.py"))


class LibraryInventory(unittest.TestCase):
    def test_direct_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("core", "alloc", "std"):
                src = root / name / "src"
                src.mkdir(parents=True)
                (src / "lib.rs").write_text(
                    '#![stable(feature = "rust1", since = "1.0.0")]\n'
                    '// #[unstable(feature = "excluded", issue = "none")]\n')
            (root / "core/src/more.rs").write_text(
                '#[rustc_const_unstable(\n feature="const_more", issue="none")]\n'
                '#[unstable(feature="more",issue="none")]\n')
            self.assertEqual(inventory["labels"](root), {
                "const_more": ["core/rustc_const_unstable"],
                "more": ["core/unstable"],
                "rust1": ["alloc/stable", "core/stable", "std/stable"],
            })

    def test_missing_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                inventory["labels"](Path(tmp))

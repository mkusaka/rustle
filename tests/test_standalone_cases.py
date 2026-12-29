"""Standalone Rust UI discovery must keep upstream tests intact."""
import hashlib
import io
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest
from unittest.mock import patch

runner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/test-rust-run-pass.py"))


class Discovery(unittest.TestCase):
    def test_pinned_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "tests.tar.xz"
            body = b"//@ run-pass\nfn main(){}"
            with tarfile.open(archive, "w:xz") as data:
                for name, source in (
                    ("pass.rs", body),
                    ("module.rs", b"//@ run-pass\nmod extra;"),
                    ("auxiliary/x.rs", body),
                    ("dependency.rs", b"//@ run-pass\n//@ aux-build: helper.rs"),
                    (runner["CASES"][0], body),
                    ("compile.rs", b"//@ check-pass\nfn main(){}"),
                ):
                    member = tarfile.TarInfo("rustc-nightly-src/tests/ui/" + name)
                    member.size = len(source)
                    data.addfile(member, io.BytesIO(source))
            discover = runner["discover"]
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                discover(archive)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            with patch.dict(discover.__globals__, SHA256=digest):
                self.assertEqual(discover(archive), {"ui/pass.rs": body})

    def test_shared_simd_levels(self):
        flags = "flags : sse2 avx avx512f avx512bw\n"
        with patch.object(Path, "read_text", return_value=flags + "flags : sse2 avx\n"):
            self.assertEqual(runner["simd_levels"](), ["sse", "avx"])
        with patch.object(Path, "read_text", return_value=flags):
            self.assertEqual(runner["simd_levels"](), ["sse", "avx", "avx512"])


if __name__ == "__main__":
    unittest.main()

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

    def test_only_worker_interleaving_is_ignored(self):
        match = runner["same_output"]
        parking = "std/park-timeout-wakeup-59020.rs"
        grouped = [(b"Parking1\n" * 100 + b"Parking2\n" * 100, b"")]
        self.assertTrue(match(parking, grouped, [(b"Parking1\nParking2\n" * 100, b"")]))
        self.assertFalse(match(parking, grouped, [(b"Parking1\nParking2\n" * 99, b"")]))
        self.assertFalse(match(parking, grouped, [(grouped[0][0], b"error")]))
        self.assertFalse(match("other.rs", grouped, [(b"Parking1\nParking2\n" * 100, b"")]))
        name = "threads-sendsync/task-comm-14.rs"
        values = [f"{n}\n".encode() for n in range(10, 0, -1)]
        suffix = b"main thread exiting\n"
        expected = [(b"".join(values * 3) + suffix, b"")]
        valid = [(b"".join(x * 2 for x in values) + b"".join(values) + suffix, b"")]
        self.assertTrue(match(name, expected, valid))
        unordered = [(b"".join(x * 3 for x in values) + suffix, b"")]
        self.assertFalse(match(name, expected, unordered))
        self.assertFalse(match(name, unordered, unordered))

    def test_addresses_and_embedded_child_ids(self):
        match = runner["same_output"]
        good = [(b"q = 100, r = 110\n", b"")]
        self.assertTrue(match("binop/binops.rs", good, [(b"q = 220, r = 180\n", b"")]))
        for invalid in [b"q = 100, r = 108\n", b"q = 220, r = 181\n", b"q = 220, r = 220\n"]:
            self.assertFalse(match("binop/binops.rs", good, [(invalid, b"")]))
        case = "runtime/rt-explody-panic-payloads.rs"
        msg = b"\\nthread 'main' (123) panicked at example.rs:20:17"
        self.assertTrue(match(case, [(msg, b"")], [(msg.replace(b"123", b"456"), b"")]))
        self.assertFalse(match(case, [(msg, b"")], [(msg.replace(b"17", b"18"), b"")]))

    def test_shared_simd_levels(self):
        flags = "flags : sse2 avx avx512f avx512bw\n"
        with patch.object(Path, "read_text", return_value=flags + "flags : sse2 avx\n"):
            self.assertEqual(runner["simd_levels"](), ["sse", "avx"])
        with patch.object(Path, "read_text", return_value=flags):
            self.assertEqual(runner["simd_levels"](), ["sse", "avx", "avx512"])


if __name__ == "__main__":
    unittest.main()

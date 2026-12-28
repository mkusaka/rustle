"""Optional reference check with the upstream verified CLI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from rustle.codegen import lower
from rustle.daemon import Cache
from rustle.verified import Verified


BINARY = shutil.which(os.getenv("RUSTLE_VERIFIED", "verified"))


@unittest.skipUnless(BINARY, "set RUSTLE_VERIFIED to test upstream MirFile")
class Reference(unittest.TestCase):
    def test_mir_roundtrip(self):
        reference = Verified(BINARY)
        mir = reference.mir("fn main() -> u8 { 42 }")
        self.assertTrue(mir)
        with self.assertRaisesRegex(ValueError, "compile failed"):
            reference.compile(mir[:8])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "program"
            for baseline in (True, False):
                compiler = Verified(BINARY, baseline)
                path.write_bytes(compiler.compile(mir))
                path.chmod(0o700)
                self.assertEqual(subprocess.run([path], timeout=5).returncode, 42)
                entry = dict(args=0, locals=["u8", "u8"],
                             blocks=[[["const", 0, 41], ["const", 1, 3],
                                      ["xor", 0, 0, 1], ["return", 0]]])
                Cache(lower, compiler).build("test", {"entry": json.dumps(entry)}, path)
                self.assertEqual(subprocess.run([path], timeout=5).returncode, 42)

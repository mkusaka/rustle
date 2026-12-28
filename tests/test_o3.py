"""Whole-program O3 and checked termination in every direct backend."""
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest

from rustle.daemon import Cache
from rustle.direct import DirectIncremental, encode
from test_direct import ADAPTER, example, serialized


@unittest.skipUnless(ADAPTER, "build the direct adapter to exercise Rattle O3")
class Optimizing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.exe = Path(tmp.name) / "app"

    def run_adapter(self, graph, mode):
        process = subprocess.run([ADAPTER, mode], input=encode(graph),
                                 capture_output=True, check=True, timeout=30)
        if mode == "--o3":
            tag, *fields = process.stderr.split()
            self.assertEqual(tag, b"rustle-o3")
            offered, optimized, rewrites, fallbacks, retries = map(int, fields)
            self.assertTrue(0 < optimized <= offered)
            self.assertGreater(rewrites, 0)
            self.assertEqual((fallbacks, retries), (0, 0))
        self.assertEqual(process.stdout[:4], b"\x7fELF")
        self.exe.write_bytes(process.stdout)
        self.exe.chmod(0o700)
        return self.status(self.exe)

    def status(self, path):
        return subprocess.run([path], cwd=self.exe.parent, timeout=5).returncode

    def test_whole_program(self):
        for x, expected in ((3, 3), (41, 42), (255, 252)):
            self.assertEqual(self.run_adapter(example(x), "--o3"), expected)

    def test_abort_and_recovery(self):
        # The Rattle runtime implements UserAbort as a trap. Changing only
        # the caller must switch between the return and trap paths.
        cache = Cache(lambda name, body: body, DirectIncremental(ADAPTER))
        self.addCleanup(cache.targets.clear)
        for x, expected in ((3, 3), (41, -signal.SIGILL), (4, 4)):
            graph = example(x)
            graph["functions"]["choose"]["blocks"][1] = [["abort"]]
            for mode in ("--compile", "--o3"):
                self.assertEqual(self.run_adapter(graph, mode), expected)
            output = self.exe.with_name("resident")
            result = cache.build("dev", serialized(graph), output)
            if x != 3:
                self.assertEqual(result["link"], "incremental")
            self.assertEqual(self.status(output), expected)

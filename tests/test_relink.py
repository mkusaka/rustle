"""Exercise function renumbering and signature changes in one Quick worker."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from rustle.daemon import Cache
from rustle.direct import DirectIncremental
from test_direct import ADAPTER, example, serialized


@unittest.skipUnless(ADAPTER, "set RUSTLE_MIR_ADAPTER to exercise Quick relinking")
class Relink(unittest.TestCase):
    def test_delete_then_restore_signature(self):
        cache = Cache(lambda name, body: body, DirectIncremental(ADAPTER))
        self.addCleanup(cache.targets.clear)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "program"

            def build(graph, expected):
                stats = cache.build("dev", serialized(graph), path)
                self.assertEqual(subprocess.run([path], timeout=5).returncode, expected)
                return stats

            build(example(), 42)
            # Sorting before choose takes its old ID and moves choose to a new one.
            inserted = example()
            inserted["functions"]["abc"] = dict(
                args=1, locals=["u8", "u8"], blocks=[[["const", 0, 123], ["return", 0]]])
            inserted["functions"]["entry"]["blocks"][0][-1][2] = "abc"
            self.assertEqual(build(inserted, 123)["link"], "incremental")

            # Delete abc and change choose(u8) to choose() at the reused ID.
            deleted = example()
            deleted["functions"]["choose"] = dict(
                args=0, locals=["u8"], blocks=[[["const", 0, 13], ["return", 0]]])
            deleted["functions"]["entry"]["blocks"][0][-1][3] = []
            result = build(deleted, 13)
            self.assertEqual((result["removed"], result["mir_changes"]), (1, 3))
            self.assertEqual(result["link"], "incremental")

            # Same names and IDs, different signature and call operands.
            restored = build(example(), 42)
            self.assertEqual((restored["link"], restored["mir_changes"]), ("incremental", 2))

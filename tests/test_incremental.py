"""Differential tests of Rattle's real, persistent incremental compiler."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from rustle.codegen import lower
from rustle.daemon import Cache
from rustle.engine import Rattle


RATTLE = shutil.which(os.environ.get("RUSTLE_RATTLE", "rattle"))


def constant(value):
    return json.dumps({"args": 0, "locals": ["u8"],
                       "blocks": [[["const", 0, value], ["return", 0]]]})


def fold(names, seed=0):
    blocks = [[["const", 0, seed], ["jump", 1]]]
    for name in names:
        blocks.append([["call", 1, name, [], len(blocks) + 1]])
        blocks.append([["xor", 0, 0, 1], ["jump", len(blocks) + 1]])
    blocks.append([["return", 0]])
    return json.dumps({"args": 0, "locals": ["u8", "u8"], "blocks": blocks})


def machine_code(path):
    """Check code stability separately from the count of Rustle cache hits."""
    sections = subprocess.check_output(["objdump", "-h", path], text=True).splitlines()
    text = next(line.split() for line in sections if line.split()[1:2] == [".text"])
    adjustment = int(text[5], 16) - int(text[3], 16)
    image = path.read_bytes()
    symbols = subprocess.check_output(["nm", "-S", path], text=True).splitlines()
    result = {}
    for sym in symbols:
        if " app::rs_" not in sym:
            continue
        addr, size, _, name = sym.split()
        start = int(addr, 16) + adjustment
        result[name] = (start, image[start:start + int(size, 16)])
    return result


def status(path):
    return subprocess.run([path], timeout=5).returncode


@unittest.skipUnless(RATTLE, "Rattle compiler required")
class Incremental(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = Path(folder.name) / "current"
        self.clean = Path(folder.name) / "clean"
        self.cache = Cache(lower, Rattle(RATTLE, True))
        self.addCleanup(self.cache.targets.clear)

    def check(self, values):
        result = self.cache.build("dev", values, self.output)
        Cache(lower, Rattle(RATTLE, False)).build("dev", values, self.clean)
        actual = status(self.output)
        self.assertGreaterEqual(actual, 0)
        self.assertEqual(actual, status(self.clean))
        return result

    def test_hundred_functions(self):
        values = {f"leaf{i}": constant(i) for i in range(99)}
        values["entry"] = fold(values)
        first = self.check(values)
        self.assertEqual(first["compiled"], 100)
        old = self.output.with_name("previous")
        os.link(self.output, old)
        before = status(old)
        values["leaf42"] = constant(43)
        changed = self.check(values)
        self.assertEqual((changed["sent"], changed["compiled"], changed["reused"]), (1, 1, 99))
        self.assertEqual((changed["link"], changed["publish"]), ("incremental", "patch"))
        self.assertGreater(changed["patch_bytes"], 0)
        self.assertEqual(status(old), before)
        self.assertEqual(status(self.output), before ^ 1)
        # Rattle does not expose internal regeneration counters. Compare the
        # actual addresses and machine bytes for all 100 generated functions.
        original, updated = machine_code(old), machine_code(self.output)
        self.assertEqual(len(original), 100)
        self.assertEqual(original.keys(), updated.keys())
        # The caller can embed an inlined constant even though its IR stayed the same.
        different = {k for k in original if original[k] != updated[k]}
        self.assertIn("app::rs_leaf42", different)
        self.assertLessEqual(different, {"app::rs_leaf42", "app::rs_entry"})
        values["entry"] = fold((k for k in values if k != "entry"), seed=1)
        again = self.check(values)
        self.assertEqual((again["sent"], again["reused"]), (1, 99))
        final = machine_code(self.output)
        self.assertEqual(updated.keys(), final.keys())
        self.assertEqual({k for k in updated if updated[k] != final[k]}, {"app::rs_entry"})
        del values["leaf42"]
        values["entry"] = fold(k for k in values if k != "entry")
        self.assertEqual(self.check(values)["removed"], 1)

    def test_failed_link_and_recovery(self):
        self.check({"entry": constant(42)})
        old = self.output.read_bytes()
        with self.assertRaisesRegex(ValueError, "Rattle build failed"):
            self.cache.build("dev", {"entry": fold(["missing"])}, self.output)
        self.assertEqual(self.output.read_bytes(), old)
        self.assertEqual(status(self.output), 42)
        self.assertEqual(self.check({"entry": constant(43)})["generation"], 2)
        self.assertEqual(status(self.output), 43)

    def test_worker_failure(self):
        self.check({"entry": constant(7)})
        worker, _ = self.cache.targets[self.output.resolve()].previous.linked.state
        worker.proc.kill()
        worker.proc.wait(timeout=5)
        self.assertEqual(self.check({"entry": constant(8)})["link"], "full")
        self.assertEqual(status(self.output), 8)

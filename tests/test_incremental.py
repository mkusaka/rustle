"""Differential tests of Rattle's real, persistent incremental compiler."""

import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

from rustle.codegen import lower
from rustle.daemon import Cache
from rustle.engine import DirectImage, Rattle, _Symbols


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

    def check_projection(self, original):
        private, published = original.read_bytes(), self.output.read_bytes()
        self.assertEqual(len(private), len(published))
        self.assertEqual(subprocess.check_output(["nm", "-S", original]),
                         subprocess.check_output(["nm", "-S", self.output]))
        ph = struct.unpack_from("<Q", private, 32)[0]
        size, count = struct.unpack_from("<HH", private, 54)
        self.assertEqual(private[:ph+size*count], published[:ph+size*count])
        for pos in range(ph, ph+size*count, size):
            _, _, offset, _, _, length, _, _ = struct.unpack_from("<II6Q", private, pos)
            if private[offset:offset+length] != published[offset:offset+length]:
                self.fail(f"changed a program segment at {offset}")

    def test_sparse_symbol_projection(self):
        self.check({"entry": constant(42)})
        worker, _ = self.cache.targets[self.output.resolve()].previous.linked.state
        self.check_projection(worker.output)
        raw = worker.output.read_bytes()
        projection = _Symbols.inspect(raw)
        self.assertIsNotNone(projection)
        self.assertEqual(b"".join(projection.project(raw).blocks), self.output.read_bytes())
        for end in (0, 64, len(raw)-1):
            self.assertIsNone(_Symbols.inspect(raw[:end]))
        for offset, value in [(40, len(raw)+1),  # invalid section table
                              (64+32, len(raw)),  # segment overlaps symbol table
                              (projection.lo, len(raw))]:  # out-of-range st_name
            broken = bytearray(raw)
            struct.pack_into("<Q", broken, offset, value)
            self.assertFalse(projection.matches(broken))
            self.assertIsNone(_Symbols.inspect(broken))
        self.output.unlink()
        changed = self.check({"entry": constant(43)})
        self.assertEqual(changed["publish"], "patch")
        self.assertLess(changed["copied_bytes"], 0.75 * len(raw))
        self.assertGreater(changed["snapshot_bytes"], 0)
        self.assertLess(changed["snapshot_bytes"], 0.1 * len(raw))
        self.check_projection(worker.output)

    def test_native_patches_reuse_and_recheck_metadata(self):
        self.check({"entry": constant(42)})
        worker, _ = self.cache.targets[self.output.resolve()].previous.linked.state
        raw = worker.output.read_bytes()
        original = DirectImage.capture(raw)
        sym = original.symbols
        self.assertIsNotNone(sym)
        # A rewritten but identical symbol record shouldn't rematerialize the table.
        updated = original.apply([(sym.lo, sym.raw[:24]), (8192, b"abcd")])
        self.assertIs(updated.symbols, sym)
        self.assertIs(updated.image.blocks[-1], original.image.blocks[-1])
        self.assertEqual(updated.image.region(8192, 8196), b"abcd")
        # The linker often updates st_size. Preserve it if subsequent edits
        # allocate a new name slot and require reconstructing the raw table.
        symbol = sym.lo + 24
        record = raw[symbol:symbol+16] + struct.pack("<Q", 71)
        resized = original.apply([(symbol, record)])
        self.assertIs(resized.symbols, sym)
        name = sym.lo + sym.raw.rindex(b"_spare\0")
        edits = [(name, b"new_fn"), (name + 4, b"fn")]
        grown = resized.apply(edits)
        full = DirectImage.capture(raw[:symbol] + record + raw[symbol+24:name]
                                   + b"new_fn" + raw[name+6:])
        self.assertEqual(grown.image, full.image)
        self.assertEqual(grown.image.region(name, name+6), b"new_fn")
        # A segment growing into metadata must disable the projection.
        header = struct.pack("<Q", len(raw))
        unprojected = original.apply([(96, header)])
        self.assertIsNone(unprojected.symbols)
        self.assertEqual(unprojected.image.region(sym.lo, sym.hi), sym.raw)
        self.assertEqual(b"".join(original.image.blocks), self.output.read_bytes())

    def test_symbol_growth(self):
        values = {"entry": constant(42)}
        self.check(values)
        for count in (2, 8, 32):
            values = {f"callee{i}": constant(i) for i in range(count)}
            values["entry"] = fold(values, seed=42)
            self.check(values)
            worker, _ = self.cache.targets[self.output.resolve()].previous.linked.state
            self.check_projection(worker.output)
            self.assertEqual(len(machine_code(self.output)), count+1)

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
        self.assertEqual(changed["copied_bytes"] + changed["cloned_bytes"] +
                         changed["sparse_bytes"], old.stat().st_size)
        worker, _ = self.cache.targets[self.output.resolve()].previous.linked.state
        self.check_projection(worker.output)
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
        worker, _ = self.cache.targets[self.output.resolve()].previous.linked.state
        self.check_projection(worker.output)

    def test_failed_link_and_recovery(self):
        self.check({"entry": constant(42)})
        old = self.output.read_bytes()
        with self.assertRaisesRegex(ValueError, "Rattle build failed"):
            self.cache.build("dev", {"entry": fold(["missing"])}, self.output)
        self.assertEqual(self.output.read_bytes(), old)
        self.assertEqual(status(self.output), 42)
        self.assertEqual(self.check({"entry": constant(43)})["generation"], 2)
        self.assertEqual(status(self.output), 43)

    def test_publication_failure_keeps_shared_snapshot(self):
        from unittest.mock import patch
        self.check({"entry": constant(42)})
        old = self.output.read_bytes()
        with patch.object(os, "replace", side_effect=OSError("rename failed")):
            with self.assertRaisesRegex(OSError, "rename failed"):
                self.cache.build("dev", {"entry": constant(43)}, self.output)
        self.assertEqual(self.output.read_bytes(), old)
        self.assertEqual(self.check({"entry": constant(42)})["publish"], "unchanged")
        self.check({"entry": constant(44)})
        self.assertEqual(status(self.output), 44)

    def test_worker_failure(self):
        self.check({"entry": constant(7)})
        worker, _ = self.cache.targets[self.output.resolve()].previous.linked.state
        worker.proc.kill()
        worker.proc.wait(timeout=5)
        self.assertEqual(self.check({"entry": constant(8)})["link"], "full")
        self.assertEqual(status(self.output), 8)

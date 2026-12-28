"""Direct MIR construction and optional end-to-end adapter execution."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from rustle.direct import Direct, encode


VERIFIED = shutil.which(os.getenv("RUSTLE_VERIFIED", "verified"))
ADAPTER = shutil.which(os.getenv("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter"))


def example(x=41):
    return dict(version=1, entry="entry", functions={
        "entry": dict(args=0, locals=["u8", "u8"], blocks=[
            [["const", 1, x], ["call", 0, "choose", [1], 1]],
            [["return", 0]]]),
        "choose": dict(args=1, locals=["u8", "u8", "u8", "bool"], blocks=[
            [["const", 2, 9], ["gt", 3, 1, 2], ["branch", 3, 1, 2]],
            [["const", 2, 3], ["xor", 0, 1, 2], ["return", 0]],
            [["return", 1]]])
    })


class DirectFormat(unittest.TestCase):
    def test_deterministic_ids(self):
        program = example()
        original = encode(program)
        self.assertEqual(original[:4], b"RSU1")
        program["functions"] = dict(reversed(program["functions"].items()))
        self.assertEqual(original, encode(program))

    def test_reject_bad_operands(self):
        for op in (["const", 1, 256], ["copy", 2, 3], ["jump", 99],
                   ["eq", 0, 0, 1], ["const", 3, 2], ["not", 0, 3]):
            program = example()
            program["functions"]["choose"]["blocks"][0][0] = op
            with self.subTest(op=op), self.assertRaises(ValueError):
                encode(program)


@unittest.skipUnless(VERIFIED and ADAPTER, "set RUSTLE_VERIFIED and RUSTLE_MIR_ADAPTER")
class Adapter(unittest.TestCase):
    def test_build(self):
        compiler = Direct(VERIFIED, ADAPTER)
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "example"
            for x, expected in ((3, 3), (41, 42), (255, 252)):
                graph = example(x)
                bodies = {key: json.dumps(body) for key, body in graph["functions"].items()}
                baseline = compiler(bodies, graph["entry"])
                quick = Direct(None, ADAPTER)(bodies, graph["entry"])
                for image in (baseline, quick):
                    self.assertEqual(image[:4], b"\x7fELF")
                    exe.write_bytes(image)
                    exe.chmod(0o700)
                    self.assertEqual(subprocess.run([exe], timeout=5).returncode, expected)

    def test_wrapping_arithmetic_and_loop(self):
        # Cross the 255 -> 0 boundary, then loop once more and subtract 2.
        graph = dict(version=1, entry="entry", functions={
            "entry": dict(args=0, locals=["u8", "u8", "bool", "u8"], blocks=[
                [["const", 0, 255], ["const", 1, 1], ["jump", 1]],
                [["add", 0, 0, 1], ["eq", 2, 0, 1], ["branch", 2, 2, 1]],
                [["const", 3, 2], ["sub", 0, 0, 3], ["return", 0]]])
        })
        compiler = Direct(VERIFIED, ADAPTER)
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "loop"
            for image in (compiler.compiler.compile(compiler.mir(graph)),
                          subprocess.check_output([ADAPTER, "--compile"], input=encode(graph), timeout=10)):
                exe.write_bytes(image)
                exe.chmod(0o700)
                self.assertEqual(subprocess.run([exe], timeout=5).returncode, 255)

    def test_reject_damaged_stream(self):
        valid = encode(example())
        for payload in (b"", valid[:-1], valid + b"x", b"NOPE" + valid[4:],
                        valid[:-4] + b"\xff" * 4):
            proc = subprocess.run([ADAPTER], input=payload, capture_output=True, timeout=5)
            self.assertEqual(proc.returncode, 2)
            self.assertFalse(proc.stdout)


def serialized(graph):
    return {k: json.dumps(v) for k, v in graph["functions"].items()}


class Fragments(unittest.TestCase):
    def test_reuse_and_revalidation(self):
        from rustle.direct import _Fragments
        cache = _Fragments()
        first = example()
        self.assertEqual(cache.encode(serialized(first), "entry"), encode(first))
        original = cache.fragments["choose"]
        changed = example(17)
        self.assertEqual(cache.encode(serialized(changed), "entry"), encode(changed))
        self.assertIs(cache.fragments["choose"], original)
        changed["functions"]["choose"]["locals"][1] = "bool"
        with self.assertRaises(ValueError):
            cache.encode(serialized(changed), "entry")
        inserted = example(17)
        inserted["functions"]["aaa"] = inserted["functions"]["choose"]
        self.assertEqual(cache.encode(serialized(inserted), "entry"), encode(inserted))
        self.assertEqual(cache.encode(serialized(first), "entry"), encode(first))


@unittest.skipUnless(ADAPTER, "set RUSTLE_MIR_ADAPTER to exercise Quick patching")
class Incremental(unittest.TestCase):
    def setUp(self):
        from rustle.direct import DirectIncremental
        from rustle.daemon import Cache
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "current"
        self.cache = Cache(lambda name, body: body, DirectIncremental(ADAPTER))
        self.addCleanup(self.cache.targets.clear)

    def check(self, objects):
        result = self.cache.build("dev", objects, self.path)
        full = self.path.with_name("clean")
        full.write_bytes(Direct(None, ADAPTER)(objects, "entry"))
        full.chmod(0o700)
        actual = subprocess.run([self.path], timeout=5).returncode
        self.assertGreaterEqual(actual, 0)
        self.assertEqual(actual, subprocess.run([full], timeout=5).returncode)
        return result

    def test_quick_patch_and_recovery(self):
        self.assertFalse(self.check(serialized(example()))["kept_patch"])
        update = self.check(serialized(example(17)))
        self.assertTrue(update["kept_patch"])
        self.assertEqual((update["mir_changes"], update["sent"]), (1, 1))
        self.assertEqual((update["link"], update["publish"]), ("incremental", "patch"))
        worker = self.cache.targets[self.path].previous.linked.state.worker
        worker.proc.kill()
        worker.proc.wait(timeout=5)
        self.assertEqual(self.check(serialized(example(41)))["link"], "full")

    def test_compact_reserve_exhaustion_and_recovery(self):
        from test_incremental import constant, fold
        self.check(serialized(example()))
        if self.path.stat().st_size >= 4 << 20:
            self.skipTest("adapter has the upstream 4 MiB code reserve")

        # More reachable functions than the compact linker's 128 spare symbols.
        objects = {f"leaf{i}": constant(i) for i in range(140)}
        objects["entry"] = fold(objects, seed=42)
        replacement = self.check(objects)
        self.assertEqual((replacement["link"], replacement["publish"]), ("full", "full"))
        self.assertEqual(replacement["reason"], "Rattle replaced or resized the image")
        self.assertEqual(subprocess.run([self.path], timeout=5).returncode, 42)

        objects["leaf42"] = constant(43)
        update = self.check(objects)
        self.assertEqual((update["link"], update["publish"]), ("incremental", "patch"))
        self.assertEqual(subprocess.run([self.path], timeout=5).returncode, 43)

    def test_one_leaf_of_one_hundred(self):
        from test_incremental import constant, fold
        objects = {f"leaf{i}": constant(i) for i in range(99)}
        objects["entry"] = fold(objects)
        self.assertEqual(self.check(objects)["mir_changes"], 100)
        objects["leaf42"] = constant(43)
        update = self.check(objects)
        self.assertEqual((update["mir_changes"], update["sent"], update["reused"]), (1, 1, 99))
        self.assertTrue(update["kept_patch"])
        self.assertEqual(update["link"], "incremental")
        del objects["leaf42"]
        objects["entry"] = fold(k for k in objects if k != "entry")
        self.assertEqual(self.check(objects)["removed"], 1)

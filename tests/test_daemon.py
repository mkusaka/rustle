"""Incremental protocol tests using a tiny independent x86-64 fixture linker."""

import io
import multiprocessing
import os
from pathlib import Path
import platform
import runpy
import struct
import sys
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from rustle import daemon


def compile_constant(name, body):
    # mov eax, imm32; ret
    return b"\xb8" + struct.pack("<I", int(body)) + b"\xc3"


class FixtureLinker:
    """Fixed-size function slots. Real codegen adapters implement the same API."""

    def __call__(self, objects, entry):
        # Wait for one byte or EOF from stdin, call first function, exit(eax).
        start = bytes.fromhex(
            "31 c0 31 ff 48 83 ec 08 48 89 e6 ba 01 00 00 00 0f 05 "
            "e8 09 00 00 00 89 c7 b8 3c 00 00 00 0f 05"
        )
        offset = 64 + 56
        body = bytearray(start)
        slots = {}
        for name in [entry] + sorted(objects.keys() - {entry}):
            slots[name] = offset + len(body)
            body.extend(objects[name])
        base = 0x400000
        ident = b"\x7fELF\x02\x01\x01".ljust(16, b"\0")
        header = struct.pack(
            "<16sHHIQQQIHHHHHH", ident, 2, 62, 1, base + offset, 64, 0, 0, 64, 56, 1, 0, 0, 0
        )
        size = offset + len(body)
        segment = struct.pack("<IIQQQQQQ", 1, 5, 0, base, base, size, size, 4096)
        return daemon.Linked(header + segment + body, slots)

    def update(self, objects, entry, slots, changed, removed):
        if objects.keys() != slots.keys():
            return None
        return daemon.Patches([(slots[k], objects[k]) for k in changed], slots)


class DriverIdentityTests(unittest.TestCase):
    def test_source_names_and_boundaries_affect_daemon_identity(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sys, "path", sys.path.copy()):
            root = Path(tmp)
            driver = root / "bin/rustle-driver"
            driver.parent.mkdir()
            driver.write_bytes((Path(__file__).resolve().parents[1] / "bin/rustle-driver").read_bytes())
            modules = root / "rustle"
            modules.mkdir()
            first, second = modules / "a.py", modules / "b.py"
            first.write_bytes(b"alpha")
            second.write_bytes(b"beta")
            main = runpy.run_path(str(driver))["main"]

            def identity(prewrite="0"):
                with patch.dict(os.environ, RUSTLE_ENGINE="direct", RUSTLE_MIR_ADAPTER=sys.executable,
                                RUSTLE_SYNC="1", RUSTLE_PREWRITE=prewrite), patch.object(daemon, "serve") as serve:
                    main(["daemon", "serve"])
                    return serve.call_args.kwargs["identity"]

            initial = identity()
            self.assertNotEqual(identity("1"), initial)
            with self.assertRaisesRegex(ValueError, "RUSTLE_PREWRITE"):
                identity("yes")
            renamed = second.rename(modules / "c.py")
            self.assertNotEqual(identity(), initial)
            renamed.rename(second)
            self.assertEqual(identity(), initial)
            first.write_bytes(b"alphab")
            second.write_bytes(b"eta")
            moved = identity()
            self.assertNotEqual(moved, initial)
            (modules / ".py").touch()
            self.assertNotEqual(identity(), moved)


class CacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name) / "demo"
        self.cache = daemon.Cache(compile_constant, FixtureLinker())

    def compile(self, values, deps=None, session="dev"):
        return self.cache.build(session, values, self.output, deps)

    def test_invalidation_and_fallback(self):
        values = dict(entry="1", inline="2", leaf="3", independent="4")
        deps = {"entry": ["inline"], "inline": ["leaf"]}
        self.assertEqual(self.compile(values, deps)["compiled"], 4)
        values["leaf"] = "5"
        stats = self.compile(values, deps)
        self.assertEqual((stats["compiled"], stats["sent"], stats["reused"]), (3, 1, 1))
        self.assertEqual(self.compile(values, deps)["link"], "cached")
        del values["independent"]
        stats = self.compile(values, deps)
        self.assertEqual((stats["link"], stats["removed"]), ("full", 1))
        self.assertEqual(self.compile(values, deps, "new-compiler")["compiled"], 3)
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.compile(values, {"inline": ["gone"]})

    def test_rollback(self):
        self.compile({"entry": "42"})
        original = self.output.read_bytes()
        with self.assertRaises(ValueError):
            self.compile({"entry": "invalid"})
        with patch.object(os, "replace", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.compile({"entry": "43"})
        with patch.object(FixtureLinker, "update", return_value=daemon.Patches([(-1, b"x")], {})):
            with self.assertRaisesRegex(ValueError, "patch"):
                self.compile({"entry": "44"})
        self.assertEqual(self.output.read_bytes(), original)
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        self.assertEqual(self.compile({"entry": "42"})["generation"], 2)

    def test_sync_opt_out_keeps_atomic_replacement(self):
        with patch.dict(os.environ), patch.object(os, "fsync", wraps=os.fsync) as barrier:
            os.environ.pop("RUSTLE_SYNC", None)
            self.assertTrue(self.compile({"entry": "42"})["synced"])
            barrier.assert_called_once()
            alias = self.output.with_name("before")
            os.link(self.output, alias)
            original = alias.read_bytes()
            os.environ["RUSTLE_SYNC"] = "0"
            self.assertFalse(self.compile({"entry": "43"})["synced"])
            barrier.assert_called_once()
            self.assertEqual(alias.read_bytes(), original)
            self.assertNotEqual(self.output.read_bytes(), original)
            os.environ["RUSTLE_SYNC"] = "1"
            self.assertTrue(self.compile({"entry": "44"})["synced"])
            self.assertEqual(barrier.call_count, 2)
            self.assertFalse(self.compile({"entry": "44"})["synced"])
            self.assertEqual(barrier.call_count, 2)

    def test_full_output_comparison_is_bounded(self):
        class Reader(io.BytesIO):
            def __init__(self, data):
                super().__init__(data)
                self.buffers = []

            def readinto(self, dest):
                self.buffers.append(dest.obj)
                return super().readinto(dest)

        block = daemon._BLOCK
        data = bytes(range(256)) * (block * 9 // 256) + b"tail"
        for image in (data, daemon.Image.capture(data, None)):
            source = Reader(data)
            self.assertTrue(daemon._matches_output(source, image))
            self.assertEqual(len(source.buffers), 0 if isinstance(image, bytes) else 3)
            self.assertTrue(all(buf is source.buffers[0] for buf in source.buffers))
            for index in (0, block - 1, block, block * 4, len(data) - 1):
                changed = bytearray(data)
                changed[index] ^= 1
                self.assertFalse(daemon._matches_output(Reader(changed), image))
            for changed in (data[:-1], data + b"x"):
                self.assertFalse(daemon._matches_output(Reader(changed), image))

    def test_external_change_and_hard_links(self):
        self.compile({"entry": "1"})
        alias = self.output.with_name("alias")
        os.link(self.output, alias)
        before = alias.read_bytes()
        self.assertEqual(self.compile({"entry": "2"})["publish"], "patch")
        self.assertEqual(alias.read_bytes(), before)
        self.output.write_bytes(b"x" * len(before))
        self.assertEqual(self.compile({"entry": "3"})["publish"], "full")
        self.assertEqual(self.output.read_bytes()[:4], b"\x7fELF")
        self.output.unlink()
        self.output.symlink_to(alias)
        with self.assertRaisesRegex(ValueError, "non-regular"):
            self.compile({"entry": "4"})
        self.assertEqual(alias.read_bytes(), before)

    def test_private_reflink_and_copy_fallback(self):
        # Simulate a CoW device even on CI runners backed by plain ext4.
        def clone(dst, command, src):
            os.pwrite(dst, os.pread(src, os.fstat(src).st_size, 0), 0)

        with patch.object(daemon.fcntl, "FICLONE", 1, create=True):
            with patch.object(daemon.fcntl, "ioctl", side_effect=clone):
                self.compile({"entry": "1"})
                self.output.unlink()
                result = self.compile({"entry": "2"})
                self.assertEqual(result["copied_bytes"], 0)
                self.assertEqual(result["cloned_bytes"], self.output.stat().st_size)
            with patch.object(daemon.fcntl, "ioctl", side_effect=OSError("not supported")):
                result = self.compile({"entry": "3"})
                self.assertEqual(result["copied_bytes"], self.output.stat().st_size)
                self.assertEqual(result["cloned_bytes"], 0)
        expected = FixtureLinker()({"entry": compile_constant("entry", "3")}, "entry")
        self.assertEqual(self.output.read_bytes(), expected.image)

    def test_sparse_patches_allocate_and_release_pages(self):
        # Cover a trailing hole, a cross-page edit, rollback and an image
        # whose spare pages have become nonzero on the next publication.
        page = bytes(4096)
        initial = b"\x7fELF".ljust(4096, b"\xcc") + page * 3
        changed = initial[:8191] + b"ab" + initial[8193:]
        patches = [(8191, b"ab")]
        with patch.object(daemon, "_reflink", return_value=False):
            base = daemon._publish(self.output, None, initial, None, None, True)[-1]
            self.assertEqual(self.output.read_bytes(), initial)
            with patch.object(os, "replace", side_effect=OSError("interrupted")):
                with self.assertRaisesRegex(OSError, "interrupted"):
                    daemon._publish(self.output, initial, changed, patches, base, True)
            self.assertEqual(self.output.read_bytes(), initial)
            result = daemon._publish(self.output, initial, changed, patches, base, True)
            self.assertEqual(result[:4], ("patch", 2, 4096, 0))
            self.assertEqual(self.output.read_bytes(), changed)
            reverted = daemon._publish(self.output, changed, initial,
                                       [(8191, bytes(2))], result[-1], True)
            self.assertEqual(reverted[2], 3 * 4096)
            self.assertEqual(self.output.read_bytes(), initial)
            final = daemon._publish(self.output, initial, changed, patches, reverted[-1], True)
            self.assertEqual(final[2], 4096)
            self.assertEqual(self.output.read_bytes(), changed)

    def test_stable_sparse_layout_writes_patched_blocks_directly(self):
        block = daemon._BLOCK
        raw = b"\x7fELF".ljust(block * 2, b"x") + bytes(daemon._PAGE)
        old = daemon.Image.capture(raw, None)
        edits = [(block - 2, b"abcd"), (block, b"xy")]
        image = old.patched(edits)
        with patch.object(daemon, "_reflink", return_value=False):
            base = daemon._publish(self.output, None, old, None, None, True)[-1]
            self.output.unlink()
            with patch.object(base, "write", wraps=base.write) as write:
                result = daemon._publish(self.output, old, image, edits, base, True)
            self.assertIs(write.call_args.args[1], image)
        self.assertEqual(result[:4], ("patch", 6, block * 2, 0))
        self.assertEqual(self.output.read_bytes(), raw[:block-2] + b"abxy" + raw[block+2:])

    def test_sparse_vector_writes_retry_short_counts_and_bound_batches(self):
        page, block = daemon._PAGE, daemon._BLOCK
        raw = (b"\x7fELF".ljust(page, b"x") + bytes(page)
               + b"y" * (4 * block + page) + bytes(page) + b"z" * 17)
        image = daemon.Image.capture(raw, None)
        calls = []
        write = os.pwritev

        def partial(fd, parts, offset):
            calls.append(len(parts))
            if len(calls) == 1:
                return write(fd, [parts[0][:17]], offset)
            if len(calls) == 3:
                return write(fd, [parts[0], parts[1][:13]], offset)
            return write(fd, parts, offset)

        with patch.object(daemon, "_IOV_MAX", 2), patch.object(os, "pwritev", partial):
            result = daemon._publish(self.output, None, image, None, None, False)
        self.assertEqual(result[0], "full")
        self.assertEqual(max(calls), 2)
        self.assertEqual(self.output.read_bytes(), raw)
        with patch.object(os, "pwritev", return_value=0):
            with self.assertRaisesRegex(OSError, "short ELF write"):
                daemon._publish(self.output, None, image, None, None, False)
        self.assertEqual(self.output.read_bytes(), raw)
        self.assertEqual(list(self.output.parent.glob(".rustle-*")), [])

    def test_block_snapshot_never_aliases_linker_memory(self):
        n = daemon._BLOCK
        data = bytearray(b"a" * (3*n+19))
        first = daemon.Image.capture(data, None)
        data[n+1] = 5
        second = daemon.Image.capture(data, first, 2*n-1, b"xy")
        self.assertIs(second.blocks[0], first.blocks[0])
        self.assertIs(second.blocks[-1], first.blocks[-1])
        expected = bytes(data[:2*n-1]) + b"xy" + bytes(data[2*n+1:])
        self.assertEqual(b"".join(second.blocks), expected)
        self.assertEqual(daemon._apply(b"".join(first.blocks),
                                       daemon._diff(first, second)), expected)
        data.clear()
        self.assertEqual(b"".join(first.blocks), b"a" * (3*n+19))
        self.assertEqual(b"".join(second.blocks), expected)
        with self.assertRaises(ValueError):
            daemon.Image.capture(b"a", first, 1, b"xy")

    def test_native_linker_patches_are_ordered_and_local(self):
        n = daemon._BLOCK
        raw = b"a" * (3*n+1)
        image = daemon.Image.capture(raw, None)
        result = image.patched([(n-1, b"abc"), (n, b"XY"), (0, b"z")])
        self.assertEqual(result.region(n-2, n+3), b"aaXYa")
        self.assertEqual(result.region(0, 1), b"z")
        self.assertIs(result.blocks[2], image.blocks[2])
        self.assertIs(result.blocks[-1], image.blocks[-1])
        for bad in [(-1, b"XX"), (len(raw), b"x"), (True, b"x"), (1, "text")]:
            with self.assertRaisesRegex(ValueError, "native linker patch"):
                image.patched([(1, b"b"), bad])
        self.assertEqual(image.region(0, len(raw)), raw)

    def test_image_update_roundtrip(self):
        original = bytes(65539)
        modified = bytearray(original)
        for offset in (0, 8191, 8192, 32767, 32768, 65538):
            modified[offset] = 42
        modified = bytes(modified)
        edits = daemon._diff(original, modified)
        self.assertEqual(daemon._apply(original, edits), modified)
        self.assertEqual(daemon._diff(original, original), [])
        with self.assertRaisesRegex(ValueError, "resized"):
            daemon._diff(original, modified[:-1])

    def test_missing_output_uses_private_base(self):
        self.compile({"entry": "1"})
        self.output.unlink()
        self.assertEqual(self.compile({"entry": "2"})["publish"], "patch")
        expected = FixtureLinker()({"entry": compile_constant("entry", "2")}, "entry")
        self.assertEqual(self.output.read_bytes(), expected.image)
        self.output.unlink()
        self.assertEqual(self.compile({"entry": "2"})["publish"], "full")
        self.assertEqual(self.output.read_bytes(), expected.image)

    def test_plain_linker_cannot_claim_incremental_link(self):
        cache = daemon.Cache(compile_constant, lambda objs, name: FixtureLinker()(objs, name).image)
        for number in ("1", "2"):
            stats = cache.build("dev", {"entry": number}, self.output)
            self.assertEqual((stats["link"], stats["publish"]), ("full", "full"))

    @unittest.skipUnless(platform.machine() == "x86_64" and platform.system() == "Linux", "ELF")
    def test_old_process_uses_old_image(self):
        self.compile({"entry": "42"})
        with subprocess.Popen([self.output], stdin=subprocess.PIPE) as old:
            try:
                stats = self.compile({"entry": "43"})
                new = subprocess.run([self.output], input=b"", timeout=5)
                self.assertEqual(new.returncode, 43)
                self.assertEqual((stats["link"], stats["publish"]), ("incremental", "patch"))
                self.assertEqual(stats["patch_bytes"], 6)
            finally:
                old.communicate(b"x", timeout=5)
            self.assertEqual(old.returncode, 42)


class StreamTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name) / "demo"
        self.start()

    def start(self):
        self.proc = subprocess.Popen(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, 'tests'); from test_daemon import *; "
             "daemon.serve_stream(sys.stdin.buffer, sys.stdout.buffer, compile_constant, FixtureLinker())"],
            cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        self.addCleanup(self.stop, self.proc)

    def stop(self, proc):
        if proc.poll() is None:
            proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0)

    def build(self, values):
        return daemon.build_stream(self.proc.stdout, self.proc.stdin, "dev", values, self.output)

    def test_delta_and_restart(self):
        values = {f"f{i}": str(i) for i in range(99)}
        values["entry"] = "42"
        self.assertEqual(self.build(values)["sent"], 100)
        values["entry"] = "43"
        with patch.object(daemon, "_send", wraps=daemon._send) as send:
            result = self.build(values)
            self.assertEqual(send.call_args_list[-1].kwargs["bodies"], {"entry": "43"})
        self.assertEqual((result["compiled"], result["reused"]), (1, 99))
        self.assertEqual(self.build(values)["sent"], 0)
        self.proc.kill()
        self.proc.communicate(timeout=5)
        self.start()
        self.assertEqual(self.build(values)["compiled"], 100)

    def test_rejected_delta_does_not_advance_generation(self):
        self.build({"entry": "1"})
        daemon._send(self.proc.stdin, op="begin", session="dev", hashes={"entry": "bad"},
                     output=str(self.output), deps={}, entry="entry")
        self.assertEqual(daemon._receive(self.proc.stdout)["need"], ["entry"])
        daemon._send(self.proc.stdin, op="finish", bodies={"entry": "2"})
        with self.assertRaisesRegex(RuntimeError, "manifest"):
            daemon._receive(self.proc.stdout)
        self.assertEqual(self.build({"entry": "1"})["generation"], 2)


class SocketTests(unittest.TestCase):
    transport = "auto"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name) / "app"
        self.sock = self.output.parent / "sock"
        self.start()

    def start(self):
        server = multiprocessing.Process(
            target=daemon.serve, args=(self.sock, compile_constant, FixtureLinker(), "test"),
            kwargs={"transport": self.transport},
        )
        server.start()
        self.server = server
        self.addCleanup(self.stop, server)
        for _ in range(500):
            try:
                response = daemon.control(self.sock, "status")
                self.assertEqual(response["identity"], "test")
                if response["pid"] == server.pid:
                    return
            except OSError:
                time.sleep(0.01)
        self.fail("server did not start")

    def stop(self, server):
        if server.is_alive():
            daemon.control(self.sock, "stop")
            server.join(3)
            self.assertEqual(server.exitcode, 0)

    def build(self, values):
        return daemon.build(self.sock, "dev", values, self.output, identity="test")

    def test_stale_identity(self):
        with daemon._channel(self.sock) as (reader, writer):
            daemon._send(writer, op="begin", identity="old")
            with self.assertRaisesRegex(RuntimeError, "stale daemon"):
                daemon._receive(reader)
        self.assertEqual(self.build({"entry": "1"})["generation"], 1)

    def test_python_client_pins_identity_at_begin(self):
        for expected in ("previous", None):
            with self.assertRaisesRegex(RuntimeError, "stale daemon"):
                daemon.build(self.sock, "dev", {"entry": "2"}, self.output, identity=expected)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.build({"entry": "1"})["generation"], 1)

    def test_socket_restart(self):
        self.build({"entry": "1"})
        self.server.kill()
        self.server.join(3)
        self.start()
        self.assertEqual(self.build({"entry": "1"})["compiled"], 1)

    def test_serialized_target(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.build, [{"entry": str(i)} for i in range(12)]))
        self.assertEqual(sorted(r["generation"] for r in results), list(range(1, 13)))
        last = next(i for i, result in enumerate(results) if result["generation"] == 12)
        self.assertEqual(self.build({"entry": str(last)})["publish"], "unchanged")


class PipeTests(SocketTests):
    transport = "fifo"


if __name__ == "__main__":
    unittest.main()

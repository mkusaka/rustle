"""Exercise idle executable preparation with real GNU ld and no reflinks."""
from contextlib import ExitStack
import errno
from io import BytesIO
import os
import shutil
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

import test_bfd_cache
from rustle import daemon, mixed


def status(server=None):
    cache = daemon.Cache(None, None)
    if server is not None:
        cache.mixed = server
    reader, writer = BytesIO(), BytesIO()
    daemon._send(reader, op="status")
    reader.seek(0)
    daemon._process(cache, reader, writer)
    writer.seek(0)
    return daemon._receive(writer)["prewrite"]


class PrewriteStatus(unittest.TestCase):
    def test_status_before_first_link_and_during_request(self):
        with patch.dict(os.environ, RUSTLE_SYNC="1", RUSTLE_PREWRITE="1"):
            initial = status()
            self.assertEqual(initial, dict(enabled=True, busy=False, completed_images=0,
                                           completed_bytes=0, published_images=0,
                                           published_bytes=0, failed_attempts=0))
            server = mixed.Mixed(None)
            with server.link_lock:
                self.assertTrue(status(server)["busy"])
            self.assertEqual(status(server), initial)
        with patch.dict(os.environ, RUSTLE_PREWRITE="0"):
            self.assertFalse(status()["enabled"])
            self.assertFalse(status(mixed.Mixed(None))["enabled"])


@unittest.skipUnless(shutil.which("gcc") and shutil.which("ld.bfd"), "requires GNU binutils")
class Prewrite(unittest.TestCase):
    # Reuse the real two-object fixture without inheriting all its tests.
    assemble = test_bfd_cache.BfdCache.assemble
    leaf = test_bfd_cache.BfdCache.leaf
    link = test_bfd_cache.BfdCache.link
    real_link = test_bfd_cache.BfdCache.real_link
    record = test_bfd_cache.BfdCache.record

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, RUSTLE_PREWRITE="1", RUSTLE_SYNC="1"))
        stack.enter_context(patch.object(mixed, "_reflink", return_value=False))
        stack.enter_context(patch.object(daemon, "_reflink", return_value=False))
        test_bfd_cache.BfdCache.setUp(self)
        if not hasattr(os, "O_TMPFILE"):
            self.skipTest("requires anonymous Linux files")
        try:
            fd = os.open(self.root, os.O_TMPFILE | os.O_RDWR, 0o600)
            with os.fdopen(fd, "w+b") as file:
                os.fdatasync(file.fileno())
                directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.link(f"/proc/self/fd/{fd}", "check", dst_dir_fd=directory, follow_symlinks=True)
                finally:
                    os.close(directory)
            (self.root / "check").unlink()
        except OSError as exc:
            if exc.errno in (errno.EOPNOTSUPP, errno.EINVAL, errno.ENOENT, errno.EPERM, errno.EXDEV):
                self.skipTest("filesystem lacks O_TMPFILE or /proc linkat")
            raise
        self.addCleanup(self.close_prepared)

    def close_prepared(self):
        slot = self.idle()
        if slot is not None:
            slot[1].close()

    def idle(self):
        if self.server.prewrite is None:
            return None
        deadline = time.monotonic() + 5
        while self.server.prewrite.busy:
            if time.monotonic() >= deadline:
                self.fail("prewrite worker did not finish")
            time.sleep(0.005)
        return self.server.prewrite.ready

    def ready(self):
        slot = self.idle()
        self.assertIsNotNone(slot)
        image, file, count = slot
        self.assertIs(image, self.server.images[self.output][1])
        self.assertEqual(os.fstat(file.fileno()).st_nlink, 0)
        self.assertGreater(count, 0)
        return count

    def result(self, code, path=None):
        self.assertEqual(subprocess.run([path or self.output], timeout=10).returncode, code)

    def test_consume_and_replace_only_after_sync(self):
        self.record()
        count = self.ready()
        old = self.root / "prior"
        os.link(self.output, old)
        self.output.unlink()  # Cargo can remove the executable before a relink.
        self.leaf(43)
        with patch.object(os, "fsync", wraps=os.fsync) as barrier:
            event = self.link()
            barrier.assert_called_once()
        self.assertEqual(event["prepared_bytes"], count)
        self.assertEqual((event["copied_bytes"], event["cloned_bytes"]), (0, 0))
        self.result(42, old)
        self.result(43)
        next_count = self.ready()
        totals = status(self.server)
        self.assertEqual(totals, dict(enabled=True, busy=False, completed_images=2,
                                     completed_bytes=count + next_count, published_images=1,
                                     published_bytes=count, failed_attempts=0))
        before = self.output.stat()
        with patch.object(os, "fsync", wraps=os.fsync) as barrier:
            unchanged = self.link()
            barrier.assert_not_called()
        self.assertEqual(unchanged["publish"], "unchanged")
        self.assertEqual(unchanged["prepared_bytes"], 0)
        self.assertTrue(os.path.samestat(before, self.output.stat()))
        self.assertEqual(status(self.server), totals)

    def test_final_sync_failure_preserves_old_executable(self):
        self.record()
        self.ready()
        before = set(self.root.iterdir())
        self.leaf(43)
        with patch.object(os, "fsync", side_effect=OSError(errno.EIO, "sync failed")):
            with self.assertRaises(OSError):
                self.link()
        self.assertEqual(set(self.root.iterdir()), before)
        totals = status(self.server)
        self.assertEqual(totals["completed_images"], 1)
        self.assertEqual(totals["published_bytes"], 0)
        self.assertEqual(totals["failed_attempts"], 1)
        self.result(42)
        self.assertTrue(self.link()["hit"])
        self.result(43)

    def test_failed_preparation_falls_back(self):
        with patch.object(os, "fdatasync", side_effect=OSError(errno.EIO, "prep failed")):
            self.record()
            self.assertIsNone(self.idle())
        self.assertEqual(status(self.server)["completed_bytes"], 0)
        self.assertEqual(status(self.server)["failed_attempts"], 1)
        self.leaf(43)
        event = self.link()
        self.assertEqual(event["prepared_bytes"], 0)
        self.assertGreater(event["copied_bytes"], 0)
        self.result(43)

    def test_linkat_unavailable_falls_back(self):
        self.record()
        self.ready()
        self.leaf(43)
        with patch.object(os, "link", side_effect=OSError(errno.EXDEV, "no linkat")):
            event = self.link()
        self.assertEqual(event["prepared_bytes"], 0)
        self.assertGreater(event["copied_bytes"], 0)
        self.result(43)
        self.idle()
        totals = status(self.server)
        self.assertEqual(totals["failed_attempts"], 1)
        self.assertEqual(totals["published_images"], 0)
        self.assertEqual(totals["completed_images"], 2)

    def test_no_sync_skips_preparation(self):
        with patch.dict(os.environ, RUSTLE_SYNC="0"), \
                patch.object(os, "fdatasync", wraps=os.fdatasync) as prep, \
                patch.object(os, "fsync", wraps=os.fsync) as barrier:
            self.server = mixed.Mixed(None)
            self.record()
            self.leaf(43)
            event = self.link()
            self.assertIsNone(self.idle())
            self.assertFalse(status(self.server)["enabled"])
            prep.assert_not_called()
            barrier.assert_not_called()
        self.assertEqual(event["prepared_bytes"], 0)
        self.result(43)

    def test_late_generation_never_blocks_or_replaces_current_bytes(self):
        self.delayed_generation(fail_first=False)

    def test_late_failed_sync_still_prepares_latest_generation(self):
        self.delayed_generation(fail_first=True)

    def delayed_generation(self, *, fail_first):
        entered = threading.Event()
        release = threading.Event()
        timeout = threading.Event()
        sync = os.fdatasync

        def delayed(fd):
            if not entered.is_set():
                entered.set()
                if not release.wait(5):
                    timeout.set()
                if fail_first:
                    raise OSError(errno.EIO, "late sync failure")
            sync(fd)

        with patch.object(os, "fdatasync", side_effect=delayed):
            try:
                self.record()
                self.assertTrue(entered.wait(5))
                self.assertTrue(status(self.server)["busy"])
                self.assertEqual(status(self.server)["completed_images"], 0)
                self.leaf(43)
                event = self.link()
                self.assertFalse(timeout.is_set())
                self.assertEqual(event["prepared_bytes"], 0)
                self.result(43)
                # A second fallback supersedes 43. Do not enqueue every edit.
                self.leaf(44)
                self.assertEqual(self.link()["prepared_bytes"], 0)
                self.result(44)
                self.assertFalse(timeout.is_set())
            finally:
                release.set()
                self.idle()
        # The worker must have skipped 43 and prepared the current image.
        count = self.ready()
        completed = 1 if fail_first else 2
        self.assertEqual(status(self.server)["completed_images"], completed)
        self.output.unlink()
        with patch.object(os, "fsync", wraps=os.fsync) as barrier:
            event = self.link()
            barrier.assert_called_once()
        self.assertEqual(event["prepared_bytes"], count)
        self.assertEqual(event["copied_bytes"], 0)
        self.result(44)
        self.idle()
        totals = status(self.server)
        self.assertEqual(totals["completed_images"], completed + 1)
        self.assertEqual(totals["published_images"], 1)
        self.assertEqual(totals["failed_attempts"], int(fail_first))

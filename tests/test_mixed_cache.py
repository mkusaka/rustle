"""Hosted linker cache checks without invoking the compiler or linker."""
from io import BytesIO
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from rustle import mixed
from rustle.daemon import _receive, _send


def member(name, data):
    header = f"{name:<16}{0:<12}{0:<6}{0:<6}{644:<8}{len(data):<10}" + "`\n"
    return header.encode() + data + (b"\n" if len(data) % 2 else b"")


def archive(metadata=b"meta", native=b"body", name="a.rcgu.o/"):
    meta = member("lib.rmeta/", metadata)
    # The GNU symbol index points to the member header, after the metadata.
    def index(offset):
        return member("/", struct.pack(">II", 1, offset) + b"answer\0")
    offset = 8 + len(index(0)) + len(meta)
    return b"!<arch>\n" + index(offset) + meta + member(name, b"\x7fELF" + native)


class MixedCache(unittest.TestCase):
    def test_compact_and_legacy_code_replies(self):
        server = mixed.Mixed(None)
        server.leaves.update(a=b"\x00\xff", b=b"\x10")
        for flags, field, data in [
            ({}, "code", [[0, 255], [16], [0, 255]]),
            ({"hex": True}, "code_hex", ["00ff", "10", "00ff"]),
        ]:
            reader, writer = BytesIO(), BytesIO()
            _send(reader, op="finish", bodies=[], **flags)
            reader.seek(0)
            server.bodies({"hashes": ["a", "b", "a"]}, reader, writer)
            writer.seek(0)
            self.assertEqual(_receive(writer)["need"], [])
            self.assertEqual(_receive(writer)[field], data)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.cc = self.root / "cc"
        self.cc.write_bytes(b"driver")
        self.cc.chmod(0o700)
        self.lld = self.root / "gcc-ld" / "ld.lld"
        self.lld.parent.mkdir()
        self.linker = self.root / "rust-lld"
        self.lld.write_bytes(b"wrapper")
        self.linker.write_bytes(b"linker")
        self.leaf = self.root / "app.rustle_quick.rcgu.o"
        self.leaf.write_bytes(b"\x7fELFabcA")
        self.output = self.root / "app"
        self.msg = dict(cwd=str(self.root), env=[str(self.root)] + [None]*6,
                        args=["-fuse-ld=lld", "-B" + str(self.lld.parent),
                              str(self.leaf), "-o", str(self.output)])
        # The last byte represents the only relocation-free function. The
        # real ELF parser and generated objects are exercised by test_hosted_link.
        symbols = patch.object(mixed, "symbols", return_value=[(b"_Ranswer", 7, 1)])
        symbols.start()
        self.addCleanup(symbols.stop)

    def test_depfile_tracks_only_implicit_inputs(self):
        runtime = self.root / "libc.so"
        runtime.write_bytes(b"runtime")
        startup = self.root / "crt1.o"
        startup.write_bytes(b"startup")
        text = (f"{self.output}: \\\n {self.leaf} \\\n {runtime} \\\n {startup}\n\n"
                f"{self.leaf}:\n{runtime}:\n{startup}:\n")
        deps = mixed.dependencies(text, self.msg["args"])
        self.assertEqual(set(deps), {runtime, startup})
        self.leaf.write_bytes(b"\x7fELFabcB")
        self.assertTrue(mixed.unchanged(deps))
        # Replacement with unchanged length and mtime still changes identity.
        replacement = self.root / "new"
        replacement.write_bytes(b"changed")
        now = runtime.stat().st_mtime_ns
        os.utime(replacement, ns=(now, now))
        replacement.replace(runtime)
        self.assertFalse(mixed.unchanged(deps))
        deps = mixed.dependencies(text, self.msg["args"])
        startup.unlink()
        self.assertFalse(mixed.unchanged(deps))

    def test_unusable_dependencies_disable_reuse(self):
        for text in ("", f"app:\n {self.leaf}\n", "app:\n relative.o\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                mixed.dependencies(text, self.msg["args"])

    def test_leaf_edit_retains_key_but_tool_changes_invalidate_it(self):
        _, key, code = mixed.manifest(self.msg)
        self.leaf.write_bytes(b"\x7fELFabcB")
        _, current, updated = mixed.manifest(self.msg)
        self.assertEqual(current, key)
        self.assertNotEqual(updated, code)
        for path in (self.cc, self.lld, self.linker):
            with self.subTest(tool=path.name):
                path.write_bytes(b"replacement binary")
                _, changed, _ = mixed.manifest(self.msg)
                self.assertNotEqual(changed, current)
                current = changed

    def test_native_object_is_always_checked_even_in_quick_named_directory(self):
        directory = self.root / "code.rustle_quick.tmp"
        directory.mkdir()
        obj = directory / "regular.o"
        obj.write_bytes(b"\x7fELFabcA")
        self.msg["args"].append(str(obj))
        before = mixed.manifest(self.msg)
        obj.write_bytes(b"\x7fELFabcB")
        after = mixed.manifest(self.msg)
        self.assertNotEqual(before[1], after[1])
        self.assertEqual(before[2], after[2])
        for invalid in ["relative.o", str(directory / ".o")]:
            self.msg["args"][-1] = invalid
            with self.assertRaises(ValueError):
                mixed.manifest(self.msg)

    def test_archive_metadata_is_not_native_code(self):
        lib = self.root / "libdemo.rlib"
        self.msg["args"].append(str(lib))
        lib.write_bytes(archive())
        before = mixed.manifest(self.msg)
        lib.write_bytes(archive(metadata=b"longer metadata"))
        self.assertEqual(before, mixed.manifest(self.msg))
        lib.write_bytes(archive(native=b"edit"))
        self.assertNotEqual(before, mixed.manifest(self.msg))

    def test_quick_member_with_gnu_long_name(self):
        lib = self.root / "libdemo.rlib"
        names = member("//", b"demo.rustle_quick.rcgu.o/\n")
        offset = 8 + len(member("/", bytes(8) + b"_Ranswer\0")) + len(names)
        index = member("/", struct.pack(">II", 1, offset) + b"_Ranswer\0")

        def read(body):
            raw = b"!<arch>\n" + index + names + member("/0", b"\x7fELF" + body)
            lib.write_bytes(raw)
            code = {}
            key = mixed.archive_key(lib, code)
            self.assertEqual(lib.read_bytes(), raw)
            self.assertEqual(code, {b"_Ranswer": body[-1:]})
            return key

        original = read(b"abcA")
        self.assertEqual(original, read(b"abcB"))
        self.assertNotEqual(original, read(b"xyzA"))

    def test_unsupported_archives_request_real_link_without_recording(self):
        lib = self.root / "libdemo.rlib"
        self.msg["args"].append(str(lib))
        server = mixed.Mixed(None)
        for data in (b"!<thin>\n", archive()[:-1], archive(name="foreign.o/"),
                     b"!<arch>\n" + member("/", struct.pack(">II", 1, 0))):
            with self.subTest(size=len(data)):
                lib.write_bytes(data)
                writer = BytesIO()
                server.link(self.msg, BytesIO(), writer)
                writer.seek(0)
                reply = _receive(writer)
                self.assertFalse(reply["hit"])
                self.assertFalse(reply["record"])
                self.assertFalse(server.images)

    def test_dependency_change_forces_relink_before_patching(self):
        runtime = self.root / "crt1.o"
        runtime.write_bytes(b"startup")
        server = mixed.Mixed(None)
        self.output.write_bytes(b"\x7fELFabcA")
        self.output.chmod(0o700)

        def link():
            reader, writer = BytesIO(), BytesIO()
            _send(reader, op="linked", deps=f"{self.output}: \\\n {runtime}\n\n{runtime}:\n")
            reader.seek(0)
            server.link(self.msg, reader, writer)
            writer.seek(0)
            return _receive(writer)

        self.assertTrue(link()["record"])
        self.assertIn(self.output, server.images)
        self.leaf.write_bytes(b"\x7fELFabcB")
        self.output.unlink()
        self.assertTrue(link()["hit"])
        self.assertEqual(self.output.read_bytes(), b"\x7fELFabcB")
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o700)
        self.leaf.write_bytes(b"\x7fELFabcC")
        runtime.write_bytes(b"changed startup")
        self.assertTrue(link()["record"])
        self.assertEqual(self.output.read_bytes(), b"\x7fELFabcB")

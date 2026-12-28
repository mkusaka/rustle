"""Conservative GNU ld.bfd dependency tracking and a real Quick-sized edit."""
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from rustle import mixed
from rustle.daemon import _receive, _send


@unittest.skipUnless(shutil.which("gcc") and shutil.which("ld.bfd"), "requires GNU binutils")
class BfdCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.output = self.root / "app"
        self.quick = self.root / "leaf.rustle_quick.rcgu.o"
        self.main = self.root / "main.o"
        self.lib = self.root / "rustlib/host/lib"
        self.lib.mkdir(parents=True)
        self.msg = dict(cwd=str(self.root), compiler="gcc", unsafe_env=False,
                        env=[os.environ["PATH"]] + [None] * 6,
                        args=["-m64", str(self.main), str(self.quick), "-L", str(self.lib),
                              "-Wl,--as-needed", "-lgcc_s", "-lc", "-o", str(self.output),
                              "-pie", "-nodefaultlibs", "-fuse-ld=bfd"])
        self.server = mixed.Mixed(None)

    def assemble(self, path, source):
        subprocess.run(["as", "--64", "-o", path, "-"], input=source + '\n.section .note.GNU-stack,"",@progbits\n',
                       text=True, capture_output=True, check=True, timeout=10)

    def leaf(self, number, extra=""):
        self.assemble(self.quick, f""".text
.global _Ranswer
.type _Ranswer,@function
_Ranswer: mov ${number}, %eax
ret
.size _Ranswer, .-_Ranswer
{extra}
""")

    def link(self, deps="", **changes):
        reader, writer = BytesIO(), BytesIO()
        _send(reader, op="linked", deps=deps)
        reader.seek(0)
        self.server.link({**self.msg, **changes}, reader, writer)
        writer.seek(0)
        return _receive(writer)

    def real_link(self):
        deps = self.root / "inputs"
        subprocess.run(["gcc", *self.msg["args"], "-Wl,--build-id=none",
                        "-Xlinker", "--dependency-file", "-Xlinker", deps],
                       cwd=self.root, capture_output=True, check=True, timeout=20)
        return deps.read_text()

    def record(self, main="jmp _Ranswer"):
        self.assemble(self.main, ".text\n.global main\nmain: " + main)
        self.leaf(42)
        text = self.real_link()
        self.assertTrue(self.link(text)["record"])
        self.assertIn(self.output, self.server.images)
        return text

    def test_debug_relocations_keep_code_patchable(self):
        debug = '.section .debug_line,"",@progbits\n.quad .text\n.section .debug_info,"",@progbits\n.long .debug_line'
        self.assemble(self.main, ".text\n.global main\nmain: jmp _Ranswer")
        self.leaf(42, debug)
        self.assertTrue(self.link(self.real_link())["record"])
        self.leaf(43, debug)
        self.assertTrue(self.link()["hit"])
        self.assertEqual(subprocess.run([self.output], timeout=10).returncode, 43)
        self.leaf(44, debug.replace(".quad .text", ".quad .text+1"))
        self.assertFalse(self.link()["hit"])

    def test_reject_other_relocations(self):
        for section in (".text", ".data", '.section .debug_line,"a",@progbits',
                        '.section .debug_other,"",@progbits'):
            with self.subTest(section=section):
                self.leaf(42, section + "\n.quad .text")
                with self.assertRaises(ValueError):
                    mixed.object_key(self.quick.read_bytes(), True, {})
        self.leaf(42, '.section .debug_info,"",@progbits\n.long .text-.')
        with self.assertRaises(ValueError):
            mixed.object_key(self.quick.read_bytes(), True, {})

    def test_patch_and_search_shadow(self):
        self.record()
        old = self.root / "old"
        os.link(self.output, old)
        self.leaf(43)
        event = self.link()
        self.assertTrue(event["hit"])
        self.assertEqual(event["changed"], 1)
        for path, code in ((old, 42), (self.output, 43)):
            self.assertEqual(subprocess.run([path], timeout=10).returncode, code)
        # A new file earlier on the search path shadows a recorded libc.
        (self.lib / "libc.so").touch()
        self.assertFalse(self.link()["hit"])

    def test_dangling_search_symlink_becomes_a_library(self):
        script = self.root / "new-input"
        (self.lib / "libc.so").symlink_to(script)
        text = self.record("mov $-42,%edi; jmp abs@PLT")
        self.assertEqual(subprocess.run([self.output], timeout=10).returncode, 42)
        self.assertTrue(self.link()["hit"])
        before = mixed.stamp(self.lib)
        deps = mixed.bfd_dependencies(text, self.msg["args"], self.output)
        libc = next(p for p in deps if p.name == "libc.so")
        override = self.root / "override.o"
        self.assemble(override, ".text\n.global abs\nabs: mov $43,%eax; ret")
        script.write_text(f'INPUT("{override}" "{libc}")')
        self.assertEqual(mixed.stamp(self.lib), before)
        self.assertFalse(self.link()["hit"])
        self.real_link()
        self.assertEqual(subprocess.run([self.output], timeout=10).returncode, 43)

    def test_native_object_and_flags_invalidate(self):
        self.record()
        self.assertTrue(self.link()["hit"])
        for flag in ("-Wl,--strip-debug", "-Wl,--gc-sections", "-Wl,-Bstatic"):
            self.assertFalse(self.link(args=[*self.msg["args"], flag])["hit"])
        self.assertFalse(self.link(args=[*self.msg["args"], "-Wl,-rpath,."])["record"])
        self.assemble(self.main, ".text\n.global main\nmain: mov $44,%eax; ret")
        self.assertFalse(self.link()["hit"])
        self.real_link()
        self.assertEqual(subprocess.run([self.output], timeout=10).returncode, 44)

    def test_local_rlib_native_member_changes(self):
        archive = self.root / "helper.rlib"
        member = self.root / "helper.rcgu.o"
        self.msg["args"].insert(3, str(archive))

        def replace(value):
            self.assemble(member, f".text\n.global helper\nhelper: mov ${value},%eax; ret")
            subprocess.run(["ar", "rcs", archive, member], check=True, timeout=10, capture_output=True)

        replace(42)
        self.record("jmp helper")
        self.assertTrue(self.link()["hit"])
        self.assertEqual(subprocess.run([self.output], timeout=10).returncode, 42)
        before = archive.stat()
        replace(43)
        os.utime(archive, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(archive.stat().st_size, before.st_size)
        self.assertFalse(self.link()["hit"])
        self.real_link()
        self.assertEqual(subprocess.run([self.output], timeout=10).returncode, 43)

    def test_reject_thin_and_malformed_rlibs(self):
        self.assemble(self.main, ".text\n.global main\nmain: jmp _Ranswer")
        self.leaf(42)
        for directory in (self.root, self.lib):
            archive = directory / "helper.rlib"
            args = self.msg["args"].copy()
            args.insert(3, str(archive))
            for header in (b"!<thin>\n", b"badheader", b"!<ar"):
                with self.subTest(sysroot=directory == self.lib, header=header):
                    archive.write_bytes(header)
                    event = self.link(args=args)
                    self.assertFalse(event["record"])
                    self.assertEqual(event["reason"], "unsupported")
        # A local archive with valid magic and a truncated member also fails.
        archive = self.root / "helper.rlib"
        archive.write_bytes(b"!<arch>\ntruncated")
        self.assertFalse(self.link(args=[*self.msg["args"], str(archive)])["record"])

    def test_sysroot_rlib_replacement_invalidates_link(self):
        archive = self.lib / "libhelper.rlib"
        member = self.root / "helper.o"
        # Exclude the library search directory stamp: the archive's own
        # identity must suffice even if the caller only supplies its path.
        self.msg["args"][3:5] = [str(archive)]
        self.assemble(member, ".text\n.global helper\nhelper: mov $42,%eax; ret")
        subprocess.run(["ar", "rcs", archive, member], check=True, timeout=10, capture_output=True)
        self.record("jmp helper")
        self.assertTrue(self.link()["hit"])
        original = archive.stat()
        other = self.lib / "replacement"
        shutil.copy2(archive, other)
        other.replace(archive)
        self.assertEqual(original.st_mtime_ns, archive.stat().st_mtime_ns)
        self.assertFalse(self.link()["hit"])
        with archive.open("r+b") as file:
            file.write(b"!<thin>\n")
        self.assertFalse(self.link()["record"])

    def test_first_edit_uses_private_clone_when_available(self):
        # Emulate ioctl semantics on filesystems without native CoW.
        def clone(dst, src):
            dst.write(os.pread(src.fileno(), os.fstat(src.fileno()).st_size, 0))
            dst.flush()
            dst.seek(0)
            return True

        with patch.object(mixed.fcntl, "FICLONE", 1, create=True), \
                patch.object(mixed, "_reflink", clone), patch("rustle.daemon._reflink", clone):
            self.record()
            size = self.output.stat().st_size
            self.output.write_bytes(b"replaced externally")
            self.output.unlink()
            self.leaf(43)
            event = self.link()
            self.assertTrue(event["hit"])
            self.assertEqual(event["cloned_bytes"], size)
            self.assertEqual(event["copied_bytes"], 0)
            self.assertEqual(subprocess.run([self.output], timeout=10).returncode, 43)

    def test_recheck_cached_discovery_and_runtime_paths(self):
        cache = {}
        runtime = self.root / "runtime"
        self.msg["env"][2] = str(runtime)
        with patch.object(mixed, "discover_bfd", wraps=mixed.discover_bfd) as discover:
            original = mixed.bfd_tools(self.msg, cache)
            self.assertEqual(original, mixed.bfd_tools(self.msg, cache))
            runtime.mkdir()
            self.assertNotEqual(original, mixed.bfd_tools(self.msg, cache))
            self.assertEqual(discover.call_count, 1)
            # Simulate a previously absent system search directory appearing.
            cache[runtime] = None
            mixed.bfd_tools(self.msg, cache)
            self.assertEqual(discover.call_count, 2)

    def test_warm_manifest_rechecks_files_without_relisting(self):
        runtime = self.root / "runtime"
        runtime.mkdir()
        self.msg["env"][2] = str(runtime)
        target = self.root / "outside"
        (runtime / "libshadow.so").symlink_to(target)
        archive = self.lib / "libshadow.a"
        archive.write_bytes(b"before")
        self.record()
        before = mixed.stamp(runtime), mixed.stamp(self.lib)
        with patch.object(mixed.os, "listdir", wraps=os.listdir) as listing:
            self.assertTrue(self.link()["hit"])
            target.touch()
            self.assertFalse(self.link()["hit"])
            target.unlink()
            self.assertTrue(self.link()["hit"])
            archive.write_bytes(b"after")
            self.assertFalse(self.link()["hit"])
            self.assertEqual(before, (mixed.stamp(runtime), mixed.stamp(self.lib)))
            self.assertNotIn(runtime, [c.args[0] for c in listing.call_args_list])
            self.assertNotIn(self.lib, [c.args[0] for c in listing.call_args_list])
            (runtime / "libnew.so").touch()
            self.assertFalse(self.link()["hit"])
            self.assertIn(runtime, [c.args[0] for c in listing.call_args_list])

    def test_search_cache_eviction_and_system_filter(self):
        cache = self.server.search_cache
        custom = self.lib / "libcustom.so"
        custom.touch()
        self.assertNotIn(custom, mixed.search_inputs(self.lib, system=True, cache=cache))
        self.assertIn(custom, mixed.search_inputs(self.lib, cache=cache))
        for i in range(36):
            directory = self.root / str(i)
            directory.mkdir()
            mixed.search_inputs(directory, cache=cache)
        self.assertLessEqual(len(cache), 32)
        self.assertEqual(mixed.search_inputs(self.lib), mixed.search_inputs(self.lib, cache=cache))

    def test_reject_partial_dependency_rules(self):
        text = self.record()
        deps = mixed.bfd_dependencies(text, self.msg["args"], self.output)
        self.assertTrue({"crti.o", "libc.so", "libc.so.6"} <= {p.name for p in deps})
        self.assertNotIn(self.quick, deps)
        for bad in (text.partition("\n\n")[0], text.replace(str(self.quick), "relative.o"),
                    text.replace(str(self.output), "wrong"), text[:-4]):
            with self.assertRaises(ValueError):
                mixed.bfd_dependencies(bad, self.msg["args"], self.output)

    def test_reject_ambiguous_driver_environment(self):
        env = self.msg["env"]
        for index in (1, 3, 4, 5):
            override = env.copy()
            override[index] = str(self.root)
            self.assertFalse(self.link(env=override)["record"])
        self.assertFalse(self.link(unsafe_env=True)["record"])
        self.assertFalse(self.link(env=[".:" + env[0], *env[1:]])["record"])
        self.assertFalse(self.link(compiler="cc")["record"])
        for tool in ("gcc", "ld.bfd"):
            replacement = self.root / tool
            replacement.touch(mode=0o755)
            self.assertFalse(self.link(env=[str(self.root) + ":" + env[0], *env[1:]])["record"])
            replacement.unlink()

"""Exercise the installed-tool audit with GNU ELF and archive fixtures."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "tools/audit-native.py"
module = runpy.run_path(str(SCRIPT))
audit = module["audit"]
AuditError = module["AuditError"]
TARGET = module["TARGET"]


def build(*args, source=""):
    result = subprocess.run(args, text=True, capture_output=True, input=source)
    if result.returncode:
        raise AssertionError("Native audit fixture failed to build")


class NativeAudit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "private-directory"
        self.host = self.root / "host"
        self.product = self.root / "portable"
        self.target = self.host / "lib/rustlib" / TARGET
        self.std = self.product / "sysroot/lib/rustlib" / TARGET / "lib"
        self.plugin = self.target / "codegen-backends/librustc_codegen_cranelift.so"
        for folder in (self.host / "bin", self.plugin.parent, self.target / "lib", self.std):
            folder.mkdir(parents=True)
        self.obj = self.root / "native.o"
        build("gcc", "-x", "c", "-c", "-", "-o", self.obj, source="int example;")
        for lib in (self.host / "lib/librustc_driver.so", self.plugin,
                    self.product / "librustc_codegen_rustle.so"):
            shutil.copy(self.obj, lib)
        for exe in (self.host / "bin/cargo", self.host / "bin/rustc", self.host / "bin/rustdoc",
                    self.product / "cargo-rustle", self.product / "rustle-rustc"):
            shutil.copy(self.obj, exe)
            exe.chmod(0o755)
        for folder in (self.std, self.target / "lib"):
            build("gcc-ar", "crs", folder / "libstd-test.rlib", self.obj)

    def test_only_installed_ohm_accepts_exact_runtime_sources(self):
        plugin = self.host / "lib/rustle/librustc_codegen_rustle.so"
        plugin.parent.mkdir()
        shutil.copy(self.obj, plugin)
        for program in ("cargo-rustle", "rustle-rustc"):
            shutil.copy(self.product / program, self.host / "bin" / program)
        self.assertEqual(len(set(module["OHM_RUNTIME"])), 20)
        for relative in module["OHM_RUNTIME"]:
            path = self.host / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(SCRIPT.parents[1] / relative, path)
            path.chmod(0o755)
        audit(ohm=self.host)
        with self.assertRaisesRegex(AuditError, "unrecognized-artifact"):
            audit(host=self.host)
        with self.assertRaises(AuditError):
            audit(host=self.host, ohm=self.host)
        extra = self.host / "bin/other"
        shutil.copy(self.host / "bin/rustle-wrapper", extra)
        with self.assertRaisesRegex(AuditError, "unrecognized-artifact"):
            audit(ohm=self.host)
        extra.unlink()
        script = self.host / "tools/xray.py"
        script.chmod(0o644)
        script.write_bytes(b"x" * script.stat().st_size)
        with self.assertRaisesRegex(AuditError, "unexpected-ohm-source"):
            audit(ohm=self.host)
        script.unlink()
        with self.assertRaisesRegex(AuditError, "unexpected-ohm-source"):
            audit(ohm=self.host)
        script.symlink_to(SCRIPT.parents[1] / "tools/xray.py")
        with self.assertRaisesRegex(AuditError, "unexpected-ohm-source"):
            audit(ohm=self.host)

    def test_path_fallbacks_without_loader_diagnostics(self):
        commands = self.root / "installed tools"
        commands.mkdir()
        guard = self.root / "command guard"
        names = ("clang-91", "llvm-ar", "x86_64-linux-gnu-ld.lld-18")
        for name in names:
            tool = commands / name
            tool.write_text("#!/bin/sh\nexit 0\n")
            tool.chmod(0o755)
        (commands / "cc").symlink_to("clang-91")
        (commands / "as").symlink_to("clang-91")
        (commands / "gcc-nm").symlink_to("llvm-ar")
        env = {"PATH": str(commands)}
        subprocess.run([sys.executable, SCRIPT, "--guard-path", guard], env=env, check=True)
        self.assertFalse((guard / "llvm-config").exists())
        self.assertFalse((guard / "gcc").exists())
        self.assertTrue((guard / "as").exists())
        self.assertTrue((guard / "gcc-nm").exists())
        env["PATH"] = os.pathsep.join([str(guard), str(commands)])
        for name in (*names, "cc", "rustc", "rustdoc", "cargo", "rustup"):
            result = subprocess.run([name, "--version"], env=env)
            self.assertEqual(result.returncode, 99)
            marker = "llvm-called" if name in names or name == "cc" else "called"
            (guard / marker).unlink()

    def test_prefixed_and_shadowed_binutils(self):
        first = self.root / "first"
        second = self.root / "second"
        first.mkdir()
        second.mkdir()
        tool = second / "llvm-objdump-19"
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
        aliases = ("objdump", "x86_64-linux-gnu-objcopy", TARGET + "-strip")
        for name in (*aliases, "readelf"):
            (second / name).symlink_to(tool.name)
        # The earlier GNU readelf wins, regardless of the LLVM shadow.
        (first / "readelf").write_text("#!/bin/sh\nexit 0\n")
        (first / "readelf").chmod(0o755)
        guard = self.root / "guard"
        env = {"PATH": os.pathsep.join(map(str, (first, second)))}
        subprocess.run([sys.executable, SCRIPT, "--guard-path", guard], env=env, check=True)
        self.assertFalse((guard / "readelf").exists())
        for name in aliases:
            self.assertTrue((guard / name).is_file())

    def test_alternatives_rejected_before_audit_or_reseed_probe(self):
        # Neither the inspector nor the first GCC plugin probe can rely
        # on the subsequent compiler-process loader audit.
        marker = self.root / "invoked"
        for alias, target in (("readelf", "llvm-readelf-19"), ("gcc", "clang-19")):
            fake = self.root / target
            fake.write_text('#!/bin/sh\n: > "$MARKER"\nexit 1\n')
            fake.chmod(0o755)
            (self.root / alias).symlink_to(target)
        env = dict(os.environ, MARKER=str(marker),
                   PATH=os.pathsep.join((str(self.root), os.environ["PATH"])))
        for cmd, message in (
            ([sys.executable, SCRIPT, "--host", self.host], "requires GNU readelf"),
            (["bash", SCRIPT.with_name("reseed-portable.sh"), self.host, self.root / "out"],
             "Expected GNU gcc"),
        ):
            result = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)
            self.assertFalse(marker.exists())
            self.assertEqual(result.returncode, 1)
            self.assertIn(message, result.stderr)
            self.assertNotIn(str(self.root), result.stderr)

    def test_clean_products_and_source_fixtures(self):
        source = self.host / "lib/rustlib/src/vendor"
        source.mkdir(parents=True)
        (source / "unused.a").write_bytes(b"BC\xc0\xde")
        (self.std / "libstd-test.rmeta").write_bytes(b"rust\0")
        (self.plugin.parent / "plugin.so.rustc-version").write_text("version")
        audit(host=self.host, portable=self.product)

    def test_static_and_undefined_llvm_symbols(self):
        build("gcc", "-x", "c", "-c", "-", "-o", self.std / "strings.o",
              source='const char *LLVMContextCreateExample = "LLVMContextCreate";')
        audit(host=self.host, portable=self.product)
        build("gcc", "-x", "c", "-c", "-", "-o", self.plugin,
              source="void LLVMContextCreate(void) {}")
        build("gcc", "-x", "c", "-c", "-", "-o", self.std / "private.o",
              source="extern void LLVMRunPasses(void); void invoke(void) { LLVMRunPasses(); }")
        member = self.root / "private-member.o"
        build("gcc", "-x", "c", "-c", "-", "-o", member,
              source="void _ZN4llvm11LLVMContextC1Ev(void) {}")
        build("gcc-ar", "crs", self.std / "libstd-test.rlib", member)
        with self.assertRaises(AuditError) as caught:
            audit(host=self.host, portable=self.product)
        self.assertEqual(str(caught.exception), "Native artifact audit failed (llvm-symbol=3)")

    def test_nested_sections_and_dynamic_objects(self):
        embedded = self.root / "embedded.o"
        build("gcc", "-x", "assembler", "-c", "-", "-o", embedded, source="""
.section .llvmbc,"e"
.byte 1
.section .llvmcmd,"e"
.byte 2
.section .llvm.lto,"e"
.byte 3
.section .llvm.custom_private_name,"e"
.byte 4
""")
        build("gcc-ar", "crs", self.std / "libstd-test.rlib", embedded)
        shutil.copy(embedded, self.plugin)
        shutil.copy(embedded, self.host / "bin/rustdoc")
        shutil.copy(embedded, self.product / "librustc_codegen_rustle.so")
        shutil.copy(embedded, self.std / "libextra.so.1")
        with self.assertRaises(AuditError) as caught:
            audit(host=self.host, portable=self.product)
        message = str(caught.exception)
        for key in (".llvmbc", ".llvmcmd", ".llvm.lto", "other-llvm-section"):
            self.assertIn(key + "=5", message)
        self.assertNotIn("private", message)

    def test_bitcode_and_static_runtimes(self):
        (self.target / "lib/librustc-nightly_rt.asan.a").write_bytes(b"!<arch>\n")
        (self.target / "lib/libother.a").write_bytes(b"!<arch>\n")
        (self.std / "module.o").write_bytes(b"BC\xc0\xde")
        (self.product / "extra").write_bytes(b"\xde\xc0\x17\x0b")
        with self.assertRaisesRegex(AuditError, "raw-bitcode=2, unexpected-static-archive=2"):
            audit(host=self.host, portable=self.product)

    def test_invalid_archive_member_and_private_diagnostics(self):
        member = self.root / "private-input.o"
        member.write_bytes(b"BC\xc0\xde")
        build("gcc-ar", "crs", self.std / "libprivate.rlib", self.obj, member)
        for flags in (["--portable", self.product], ["--host", self.root / "missing"],
                      ["--unexpected", self.root]):
            result = subprocess.run([sys.executable, SCRIPT, *flags], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("private", result.stdout + result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_native_dependency_and_tool_names(self):
        fake = self.root / "provider.so"
        build("gcc", "-shared", "-Wl,-soname,libLLVM-test.so", self.obj, "-o", fake)
        build("gcc", "-shared", "-Wl,--no-as-needed", fake, "-o", self.std / "consumer.so")
        shutil.copy(self.obj, self.host / "bin/rust-lld")
        with self.assertRaisesRegex(AuditError, "llvm-dependency=1, llvm-tool=1"):
            audit(host=self.host, portable=self.product)

    def test_foreign_members_and_embedded_payloads(self):
        # Neither source fixtures nor opaque data within ELF are additional
        # target executables. A standalone WebAssembly file is a foreign target.
        wasm = b"\0asm\x01\0\0\0"
        source = self.host / "lib/rustlib/src"
        source.mkdir()
        (source / "fixture.wasm").write_bytes(wasm)
        build("gcc", "-x", "assembler", "-c", "-", "-o", self.std / "opaque.o",
              source=".section .rodata\n.byte 0,97,115,109,1,0,0,0\n")
        audit(host=self.host, portable=self.product)
        foreign = self.root / "foreign.o"
        build("gcc", "-m32", "-x", "c", "-c", "-", "-o", foreign, source="int other;")
        build("gcc-ar", "crs", self.std / "libstd-test.rlib", foreign)
        shutil.copy(foreign, self.target / "lib/other.o")
        (self.std / "module.wasm").write_bytes(wasm)
        with self.assertRaisesRegex(AuditError, "foreign-target=3"):
            audit(host=self.host, portable=self.product)

    def test_path_dependencies_and_compiler_runtime(self):
        provider = self.root / "libLLVM-path.so"
        build("gcc", "-shared", self.obj, "-o", provider)
        build("gcc", "-shared", "-Wl,--no-as-needed", provider, "-o", self.std / "user.so")
        shutil.copy(self.obj, self.std / "libcompiler_rt.so")
        with self.assertRaises(AuditError) as caught:
            audit(portable=self.product)
        self.assertIn("llvm-dependency=1", str(caught.exception))
        self.assertIn("llvm-library=1", str(caught.exception))
        self.assertNotIn("private", str(caught.exception))

    def test_compiler_runtime_loader_and_seed_checks(self):
        check = runpy.run_path(str(SCRIPT.with_name("verify-cranelift.py")))["audit_loader"]
        observations = "".join("calling init: " + name + ".so\n"
                               for name in ("librustc_driver", "librustc_codegen_cranelift",
                                            "librustc_codegen_rustle"))
        for name in ("libcompiler_rt.so", "libcompiler-rt.so.1", "liblto_plugin.so"):
            (self.root / "loader.1").write_text(observations + "calling init: " + name + "\n")
            forbidden = name != "liblto_plugin.so"
            self.assertEqual(check(self.root, False), forbidden)
            result = subprocess.run(["bash", "-c", 'source "$1"; rustle_unexpected_libraries',
                                     "bash", SCRIPT.with_name("host-seed.sh")],
                                    text=True, input=f"{name} => {name} (0x1000)\n")
            self.assertEqual(result.returncode, 0 if forbidden else 1)

    def test_missing_compiler_and_backend(self):
        self.plugin.unlink()
        (self.host / "bin/rustdoc").chmod(0o644)
        with self.assertRaisesRegex(AuditError, "missing-artifact=1, missing-executable=1"):
            audit(host=self.host)

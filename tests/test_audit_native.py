"""Exercise the installed-tool audit with GNU ELF and archive fixtures."""
from collections import Counter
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

    def test_cross_target_checks_every_member_and_preserves_host_default(self):
        for target, machine in (("aarch64-unknown-linux-gnu", 183),
                                ("riscv64gc-unknown-linux-gnu", 243)):
            # Change only ELF e_machine. The audit reads headers and never
            # executes the object or relies on a cross compiler.
            obj = self.root / "cross.o"
            data = bytearray(self.obj.read_bytes())
            data[18:20] = machine.to_bytes(2, "little")
            obj.write_bytes(data)
            issues = Counter()
            module["_inspect"](obj, issues, target=target)
            self.assertFalse(issues)
            module["_inspect"](obj, issues)
            self.assertEqual(issues["foreign-target"], 1)
            archive = self.root / f"{target}.rlib"
            build("ar", "crs", archive, obj, self.obj)
            issues.clear()
            module["_inspect"](archive, issues, target=target)
            self.assertEqual(issues["foreign-target"], 1)

    def test_s390x_requires_big_endian_even_when_machine_matches(self):
        target = "s390x-unknown-linux-gnu"
        obj = self.root / "wrong-endian.o"
        data = bytearray(self.obj.read_bytes())
        data[18:20] = (22).to_bytes(2, "little")
        obj.write_bytes(data)
        issues = Counter()
        module["_inspect"](obj, issues, target=target)
        self.assertEqual(issues["foreign-target"], 1)
        if shutil.which("s390x-linux-gnu-gcc"):
            build("s390x-linux-gnu-gcc", "-x", "c", "-c", "-", "-o", obj,
                  source="int probe;")
            issues.clear()
            module["_inspect"](obj, issues, target=target)
            self.assertFalse(issues)

    def test_arm64_host_requires_explicit_target_and_uniform_tree(self):
        arm = module["ARM64"]
        target = self.target.with_name(arm)
        self.target.rename(target)
        self.std.parent.rename(self.std.parent.with_name(arm))
        # Use a real ARM64 GNU object where available. Keep the test usable
        # on x86-only runners, without requiring cross tools there.
        obj = self.root / "arm.o"
        if shutil.which("aarch64-linux-gnu-gcc"):
            build("aarch64-linux-gnu-gcc", "-x", "c", "-c", "-", "-o", obj,
                  source="int arm_example;")
        else:
            data = bytearray(self.obj.read_bytes())
            data[18:20] = (183).to_bytes(2, "little")
            obj.write_bytes(data)
        for root in (self.host, self.product):
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                if path.suffix == ".rlib":
                    path.unlink()
                    build("ar", "crs", path, obj)
                else:
                    shutil.copyfile(obj, path)
        audit(host=self.host, portable=self.product, host_target=arm)
        subprocess.run([sys.executable, SCRIPT, "--host-target", arm, "--host", self.host,
                        "--portable", self.product], check=True, capture_output=True)
        with self.assertRaisesRegex(AuditError, "foreign-target"):
            audit(host=self.host, portable=self.product)
        with self.assertRaisesRegex(AuditError, "Unsupported host"):
            audit(host=self.host, host_target="riscv64gc-unknown-linux-gnu")
        self.install_ohm(obj)
        audit(ohm=self.host, host_target=arm)
        with self.assertRaisesRegex(AuditError, "foreign-target"):
            audit(ohm=self.host)
        build("ar", "r", target / "lib/libstd-test.rlib", self.obj)
        with self.assertRaisesRegex(AuditError, "foreign-target=1"):
            audit(ohm=self.host, host_target=arm)

    def test_native_seed_loader_paths_and_compiler_mismatch(self):
        # Run the exact host selection and version checks with both layouts.
        # Only the native loader and compiler version outputs are simulated.
        script = r'''
set -eu
tools=$1
seed=$2
arch=$3
target=$arch-unknown-linux-gnu
source "$tools/host-seed.sh"
uname() { echo "Linux $arch"; }
ldd() { echo "libc.so.6 => /lib/libc.so.6"; }
export REPORTED_HOST=$target
rustle_use_host_seed "$seed" pinned
[[ $LD_LIBRARY_PATH == "$seed/lib:$seed/lib/rustlib/$target/lib" ]]
[[ $RUSTLE_BUILD_CLIF == "$seed/lib/rustlib/$target/codegen-backends/librustc_codegen_cranelift.so" ]]
if REPORTED_HOST=wrong rustle_use_host_seed "$seed" pinned; then exit 1; fi
if rustle_use_host_seed "$seed" wrong; then exit 1; fi
'''
        for exe in ("rustc", "rustdoc"):
            path = self.host / "bin" / exe
            path.write_text('#!/bin/sh\necho "binary: ${0##*/}"\necho "host: $REPORTED_HOST"\n'
                            'echo "Cranelift version: fixture"\necho "commit-hash: pinned"\n')
        plugin = self.target.with_name(module["ARM64"]) / "codegen-backends" / self.plugin.name
        plugin.parent.mkdir(parents=True)
        shutil.copy(self.plugin, plugin)
        for arch in ("x86_64", "aarch64"):
            subprocess.run(["bash", "-c", script, "bash", SCRIPT.parent, self.host, arch],
                           check=True, capture_output=True)

    def test_native_host_selection_and_flags(self):
        tools = SCRIPT.parent
        for arch in ("x86_64", "aarch64"):
            target = f"{arch}-unknown-linux-gnu"
            script = r'''
set -eu
tools=$1
source "$tools/host-seed.sh"
arch=$2
uname() { echo "Linux $arch"; }
[[ $(rustle_host_triple) == "$3" ]]
rustle_with_gnu_tools "$3" bash -eu -c '
    [[ $HOST_CC == gcc && $TARGET_CC == gcc && $LD == ld.bfd && $AS == as ]]
    [[ -z $CFLAGS && -z $LDFLAGS ]]
    name=CC_${1//-/_}
    [[ ${!name} == gcc ]]
' bash "$3"
'''
            subprocess.run(["bash", "-c", script, "bash", tools,
                            arch, target], check=True)
            wrapper = tools / "clif-rustc"
            uname = self.root / "uname"
            uname.write_text(f"#!/bin/sh\necho {arch}\n")
            uname.chmod(0o755)
            env = dict(os.environ, PATH=str(self.root) + ":" + os.environ["PATH"],
                       RUSTLE_BUILD_CLIF="cranelift")
            command = [wrapper, "printf", "%s\\n"]
            flags = subprocess.check_output(command, env=env, text=True).splitlines()
            expected = ["-Zcodegen-backend=cranelift", "-Clinker=gcc"]
            if arch == "x86_64":
                expected.append("-Clinker-features=-lld")
            self.assertEqual(flags, [*expected, "-Clink-arg=-fuse-ld=bfd"])
            for conflict in ("-Clinker=clang", "-Clinker-features=+lld",
                             "-Zcodegen-backend=llvm", "-Clink-arg=-fuse-ld=lld"):
                result = subprocess.run([*command, conflict], env=env, capture_output=True)
                self.assertNotEqual(result.returncode, 0)

    def test_cross_build_requires_target_libraries_and_executables(self):
        check = runpy.run_path(str(SCRIPT.with_name("audit-cross-build.py")))["check"]
        for target, machine in (("x86_64-unknown-linux-gnu", 62),
                                ("aarch64-unknown-linux-gnu", 183),
                                ("riscv64gc-unknown-linux-gnu", 243)):
            with self.subTest(target=target):
                self.check_cross_tree(check, target, machine)

    def check_cross_tree(self, check, target, machine):
        root = self.root / target
        root.mkdir()
        with self.assertRaisesRegex(SystemExit, "Missing cross libraries"):
            check([root], target)
        obj = root / "probe.o"
        data = bytearray(self.obj.read_bytes())
        data[18:20] = machine.to_bytes(2, "little")
        obj.write_bytes(data)
        for name in ("core", "alloc", "std", "test", "compiler_builtins"):
            build("ar", "crs", root / f"lib{name}-probe.rlib", obj)
        with self.assertRaisesRegex(SystemExit, "test harness"):
            check([root], target)
        for name in ("cross_src", "cross_src-hash"):
            shutil.copy(obj, root / name)
            (root / name).chmod(0o755)
        check([root], target)
        data[18:20] = (183 if machine == 62 else 62).to_bytes(2, "little")
        extra = root / "build" / "probe" / "out"
        extra.mkdir(parents=True)
        for name, contents, error in (
            ("unrelated.o", bytes(data), "foreign-target"),
            ("module.data", b"BC\xc0\xdepayload", "raw-bitcode"),
            ("helper.a", b"!<arch>\n", "unexpected-static-archive"),
        ):
            with self.subTest(name=name):
                path = extra / name
                path.write_bytes(contents)
                with self.assertRaisesRegex(SystemExit, error):
                    check([root], target)
                path.unlink()
        (root / "cross_src-hash").rename(root / "cross_src-hash.o")
        with self.assertRaisesRegex(SystemExit, "test harness"):
            check([root], target)
        (root / "cross_src-hash.o").rename(root / "cross_src-hash")
        (root / "cross_src-hash").write_bytes(data)
        with self.assertRaisesRegex(SystemExit, "foreign-target"):
            check([root], target)

    def install_ohm(self, obj):
        plugin = self.host / "lib/rustle/librustc_codegen_rustle.so"
        plugin.parent.mkdir()
        shutil.copy(obj, plugin)
        for program in ("cargo-rustle", "rustle-rustc"):
            shutil.copy(self.product / program, self.host / "bin" / program)
        self.assertEqual(len(set(module["OHM_RUNTIME"])), 20)
        for relative in module["OHM_RUNTIME"]:
            path = self.host / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(SCRIPT.parents[1] / relative, path)
            path.chmod(0o755)

    def test_only_installed_ohm_accepts_exact_runtime_sources(self):
        self.install_ohm(self.obj)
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
        aliases = ("objdump", "x86_64-linux-gnu-objcopy", TARGET + "-strip",
                   "aarch64-linux-gnu-objcopy", module["ARM64"] + "-as")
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

    def test_rustc_llvm_bridge_and_target_initializers(self):
        build("gcc", "-x", "c", "-c", "-", "-o", self.std / "labels.o",
              source='const char *LLVMRustOptimizeExample = "LLVMRustOptimize";')
        audit(host=self.host, portable=self.product)
        for i, name in enumerate(("LLVMRustOptimize", "LLVMRustCreateTargetMachine",
                                  "LLVMRustWriteOutputFile", "LLVMRustParseBitcodeForLTO",
                                  "LLVMInitializeRISCVTargetMC", "LLVMInitializeWebAssemblyAsmPrinter")):
            build("gcc", "-x", "c", "-c", "-", "-o", self.std / f"bridge{i}.o",
                  source=f"extern void {name}(void); void call{i}(void) {{ {name}(); }}")
        with self.assertRaisesRegex(AuditError, "llvm-symbol=6"):
            audit(host=self.host, portable=self.product)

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

    def test_packaged_soname_and_loader_dependencies(self):
        # Inspect the records without loading the test libraries.
        providers = [
            ("soname", "libLLVM-23.so"),
            ("filter", "libclang.so"),
            ("auxiliary", "private/liblldELF.so"),
            ("audit", "libother.so:private/LLVMgold.so"),
            ("depaudit", "libcompiler_rt.so:private/libother.so"),
        ]
        for option, value in providers:
            build("gcc", "-shared", "-fuse-ld=bfd", f"-Wl,--{option},{value}",
                  self.obj, "-o", self.std / f"provider-{option}.so")
        with self.assertRaises(AuditError) as caught:
            audit(portable=self.product)
        self.assertIn("llvm-library=1", str(caught.exception))
        self.assertIn("llvm-dependency=4", str(caught.exception))
        self.assertNotIn("private", str(caught.exception))

    def test_packaged_library_identity_ignores_search_paths_and_text(self):
        build("gcc", "-shared", "-fuse-ld=bfd", "-Wl,-rpath,libLLVM-cache",
              "-Wl,--soname,libordinary.so", "-Wl,--audit,libLLVM-cache/libordinary.so",
              "-x", "c", "-", "-o", self.std / "ordinary.so",
              source='const char *description = "(SONAME) Library soname: [libLLVM.so]";')
        audit(portable=self.product)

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
